#!/usr/bin/env python3
"""Make a distressed font, with several versions of each glyph, from any font.

For each glyph and version:

    draw -> effect -> threshold -> trace -> TrueType outline

The effects are in the effects folder.

The font rotates through the versions with the OpenType `calt` feature.
Every option can also be set in a TOML file: see distress.example.toml.
"""
import argparse
import contextlib
import hashlib
import io
import json
import math
import os
import re
import select
import shutil
import signal
import string
import sys
import tempfile
import termios
import time
import tomllib
import tty
import unicodedata
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # numpy starts faster, and has nothing to share out

import numpy as np
import potrace
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.areaPen import AreaPen
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer
from PIL import Image, ImageDraw, ImageFont

import google_fonts
from effects import EFFECT_SETTINGS, EFFECTS

HERE = Path(__file__).resolve().parent

# name: (default, help). The names are used for the command line and the config file.
SETTINGS = {
    "font": ("", "TTF or OTF file to start from"),
    "google": ("", "a Google Fonts family to download and start from, such as 'Courier Prime'"),
    "google_commit": (google_fonts.COMMIT, "version of the Google Fonts repository; 'main' is the latest"),
    "style": ("", "the style to use from a Google font or variable font, such as 'Light' or 'Bold Italic' "
                  "(default: Regular)"),
    "name": ("Distress", "family name for the new font"),
    "style_name": ("", "make the new font a style of the family, such as 'Rough', so that fonts with the same "
                       "family name are grouped together"),
    "prefix": (False, "put the name before the old one, as in 'Distress Courier Prime', instead of replacing it"),
    "out": (str(HERE / "out"), "output folder; each source font gets its own subfolder, or each family with --style-name"),
    "format": ("both", "font files to write: ttf, woff2 or both"),
    "full_sample": (False, "show every glyph in the sample image, not just the first three lines"),
    "preview_file": ("preview/preview.png", "image to write with --preview or --watch; a path that isn't absolute "
                                            "starts from the output folder"),
    "glyphs": ("all", "the characters to include, such as ABC123, or 'all'"),
    "variants": (4, "versions of each glyph"),
    "seed": (1, "change this for a different random pattern"),
    "effect": ("rough", f"the kind of distress: {' or '.join(EFFECTS)}"),
    "threshold": (0.73, "boldness, from 0 to 1"),
    "variation": (1.0, "how much the versions differ: multiplies the four settings below; "
                       "0 leaves only the random roughness"),
    "rotate": (1.2, "most a version is turned, in degrees"),
    "shift_x": (8.0, "most a version is moved sideways, in 1/1000 em"),
    "shift_y": (12.0, "most a version is moved up or down, in 1/1000 em"),
    "weight": (0.05, "most a version's threshold is raised or lowered"),
    "jobs": (os.cpu_count() or 1, "parallel processes"),
    "keep_images": (False, "save the image of every version"),
}


def span(*ranges):
    return "".join(chr(c) for first, last in ranges for c in range(first, last + 1))


SUBSETS = {
    "upper": (string.ascii_uppercase, "A-Z"),
    "lower": (string.ascii_lowercase, "a-z"),
    "letters": (string.ascii_letters, "A-Z and a-z"),
    "digits": (string.digits, "0-9"),
    "punctuation": (string.punctuation, "punctuation and symbols on a US keyboard"),
    "ascii": (span((0x21, 0x7E)), "everything on a US keyboard"),
    "latin": (span((0x21, 0x7E), (0xA1, 0x17F), (0x2010, 0x2026), (0x20AC, 0x20AC)),
              "ASCII, accented Latin letters, curly quotes and dashes"),
    "greek": (span((0x370, 0x3FF)), "Greek"),
    "cyrillic": (span((0x400, 0x52F)), "Cyrillic"),
}

# These join up with their neighbours, so rough edges would leave gaps. They are copied unchanged:
# box drawing, block elements, Powerline symbols, legacy computing symbols.
JOINING = ((0x2500, 0x259F), (0xE0A0, 0xE0D7), (0x1FB00, 0x1FBFF))

# TT2020 Style D also worked at 0.625 pixels per 1/1000 em, so sizes in pixels mean the same here.
PX_PER_EM = 625
PAD = 60  # white border, which must be wider than an effect can move ink
TURDSIZE = 8  # potrace's name for the largest speck to drop, in pixels
WEIGHTS = {"Thin": 100, "ExtraLight": 200, "Light": 300, "Regular": 400, "Medium": 500,
           "SemiBold": 600, "Bold": 700, "ExtraBold": 800, "Black": 900}
RIBBI = ("Regular", "Bold", "Italic", "Bold Italic")


# --- One glyph (in a worker process) -----------------------------------------

def variant_name(glyph, variant):
    """A, A.2, A.3 ... as in TT2020."""
    return glyph if variant == 1 else f"{glyph}.{variant}"


def seed_for(*parts):
    """A stable seed, so that adding or reordering glyphs doesn't change the others."""
    digest = hashlib.sha256("/".join(map(str, parts)).encode()).digest()
    return int.from_bytes(digest[:4], "big") >> 1


def variation_for(opts, glyph):
    """Pick each version's rotation, shift and weight.

    The values are evenly spaced and then shuffled, not random, so that the
    versions of a glyph can't come out alike by chance.
    """
    rng = np.random.default_rng(seed_for(opts.seed, glyph, "variation"))
    steps = np.linspace(-1, 1, opts.variants) if opts.variants > 1 else np.zeros(1)
    values = {key: rng.permutation(steps) * getattr(opts, key) * opts.variation
              for key in ("rotate", "shift_x", "shift_y", "weight")}
    return [{key: float(v[i]) for key, v in values.items()} for i in range(opts.variants)]


def draw_glyph(face, char, advance_px):
    """Return the glyph as black on white, and the pixel position of its origin."""
    left, top, right, bottom = face.getbbox(char, anchor="ls")
    x0 = PAD - math.floor(min(0, left))
    y0 = PAD - math.floor(min(0, top))
    size = (x0 + math.ceil(max(right, advance_px)) + PAD, y0 + math.ceil(max(0, bottom)) + PAD)
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).text((x0, y0), char, font=face, fill="black", anchor="ls")
    return image, (x0, y0)


def trace(bitmap, origin, upem, change):
    """Trace a bitmap into a TrueType glyph in font units, turned and shifted by `change`."""
    scale = upem / PX_PER_EM
    rows, columns = np.nonzero(bitmap)
    centre_x, centre_y = columns.mean(), rows.mean()
    angle = math.radians(change["rotate"])
    cos, sin = math.cos(angle), math.sin(angle)
    move_x = (centre_x - origin[0]) * scale + change["shift_x"] * upem / 1000
    move_y = (origin[1] - centre_y) * scale + change["shift_y"] * upem / 1000

    def pt(p):
        x, y = (p.x - centre_x) * scale, (centre_y - p.y) * scale
        return x * cos - y * sin + move_x, x * sin + y * cos + move_y

    glyph_pen = TTGlyphPen(None)
    # Flipping y already gives the clockwise outer contours that TrueType expects.
    pen = Cu2QuPen(glyph_pen, max_err=upem / 2000)
    # potracer wants True for white.
    for curve in potrace.Bitmap(~bitmap).trace(turdsize=TURDSIZE):
        pen.moveTo(pt(curve.start_point))
        for segment in curve.segments:
            if segment.is_corner:
                pen.lineTo(pt(segment.c))
                pen.lineTo(pt(segment.end_point))
            else:
                pen.curveTo(pt(segment.c1), pt(segment.c2), pt(segment.end_point))
        pen.closePath()
    outline = glyph_pen.glyph()

    # Clockwise outlines have negative area. This catches inverted or badly traced glyphs.
    area = AreaPen()
    outline.draw(area, None)
    traced, drawn = -area.value / scale ** 2, bitmap.sum()
    # Tracing rounds edges by up to 0.2 pixels, which adds up in glyphs made of many dots.
    edges = np.count_nonzero(bitmap[1:] != bitmap[:-1]) + np.count_nonzero(bitmap[:, 1:] != bitmap[:, :-1])
    if abs(traced - drawn) > 0.05 * drawn + 0.25 * edges + 60:
        raise RuntimeError(f"traced area is {traced:.0f} pixels, but the image has {drawn}")
    return outline


def ignore_interrupt():
    """Ctrl+C reaches every process, but only the main one should act on it."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def soften(effect, *args):
    """The slow part of an effect. A threshold finishes it.

    That is done separately so that previews can change the threshold without repeating this.
    """
    return EFFECTS[effect].soften(*args)


def effect_settings(opts):
    return {key: getattr(opts, key) for key in EFFECTS[opts.effect].SETTINGS}


@lru_cache(maxsize=4)
def load_face(path, size=PX_PER_EM):
    return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.BASIC)


def ink_of(image):
    return (np.array(image.convert("L")) < 128).sum()


def remove_specks(bitmap, largest=TURDSIZE):
    """Remove the dots and holes that tracing would drop, so that previews and ink figures match the font."""
    from scipy import ndimage
    for value in (True, False):
        parts, _ = ndimage.label(bitmap == value, np.ones((3, 3)))
        small = np.bincount(parts.ravel()) <= largest
        small[0] = False  # everything that isn't `value`
        bitmap = np.where(small[parts], not value, bitmap)
    return bitmap


def make_versions(opts, glyph, source_ink, get_soft):
    """Return [(bitmap, how it varies, ink compared with the source)], and how much the effect was reduced.

    get_soft(version, strength) supplies the output of soften().
    """
    changes = variation_for(opts, glyph)
    least, most = EFFECTS[opts.effect].INK_LIMITS
    # Full strength can wipe out very small or thin glyphs, so ease off until they survive.
    for strength in (1, 0.5, 0.25, 0.1):
        result = []
        for v, change in enumerate(changes, 1):
            threshold = min(0.95, max(0.05, opts.threshold + change["weight"]))
            bitmap = remove_specks(get_soft(v, strength) < threshold)
            result.append((bitmap, change, bitmap.sum() / max(1, source_ink)))
        if all(least < ratio < most for _, _, ratio in result):
            return result, strength
    return None, 0


def distress_glyph(job):
    """Return the glyph's name, [(outline, ink compared with the source)], and how much the effect was reduced."""
    opts, glyph, char, advance, upem, images = job
    image, origin = draw_glyph(load_face(opts.drawing), char, advance * PX_PER_EM / upem)
    path = Path(images, f"{glyph}.source.png")
    image.save(path)
    versions, strength = make_versions(
        opts, glyph, ink_of(image),
        lambda v, strength: soften(opts.effect, path, image.size, seed_for(opts.seed, glyph, v),
                                   effect_settings(opts), strength))
    if versions is None:
        return glyph, None, 0
    result = []
    for v, (bitmap, change, ratio) in enumerate(versions, 1):
        try:
            result.append((trace(bitmap, origin, upem, change), ratio))
        except Exception as error:
            raise RuntimeError(f"{variant_name(glyph, v)}: {error}") from error
        if opts.keep_images:
            Image.fromarray(np.where(bitmap, 0, 255).astype(np.uint8)).save(Path(images, f"{glyph}.{v}.png"))
    if not opts.keep_images:
        path.unlink()
    return glyph, result, strength


# --- The font ----------------------------------------------------------------

def parse_style(style):
    """'Bold Italic' -> ('Bold', 700, True)"""
    words = re.sub(r"[\s-]", "", style).lower()
    italic = words.endswith("italic")
    weight = words.removesuffix("italic") or "regular"
    for name, value in WEIGHTS.items():
        if weight == name.lower():
            return name, value, italic
    sys.exit(f"Unknown style '{style}'. Use one of: {', '.join(WEIGHTS)}; and add Italic if you want it")


def make_static(font, style):
    """Take one style out of a variable font, and name it."""
    name, weight, italic = parse_style(style)
    axes = {axis.axisTag: axis for axis in font["fvar"].axes}
    place = {tag: axis.defaultValue for tag, axis in axes.items()}
    if "wght" in axes:
        low, high = axes["wght"].minValue, axes["wght"].maxValue
        if not low <= weight <= high:
            sys.exit(f"{name} is weight {weight}, but this font only goes from {low:g} to {high:g}")
        place["wght"] = weight
    elif weight != font["OS/2"].usWeightClass:
        sys.exit(f"This font's weight can't be changed, so {name} isn't available")
    is_italic = bool(font["OS/2"].fsSelection & 1) or font["post"].italicAngle != 0
    if italic and not is_italic:
        if "ital" not in axes or axes["ital"].maxValue != 1:
            sys.exit("This font file has no italic. Italics are usually in a separate file")
        place["ital"] = 1
    italic = italic or is_italic

    font = instancer.instantiateVariableFont(font, place)
    font["OS/2"].usWeightClass = weight
    family = font["name"].getDebugName(16) or font["name"].getDebugName(1)
    style = f"{'' if name == 'Regular' and italic else name} {'Italic' if italic else ''}".strip()
    for name_id in (16, 17):
        font["name"].removeNames(nameID=name_id)
    for name_id, text in ((1, family), (2, style), (4, f"{family} {style}"),
                          (6, f"{family}-{style}".replace(" ", ""))):
        font["name"].removeNames(nameID=name_id)
        font["name"].setName(text, name_id, 3, 1, 0x409)
    return font


def load_source(opts, temporary):
    """Download the font or pick a style if necessary. Return a static font, its path, and the licence folder."""
    path = Path(opts.font)
    if opts.google:
        _, weight, italic = parse_style(opts.style)
        try:
            path = google_fonts.fetch(opts.google, weight, italic, opts.google_commit)
        except google_fonts.FontNotFound as error:
            sys.exit(str(error))
    font = TTFont(path)
    if "fvar" not in font:
        if opts.style and not opts.google:
            sys.exit("This isn't a variable font, so choose a style by giving a different file, without --style")
        return font, path, path.parent
    font = make_static(font, opts.style)
    static = temporary / f"{font['name'].getDebugName(6)}.ttf"
    font.save(static)
    return TTFont(static), static, path.parent


def reserved_name(source, licences):
    """The name that the licence reserves for the original font, if it says so."""
    texts = [source["name"].getDebugName(i) or "" for i in (0, 13)]
    texts += [path.read_text(encoding="utf-8", errors="replace") for path in licences]
    for text in texts:
        found = re.search(r"with\s+Reserved\s+Font\s+Names?:?\s+([^\n]+)", text, re.I)
        if found:
            return found[1].strip(" .\"'“”")
    return "Ubuntu" if any("UBUNTU FONT LICENCE" in text.upper() for text in texts) else None


def save_unhinted(font_path, path, only=None):
    """Save a copy to draw from. Hinting can move parts of a glyph, even at large sizes.

    With `only`, just those glyphs are cleaned, which is much faster.
    """
    font = TTFont(font_path, recalcBBoxes=only is None)
    for table in ("fpgm", "prep", "cvt ", "hdmx", "LTSH", "VDMX"):
        if table in font:
            del font[table]
    if "glyf" in font:
        glyf, todo, done = font["glyf"], list(only or font.getGlyphOrder()), set()
        while todo:
            name = todo.pop()
            if name not in done:
                done.add(name)
                glyf[name].removeHinting()
                todo += glyf[name].getComponentNames(glyf)
        font["maxp"].maxSizeOfInstructions = 0
    font.save(path)


def copy_outline(source, glyph):
    pen = TTGlyphPen(None)
    glyph_set = source.getGlyphSet()
    if "glyf" not in source:
        glyph_set[glyph].draw(Cu2QuPen(pen, max_err=source["head"].unitsPerEm / 2000, reverse_direction=True))
    else:
        recording = DecomposingRecordingPen(glyph_set)
        glyph_set[glyph].draw(recording)
        recording.replay(pen)
    return pen.glyph()


def features(rotating, marks, blanks, others, variants):
    """Each glyph takes the version after the one its left-hand neighbour has.

    The second rule carries the rotation across a space. Accents don't interrupt it.
    """
    def group(names):
        return f"[{' '.join(names)}]"

    lines = [f"@v{v} = {group(variant_name(g, v) for g in rotating)};" for v in range(1, variants + 1)]
    lines.append(f"@blank = {group(blanks)};")
    lines += ["feature calt {", "  lookup rotate {", "    lookupflag IgnoreMarks;"]
    for v in range(1, variants):
        lines.append(f"    sub @v{v} @v1' by @v{v + 1};")
        lines.append(f"    sub @v{v} @blank @v1' by @v{v + 1};")
    lines += ["  } rotate;", "} calt;"]
    bases = [variant_name(g, v) for g in rotating for v in range(1, variants + 1)] + blanks + others
    lines.append(f"table GDEF {{ GlyphClassDef {group(bases)}, , {group(marks) if marks else ''}, ; }} GDEF;")
    return "\n".join(lines)


def names_for(source, family, prefix, style_name=""):
    """Family and style names. Weights such as Light become part of the family name.

    A style name also does, because older programs only know four styles in a family.
    Newer ones read the typographic names, which keep the family together.
    """
    def original(name_id):
        return source["name"].getDebugName(name_id) or ""

    if prefix:
        family = f"{family} {original(16) or original(1)}"
    full_style = original(17) or original(2) or "Regular"
    style = original(2) if original(2) in RIBBI else "Italic" if "Italic" in full_style else "Regular"
    weight = "" if full_style in RIBBI else full_style.removesuffix("Italic").strip()
    typographic, family = family, " ".join(filter(None, (family, style_name, weight)))
    full_name, ps_name = f"{family} {style}", f"{family}-{style}"
    if style_name:
        substyle = " ".join(filter(None, (style_name, weight, style if style != "Regular" else "")))
        full_name, ps_name = f"{typographic} {substyle}", f"{typographic}-{substyle}"
    names = {
        "copyright": original(0),
        "familyName": family,
        "styleName": style,
        "uniqueFontIdentifier": f"{full_name} 0.1",
        "fullName": full_name,
        "version": "Version 0.1",
        "psName": ps_name.replace(" ", ""),
        "description": f"Modified version of {original(4)}, made with Distress.",
        "licenseDescription": original(13) or "See the licence file supplied with this font.",
        "licenseInfoURL": original(14),
    }
    if style_name:
        names |= {"typographicFamily": typographic, "typographicSubfamily": substyle}
    return {key: value for key, value in names.items() if value}


def build_font(source, names, codepoints, outlines, widths, feature_code):
    """Assemble a new font, keeping the source's widths and vertical metrics."""
    fb = FontBuilder(source["head"].unitsPerEm, isTTF=True)
    fb.setupGlyphOrder(list(outlines))
    fb.setupCharacterMap(codepoints)
    fb.setupGlyf(outlines)
    glyf = fb.font["glyf"]
    fb.setupHorizontalMetrics({g: (widths[g], getattr(glyf[g], "xMin", 0)) for g in outlines})
    hhea, os2 = source["hhea"], source["OS/2"]
    fb.setupHorizontalHeader(ascent=hhea.ascent, descent=hhea.descent, lineGap=hhea.lineGap)
    fb.setupNameTable(names)
    bold, italic = "Bold" in names["styleName"], "Italic" in names["styleName"]
    fb.setupOS2(
        version=4, sTypoAscender=os2.sTypoAscender, sTypoDescender=os2.sTypoDescender, sTypoLineGap=os2.sTypoLineGap,
        usWinAscent=os2.usWinAscent, usWinDescent=os2.usWinDescent, usWeightClass=os2.usWeightClass,
        sxHeight=getattr(os2, "sxHeight", 0), sCapHeight=getattr(os2, "sCapHeight", 0), fsType=os2.fsType,
        fsSelection=(os2.fsSelection & 0x80) | (0x20 * bold + 0x01 * italic or 0x40), panose=os2.panose,
    )
    fb.font["OS/2"].recalcUnicodeRanges(fb.font)
    fb.font["head"].macStyle = bold + 2 * italic
    fb.setupPost(isFixedPitch=source["post"].isFixedPitch, italicAngle=source["post"].italicAngle,
                 underlinePosition=source["post"].underlinePosition,
                 underlineThickness=source["post"].underlineThickness)
    if feature_code:
        fb.addOpenTypeFeatures(feature_code)
    return fb.font


def save_image(image, path):
    """Save an image without losing any detail, if its format allows that."""
    image.save(path, **({"lossless": True} if path.suffix.lower() == ".webp" else {"compress_level": 1}))


def write_samples(ttf, base, opts, versions):
    """Draw the first glyphs, or all of them: the unmodified original, then each version from the finished font.

    `versions` maps a character to its glyph names. Large fonts take several pages, named after `base`.
    """
    columns, size, line, left = 32, 48, 68, 110
    height = line * (opts.variants + 1) + 24
    blocks_per_page = max(1, min(10, 16000 // height))  # WebP images can't be taller than 16383 pixels
    if not opts.full_sample:
        versions = dict(list(versions.items())[:3 * columns])
    # Give every version a private codepoint in a temporary copy, so that Pillow can draw it.
    font = TTFont(ttf)
    codes = {name: 0xF0000 + i for i, name in enumerate(dict.fromkeys(n for v in versions.values() for n in v))}
    helper = FontBuilder(font=font)
    helper.setupCharacterMap({code: name for name, code in codes.items()})
    with tempfile.TemporaryDirectory() as folder:
        font.save(f"{folder}/sample.ttf")
        new = ImageFont.truetype(f"{folder}/sample.ttf", size, layout_engine=ImageFont.Layout.BASIC)
        old = ImageFont.truetype(opts.drawing, size, layout_engine=ImageFont.Layout.BASIC)
        label = ImageFont.load_default(15)
        chars = list(versions)
        cell = math.ceil(max(old.getlength(c) for c in chars)) + 10
        per_page = columns * blocks_per_page
        pages = []
        for start in range(0, len(chars), per_page):
            page = chars[start:start + per_page]
            blocks = [page[i:i + columns] for i in range(0, len(page), columns)]
            image = Image.new("L", (left + cell * max(map(len, blocks)) + 20, height * len(blocks) + 20), 255)
            draw = ImageDraw.Draw(image)
            for b, block in enumerate(blocks):
                top = 16 + b * height
                draw.rectangle((0, top, image.width, top + line - 1), fill=228)
                for row in range(opts.variants + 1):
                    baseline = top + row * line + 48
                    draw.text((12, baseline), f"version {row}" if row else "original", font=label, fill=90, anchor="ls")
                    for column, char in enumerate(block):
                        names = versions[char]
                        text = chr(codes[names[min(row, len(names)) - 1]]) if row else char
                        x = left + column * cell + (cell - old.getlength(char)) / 2
                        draw.text((x, baseline), text, font=new if row else old, fill=0, anchor="ls")
            number = len(pages) + 1
            path = base.with_name(f"{base.name}{'' if number == 1 else f'-{number}'}.webp")
            save_image(image, path)
            pages.append(path)
    return pages


# --- Previews ----------------------------------------------------------------

PREVIEW_GLYPHS = "ARSaegm8&"


def preview_path(opts):
    return Path(opts.out) / Path(opts.preview_file).expanduser()


class Previewer:
    """Draws a few glyphs quickly, straight from the bitmaps, without tracing them or making a font.

    Keeps the output of soften(), so that settings which don't affect it are
    almost instant to change.
    """
    SHRINK = 4  # working pixels per preview pixel

    def __init__(self, jobs, temporary):
        self.pool = ProcessPoolExecutor(jobs, initializer=ignore_interrupt)
        self.temporary = temporary
        self.cache = {}
        self.source = self.source_key = None

    def close(self):
        self.pool.shutdown(cancel_futures=True)

    def load(self, opts):
        """Open the source font, unless it is the one from last time."""
        key = (opts.font, opts.google, opts.google_commit, opts.style, opts.preview)
        if key == self.source_key:
            return
        font, path, _ = load_source(opts, self.temporary)
        cmap = font.getBestCmap()
        missing = [c for c in opts.preview if ord(c) not in cmap]
        if missing:
            sys.exit(f"The font has no glyph for: {' '.join(missing)}")
        folder = Path(tempfile.mkdtemp(dir=self.temporary))
        self.drawing = str(folder / "unhinted.ttf")
        glyphs = {c: cmap[ord(c)] for c in dict.fromkeys(opts.preview) if not c.isspace()}
        if not glyphs:
            sys.exit("Give at least one visible character to preview")
        save_unhinted(path, self.drawing, set(glyphs.values()))
        self.source, self.glyphs = font, glyphs
        self.images, self.cache = {}, {}
        upem = font["head"].unitsPerEm
        for c, glyph in glyphs.items():
            advance = font["hmtx"][glyph][0] * PX_PER_EM / upem
            image, origin = draw_glyph(load_face(self.drawing), c, advance)
            file = folder / f"{len(self.images)}.png"
            image.save(file)
            self.images[c] = (image, origin, advance, file, ink_of(image))
        self.source_key = key

    def soft(self, opts, c, v, strength):
        """The future output of soften(), starting work on it if necessary."""
        settings = effect_settings(opts)
        key = (c, v, opts.seed, strength, opts.effect, *settings.values())
        if key not in self.cache:
            image, _, _, file, _ = self.images[c]
            seed = seed_for(opts.seed, self.glyphs[c], v)
            self.cache[key] = self.pool.submit(soften, opts.effect, file, image.size, seed, settings, strength)
        return self.cache[key]

    def draw(self, opts):
        """Write the preview image. Return its path and a sentence about the ink."""
        prepare_effect(opts)
        self.load(opts)
        if len(self.cache) > 40 * len(self.glyphs) * opts.variants:  # about 1 MB each
            self.cache.clear()
        for c in self.glyphs:
            for v in range(1, opts.variants + 1):
                self.soft(opts, c, v, 1)

        n, hhea = self.SHRINK, self.source["hhea"]
        per_unit = PX_PER_EM / self.source["head"].unitsPerEm
        ascent = round(hhea.ascent * per_unit) + 20
        height = (ascent + round(-hhea.descent * per_unit) + 20) // n * n
        width = (math.ceil(max(advance for _, _, advance, _, _ in self.images.values())) + 60) // n * n
        left = 80
        sheet = Image.new("L", (left + len(self.glyphs) * width // n, (opts.variants + 1) * height // n), 255)
        pen = ImageDraw.Draw(sheet)
        pen.rectangle((0, 0, sheet.width, height // n - 1), fill=228)
        label = ImageFont.load_default(14)
        for row in range(opts.variants + 1):
            pen.text((10, (row * height + ascent) // n), f"version {row}" if row else "original",
                     font=label, fill=90, anchor="ls")

        def versions_of(c):
            def get_soft(v, strength):
                # Ask for all the versions at once, so that they are made in parallel.
                return [self.soft(opts, c, i, strength) for i in range(1, opts.variants + 1)][v - 1].result()
            return make_versions(opts, self.glyphs[c], self.images[c][4], get_soft)

        # In threads, so that glyphs which need a weaker effect don't wait for each other.
        with ThreadPoolExecutor(len(self.glyphs)) as threads:
            results = list(threads.map(versions_of, self.glyphs))
        eased = sum(strength < 1 for _, strength in results)

        ratios = []
        nothing = {"rotate": 0, "shift_x": 0, "shift_y": 0}
        for column, (c, (versions, _)) in enumerate(zip(self.glyphs, results)):
            image, origin, advance, _, _ = self.images[c]
            source = np.array(image.convert("L")) < 128
            rows = [(source, nothing, 1)] + (versions or [(source, nothing, 1)] * opts.variants)
            ratios += [ratio for _, _, ratio in rows[1:]]
            for row, (bitmap, change, _) in enumerate(rows):
                cell = place(bitmap, origin, change, ((width - advance) / 2, ascent), (width, height))
                ink = cell.reduce(n)
                spot = (left + column * width // n, row * height // n)
                sheet.paste(0, (*spot, spot[0] + ink.width, spot[1] + ink.height), ink)

        ratio = float(np.mean(ratios))
        sheet = add_caption(sheet, [self.source["name"].getDebugName(4) or "Unnamed font",
                                    *describe_settings(opts), f"ink {ratio:.0%}",
                                    *([f"weakened for {eased} of {len(results)} glyphs"] if eased else [])])
        path = preview_path(opts)
        partial = path.with_name(f".{path.stem}.part{path.suffix}")  # so that a viewer never sees half an image
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            save_image(sheet, partial)
            partial.replace(path)
        except (OSError, ValueError) as error:  # ValueError: too large for the format
            sys.exit(f"Can't write the preview to {path}: {error}")
        summary = f"ink is {ratio:.0%} of the source"
        if eased:
            least, most = EFFECTS[opts.effect].INK_LIMITS
            summary += (f"\n         {eased} of {len(results)} glyphs got a weaker effect, because their ink would be "
                        f"under {least:.0%} or over {most:.0%}. Try a different threshold or weight")
        return path, summary


def describe_settings(opts):
    """The settings that affect the look, for the caption of a preview."""
    keys = ("variants", "seed", *EFFECTS[opts.effect].SETTINGS, "threshold", "variation", "rotate", "shift_x", "shift_y", "weight")
    return [f"effect {opts.effect}", *(f"{key} {getattr(opts, key):g}" for key in keys)]


def add_caption(sheet, parts):
    """Add a line of text below the image, or more lines if it is too narrow for one."""
    font, margin, line_height, gap = ImageFont.load_default(14), 10, 20, "   "
    lines = [parts[0]]
    for part in parts[1:]:
        longer = lines[-1] + gap + part
        if font.getlength(longer) <= sheet.width - 2 * margin:
            lines[-1] = longer
        else:
            lines.append(part)
    width = max(sheet.width, math.ceil(max(map(font.getlength, lines))) + 2 * margin)
    result = Image.new("L", (width, sheet.height + line_height * len(lines) + 2 * margin), 255)
    result.paste(sheet)
    pen = ImageDraw.Draw(result)
    pen.line((0, sheet.height, width, sheet.height), fill=200)
    for i, text in enumerate(lines):
        pen.text((margin, sheet.height + margin + i * line_height), text, font=font, fill=60)
    return result


def save_snapshot(opts, image_path):
    """Keep a copy of the preview, and a config file that makes it again. Return the image's path."""
    stamp = name = time.strftime("%Y-%m-%d_%H-%M-%S")
    folder, suffix, number = image_path.parent, image_path.suffix, 1
    while (folder / f"{name}{suffix}").exists() or (folder / f"{name}.toml").exists():
        number += 1
        name = f"{stamp}-{number}"
    # Write the settings in use and not a copy of the config file, which may have changed since,
    # doesn't include the command line's options, and can have paths relative to its own folder.
    lines = ["# Snapshot of a Distress preview. Use it with --config.",
             f"# Glyphs shown: {json.dumps(opts.preview, ensure_ascii=False)}"]
    for key in SETTINGS:
        value = getattr(opts, key)
        if key == "jobs" or value == "" and key != "glyphs":
            continue
        if key in ("font", "out"):
            value = str(Path(value).resolve())
        # JSON's strings, numbers, true and false are all valid TOML.
        lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
    if opts.subsets:
        lines.append(f"subsets = {json.dumps(opts.subsets)}")
    lines.append(f"\n[{opts.effect}]")
    lines += [f"{key} = {json.dumps(value)}" for key, value in effect_settings(opts).items()]
    (folder / f"{name}.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    shutil.copyfile(image_path, folder / f"{name}{suffix}")
    return folder / f"{name}{suffix}"


def place(bitmap, origin, change, target, size):
    """Put a glyph's origin at `target` in a new image, turned and shifted as trace() does it. Ink is 255."""
    rows, columns = np.nonzero(bitmap)
    centre_x, centre_y = columns.mean(), rows.mean()
    angle = math.radians(change["rotate"])
    cos, sin = math.cos(angle), math.sin(angle)
    x = target[0] + centre_x - origin[0] + change["shift_x"] * PX_PER_EM / 1000
    y = target[1] + centre_y - origin[1] - change["shift_y"] * PX_PER_EM / 1000
    # Pillow wants the way back, from the new image to the old one.
    inverse = (cos, -sin, centre_x - cos * x + sin * y, sin, cos, centre_y - sin * x - cos * y)
    ink = Image.fromarray(np.where(bitmap, 255, 0).astype(np.uint8))
    return ink.transform(size, Image.Transform.AFFINE, inverse, Image.Resampling.BILINEAR)


def preview(opts, temporary, started):
    previewer = Previewer(min(opts.jobs, len(opts.preview) * opts.variants), temporary)
    try:
        print("Drawing the preview...", flush=True)
        path, summary = previewer.draw(opts)
        print(f"Finished in {time.perf_counter() - started:.2f} s; {summary}")
        print(f"Wrote {path}", flush=True)
        if opts.watch:
            with key_presses() as wait_for_key:
                watch(opts, previewer, path, wait_for_key)
    except KeyboardInterrupt:
        print()
    finally:
        previewer.close()


@contextlib.contextmanager
def key_presses():
    """Give a function that waits up to some seconds for a key, and returns what was typed.

    Without a terminal to read from, it gives None.
    """
    if not sys.stdin or not sys.stdin.isatty():
        yield None
        return
    terminal = sys.stdin.fileno()
    before = termios.tcgetattr(terminal)

    def wait_for_key(seconds):
        ready, _, _ = select.select([terminal], [], [], seconds)
        if not ready:
            return ""
        # Reading nothing means that the terminal has gone, so quit.
        return os.read(terminal, 64).decode(errors="ignore") or "q"

    try:
        tty.setcbreak(terminal)  # get keys at once, without Enter; Ctrl+C still works
        yield wait_for_key
    finally:
        termios.tcsetattr(terminal, termios.TCSADRAIN, before)


def describe_changes(old, new):
    changes = []
    for key in [*SETTINGS, *EFFECT_SETTINGS, "preview"]:
        before, after = getattr(old, key, None), getattr(new, key, None)
        if key in EFFECT_SETTINGS and old.effect != new.effect:
            continue
        if before != after:
            changes.append(f"{key} {before} -> {after}")
    return ", ".join(changes) or "no settings changed"


def watch(opts, previewer, path, wait_for_key):
    def stamp():
        try:
            status = opts.config.stat()
            return status.st_mtime_ns, status.st_size, status.st_ino
        except OSError:  # some editors replace the file, so it can be missing for a moment
            return None

    def prompt():
        keys = "[S] snapshot  [Q] quit" if wait_for_key else "Ctrl+C to quit"
        print(f"\nWaiting for changes to {opts.config}   {keys}", flush=True)

    def snapshot():
        try:
            saved = save_snapshot(opts, path)
            print(f"{time.strftime('%H:%M:%S')} Snapshot saved: {saved} and {saved.stem}.toml", flush=True)
        except OSError as error:
            print(f"The snapshot couldn't be saved: {error}", flush=True)
        prompt()

    last = opts.stamp
    prompt()
    while True:
        keys = ""
        if wait_for_key:
            keys = wait_for_key(0.05).lower()
            if "q" in keys:
                return
        else:
            time.sleep(0.05)
        now = stamp()
        if now is None or now == last:
            if "s" in keys:
                snapshot()
            continue
        last, started = now, time.perf_counter()
        clock = time.strftime("%H:%M:%S")
        messages = io.StringIO()
        try:
            with contextlib.redirect_stderr(messages):  # argparse adds its whole usage text to an error
                new = read_settings()
            print(f"{clock} Updating: {describe_changes(opts, new)}...", flush=True)
            path, summary = previewer.draw(new)
            opts = new
            print(f"{time.strftime('%H:%M:%S')} Finished in {time.perf_counter() - started:.2f} s; "
                  f"{summary}", flush=True)
        except SystemExit as problem:  # a mistake in the settings: keep the last preview, and wait for a fix
            reason = problem.code if isinstance(problem.code, str) else messages.getvalue().strip().split("\n")[-1]
            print(f"{clock} Not updated: {reason}", flush=True)
        if "s" in keys:  # pressed just after saving the config, so it is meant for the new preview
            snapshot()
        else:
            prompt()


# --- Settings ----------------------------------------------------------------

def read_config(path):
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        sys.exit(f"Can't read {path}: {error}")
    def check(key, value, default, where=""):
        kind = type(default)
        if kind is float and type(value) is int:
            return float(value)
        if type(value) is not kind:
            sys.exit(f"{path}: {where}{key} must be of type {kind.__name__}, like {default!r}")
        return value

    sections = {}
    for key, value in list(config.items()):
        if key == "subsets":
            if not isinstance(value, list) or not set(map(str, value)) <= set(SUBSETS):
                sys.exit(f"{path}: subsets must be a list of: {', '.join(SUBSETS)}")
        elif key in EFFECTS and isinstance(value, dict):
            settings = EFFECTS[key].SETTINGS
            for name in value:
                if name not in settings:
                    sys.exit(f"{path}: unknown setting '{name}' in [{key}]. It has: {', '.join(settings)}")
            sections[key] = {name: check(name, v, settings[name][0], f"[{key}] ") for name, v in value.items()}
            del config[key]
        elif key in SETTINGS:
            config[key] = check(key, value, SETTINGS[key][0])
        elif key in EFFECT_SETTINGS:  # an effect's settings also work outside its section
            config[key] = check(key, value, EFFECT_SETTINGS[key][1])
        else:
            sys.exit(f"{path}: unknown setting '{key}'. The settings are: {', '.join([*SETTINGS, 'subsets'])}; "
                     f"and sections for the effects: {', '.join(f'[{name}]' for name in EFFECTS)}")
    config["sections"] = sections
    for key in ("font", "out"):  # relative to the config file, wherever it is run from
        if config.get(key):
            config[key] = str(path.parent / Path(config[key]).expanduser())
    return config


def read_settings():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                argument_default=argparse.SUPPRESS)
    p.add_argument("font", nargs="?", help=SETTINGS["font"][1])
    p.add_argument("--config", type=Path, help="TOML file of settings; the command line overrides it")
    for key, (default, text) in SETTINGS.items():
        flag = "--" + key.replace("_", "-")
        if key == "font":
            continue
        if isinstance(default, bool):
            p.add_argument(flag, action=argparse.BooleanOptionalAction, help=text)
        else:
            shown = "out/ beside this script" if key == "out" else default
            note = f" (default: {shown})" if shown != "" else ""
            p.add_argument(flag, type=type(default), metavar=key.upper(), help=text + note)
    for name, effect in EFFECTS.items():
        group = p.add_argument_group(f"settings of the {name} effect")
        for key, (default, text, least, most) in effect.SETTINGS.items():
            group.add_argument("--" + key.replace("_", "-"), type=type(default), metavar=key.upper(),
                               help=f"{text}, from {least} to {most} (default: {default})")
    p.add_argument("--preview", nargs="?", const=PREVIEW_GLYPHS, metavar="GLYPHS",
                   help=f"only draw a quick picture of a few glyphs (default: {PREVIEW_GLYPHS})")
    p.add_argument("--watch", action="store_true", help="keep the preview up to date as you edit the --config file")
    group = p.add_argument_group("subsets", "Use these in place of --glyphs, or with it. They add up.")
    for key, (_, text) in SUBSETS.items():
        group.add_argument(f"--{key}", dest="subsets", action="append_const", const=key, help=text)
    command = vars(p.parse_args())
    config_path = command.pop("config", None)
    stamp = None
    if config_path and config_path.is_file():  # taken before reading, so that no edit is missed
        status = config_path.stat()
        stamp = status.st_mtime_ns, status.st_size, status.st_ino
    config = read_config(config_path) if config_path else {}
    if "glyphs" in command or "subsets" in command:  # a selection replaces the config's selection
        config.pop("glyphs", None)
        config.pop("subsets", None)
    if "font" in command or "google" in command:  # and so does a font
        config.pop("font", None)
        config.pop("google", None)
    sections = config.pop("sections", {})
    effect = (config | command).get("effect", SETTINGS["effect"][0])
    if effect not in EFFECTS:
        p.error(f"there is no effect called '{effect}'. Use one of: {', '.join(EFFECTS)}")
    for key in command:
        if key in EFFECT_SETTINGS and EFFECT_SETTINGS[key][0] != effect:
            p.error(f"--{key.replace('_', '-')} belongs to the {EFFECT_SETTINGS[key][0]} effect, but this is {effect}")
    settings = EFFECTS[effect].SETTINGS
    config = {key: value for key, value in config.items() if key not in EFFECT_SETTINGS or key in settings}
    given = {key: setting[0] for key, setting in settings.items()} | config | sections.get(effect, {}) | command
    opts = SimpleNamespace(**({k: v[0] for k, v in SETTINGS.items()} | {"subsets": []} | given))
    opts.config, opts.stamp = config_path, stamp
    opts.watch = given.get("watch", False)
    opts.preview = given.get("preview", PREVIEW_GLYPHS if opts.watch else None)
    if opts.watch and not config_path:
        p.error("--watch needs a --config file to watch")
    if opts.preview is not None and not opts.preview.strip():
        p.error("give at least one character to preview")
    if opts.preview is not None:
        suffix = Path(opts.preview_file).suffix.lower()
        if Image.registered_extensions().get(suffix) not in ("PNG", "WEBP", "JPEG", "BMP", "TIFF"):
            p.error("preview_file must be the name of an image, such as example.png")
        if preview_path(opts).is_dir():
            p.error(f"preview_file is a folder: {preview_path(opts)}")
    if opts.subsets and "glyphs" not in given:
        opts.glyphs = ""

    if bool(opts.font) == bool(opts.google):
        p.error("give either a font file or --google, on the command line or in the config file")
    if opts.font and not Path(opts.font).is_file():
        p.error(f"there is no font at {opts.font}")
    if opts.format not in ("both", "ttf", "woff2"):
        p.error("format must be ttf, woff2 or both")
    if opts.variants < 1 or opts.jobs < 1:
        p.error("variants and jobs must be at least 1")
    for key, (_, _, least, most) in settings.items():
        if not least <= getattr(opts, key) <= most:
            p.error(f"{key} must be from {least} to {most}")
    if not 0 < opts.threshold < 1:
        p.error("threshold must be between 0 and 1")
    if min(opts.variation, opts.rotate, opts.shift_x, opts.shift_y, opts.weight) < 0:
        p.error("variation, rotate, shift and weight can't be negative")
    return opts


def choose_characters(opts, cmap):
    """The characters to include, in codepoint order."""
    usable = {c for c in map(chr, cmap) if unicodedata.category(c) not in ("Cc", "Cs")}
    if opts.glyphs == "all":
        return sorted(usable)
    missing = [c for c in dict.fromkeys(opts.glyphs) if c not in usable]
    if missing:
        sys.exit(f"The font has no glyph for: {' '.join(missing)}")
    wanted = set(opts.glyphs).union(*(SUBSETS[s][0] for s in opts.subsets))
    chosen = sorted(wanted & usable)
    if not chosen:
        sys.exit("The font has none of those characters")
    skipped = len(wanted) - len(chosen)
    if skipped:
        print(f"Skipping {skipped} characters that the font doesn't have")
    return chosen


def prepare_effect(opts):
    problem = EFFECTS[opts.effect].prepare()
    if problem:
        sys.exit(problem)


def main():
    started = time.perf_counter()
    opts = read_settings()
    prepare_effect(opts)
    with tempfile.TemporaryDirectory() as temporary:
        if opts.preview:
            preview(opts, Path(temporary), started)
        else:
            build(opts, Path(temporary))


def build(opts, temporary):
    source, source_path, licence_folder = load_source(opts, temporary)
    opts.drawing = str(temporary / "unhinted.ttf")
    save_unhinted(source_path, opts.drawing)

    cmap = source.getBestCmap()
    chars = choose_characters(opts, cmap)
    if 0x20 in cmap:
        chars = sorted({" ", *chars})
    upem, metrics = source["head"].unitsPerEm, source["hmtx"]
    first_char = {}  # glyph: the first character that uses it
    for c in chars:
        first_char.setdefault(cmap[ord(c)], c)

    # Sort the glyphs into those to distress and those to copy.
    blanks, joining, marks, jobs = [], [], [], []
    outlines = {".notdef": copy_outline(source, ".notdef")}
    face = load_face(opts.drawing)
    for glyph, c in first_char.items():
        if unicodedata.category(c).startswith("M"):
            marks.append(glyph)
        if face.getmask(c).getbbox() is None:
            blanks.append(glyph)
        elif any(first <= ord(c) <= last for first, last in JOINING):
            joining.append(glyph)
        else:
            jobs.append(glyph)
    single = SimpleNamespace(**(vars(opts) | {"variants": 1}))

    names = names_for(source, opts.name, opts.prefix, opts.style_name)
    # The styles of a family share a folder. Otherwise, each source font has its own.
    family = names.get("typographicFamily", "").replace(" ", "")
    folder = Path(opts.out) / (family or source_path.stem)
    folder.mkdir(parents=True, exist_ok=True)
    finished, eased, weights = {}, 0, []
    images = folder / (f"{names['psName']}-images" if family else "images") if opts.keep_images else temporary / "images"
    images.mkdir(exist_ok=True)
    # Accents get one version, because they aren't part of the rotation.
    items = [(single if g in marks else opts, g, first_char[g], metrics[g][0], upem, str(images.resolve()))
             for g in jobs]
    with ProcessPoolExecutor(opts.jobs) as pool:
        for done, (glyph, result, strength) in enumerate(pool.map(distress_glyph, items, chunksize=4), 1):
            finished[glyph] = result
            eased += 0 < strength < 1
            if done % 100 == 0 or done == len(items):
                print(f"\r{done} of {len(items)} glyphs", end="", file=sys.stderr, flush=True)
    print(file=sys.stderr)

    # Assemble in codepoint order.
    widths = {".notdef": metrics[".notdef"][0]}
    versions, unchanged = {}, []
    for glyph, c in first_char.items():
        result = finished.get(glyph)
        if result is None:
            if glyph in finished:
                unchanged.append(glyph)
            new = {glyph: copy_outline(source, glyph)}
        else:
            new = {variant_name(glyph, v): outline for v, (outline, _) in enumerate(result, 1)}
            weights += [ratio for _, ratio in result]
        if new.keys() & outlines.keys():
            sys.exit(f"The versions of {glyph} clash with glyph names in the font")
        outlines |= new
        widths |= dict.fromkeys(new, metrics[glyph][0])
        if glyph not in blanks:
            versions[c] = list(new)
    if len(outlines) > 65535:
        sys.exit(f"{len(outlines)} glyphs is over the limit of 65,535: use fewer variants or glyphs")

    rotating = [g for g in jobs if g not in marks and finished[g] is not None]
    code = None
    if opts.variants > 1 and rotating:
        spaces = [g for g in blanks if g not in marks]
        others = [g for g in joining + unchanged if g not in marks]
        code = features(rotating, marks, spaces or [".notdef"], others, opts.variants)
    font = build_font(source, names, {ord(c): cmap[ord(c)] for c in chars}, outlines, widths, code)
    base = folder / names["psName"]
    # The sample image is drawn from the TTF, so it is always made, if only for that.
    ttf = (temporary if opts.format == "woff2" else folder) / f"{base.name}.ttf"
    font.save(ttf)
    written = [ttf] if opts.format != "woff2" else []
    if opts.format != "ttf":
        font.flavor = "woff2"
        written.append(folder / f"{base.name}.woff2")
        font.save(written[-1])
    for old_page in folder.glob(f"{base.name}-[0-9]*.webp"):
        old_page.unlink()
    pages = write_samples(ttf, base, opts, versions) if versions else []
    licences = [path for pattern in ("OFL*", "UFL*", "LICEN[CS]E*") for path in licence_folder.glob(pattern)]
    for licence in licences:
        shutil.copy(licence, folder)

    print(f"{len(first_char)} source glyphs -> {len(outlines)} glyphs in the font")
    print(f"  {len(rotating)} have {opts.variants} versions; {len(joining)} line and block symbols were copied unchanged")
    if eased or unchanged:
        print(f"  {eased} small or thin glyphs got a weaker effect; {len(unchanged)} couldn't take any")
    if weights:
        print(f"  ink is {np.mean(weights):.0%} of the source (range {min(weights):.0%} to {max(weights):.0%})")
    for path in written:
        print(f"Wrote {path} ({path.stat().st_size / 1e6:.1f} MB)")
    for path in pages:
        print(f"Wrote {path}")
    if len(names["familyName"]) > 31:
        print(f"Note: some Windows programs only accept family names of up to 31 characters, and "
              f"'{names['familyName']}' has {len(names['familyName'])}.")
    reserved = reserved_name(source, licences) if opts.prefix else None
    if reserved:
        print(f"Note: the licence reserves the name '{reserved}'. '{names['familyName']}' is fine for your own use, "
              "but leave out --prefix for a font that you share.")


if __name__ == "__main__":
    main()
