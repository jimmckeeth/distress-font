#!/usr/bin/env python3
"""Make a distressed font, with several versions of each glyph, from any font.

The effect is modelled on TT2020 Style D. For each glyph and version:

    draw -> GEGL (spread, spread, blur, threshold) -> trace -> TrueType outline

The font rotates through the versions with the OpenType `calt` feature.
Every option can also be set in a TOML file: see distress.example.toml.
"""
import argparse
import ctypes
import hashlib
import math
import os
import re
import shutil
import string
import sys
import tempfile
import tomllib
import unicodedata
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from xml.sax.saxutils import quoteattr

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

HERE = Path(__file__).resolve().parent

# name: (default, help). The names are used for the command line and the config file.
SETTINGS = {
    "font": ("", "TTF or OTF file to start from"),
    "google": ("", "a Google Fonts family to download and start from, such as 'Cascadia Code'"),
    "google_commit": (google_fonts.COMMIT, "version of the Google Fonts repository; 'main' is the latest"),
    "style": ("", "the style to use from a Google font or variable font, such as 'Light' or 'Bold Italic' "
                  "(default: Regular)"),
    "name": ("Distress", "family name for the new font"),
    "prefix": (False, "put the name before the old one, as in 'Distress Cascadia Code', instead of replacing it"),
    "out": (str(HERE / "out"), "output folder; each source font gets its own subfolder"),
    "glyphs": ("all", "the characters to include, such as ABC123, or 'all'"),
    "variants": (4, "versions of each glyph"),
    "seed": (1, "change this for a different random pattern"),
    "spread": (35, "roughness, in pixels at 625 pixels per em"),
    "blur": (3.5, "smoothing, in pixels at 625 pixels per em"),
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

# TT2020 Style D also worked at 0.625 pixels per 1/1000 em, so spread and blur mean the same here.
PX_PER_EM = 625
PAD = 60  # white border, which must be wider than the spread can move ink
WEIGHTS = {"Thin": 100, "ExtraLight": 200, "Light": 300, "Regular": 400, "Medium": 500,
           "SemiBold": 600, "Bold": 700, "ExtraBold": 800, "Black": 900}
RIBBI = ("Regular", "Bold", "Italic", "Bold Italic")


# --- GEGL --------------------------------------------------------------------
# Called as a library, because starting the gegl command takes ten times as long as the effect.

class Rectangle(ctypes.Structure):
    _fields_ = [(field, ctypes.c_int) for field in ("x", "y", "width", "height")]


class Gegl:
    def __init__(self):
        os.environ["GEGL_THREADS"] = "1"  # the parallelism is one process per core
        self.gegl = ctypes.CDLL("libgegl-0.4.so.0")
        self.babl = ctypes.CDLL("libbabl-0.1.so.0")
        self.gobject = ctypes.CDLL("libgobject-2.0.so.0")
        self.gegl.gegl_node_new_from_xml.restype = ctypes.c_void_p
        self.gegl.gegl_node_new_from_xml.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        self.gegl.gegl_node_blit.restype = None
        self.gegl.gegl_node_blit.argtypes = [
            ctypes.c_void_p, ctypes.c_double, ctypes.POINTER(Rectangle),
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        self.babl.babl_format.restype = ctypes.c_void_p
        self.babl.babl_format.argtypes = [ctypes.c_char_p]
        self.gobject.g_object_unref.argtypes = [ctypes.c_void_p]
        self.gegl.gegl_init(None, None)

    def run(self, path, size, operations):
        """Apply [(operation, parameters)] to a PNG. Return True where the result is black."""
        width, height = size
        nodes = []
        for name, params in [("gegl:png-load", {"path": path}), *operations]:
            xml = "".join(f"<param name={quoteattr(k)}>{v}</param>" for k, v in params.items())
            nodes.insert(0, f"<node operation='{name}'><params>{xml}</params></node>")
        graph = self.gegl.gegl_node_new_from_xml(f"<gegl>{''.join(nodes)}</gegl>".encode(), b"/")
        if not graph:
            raise RuntimeError("GEGL rejected the effect")
        pixels = np.zeros((height, width, 4), np.uint8)
        self.gegl.gegl_node_blit(graph, 1.0, ctypes.byref(Rectangle(0, 0, width, height)),
                                 self.babl.babl_format(b"R'G'B'A u8"), pixels.ctypes.data, width * 4, 0)
        self.gobject.g_object_unref(graph)
        if not pixels[0, 0].all():  # the corner is always opaque white
            raise RuntimeError("GEGL returned an unusable image")
        return (pixels[..., 0] < 128) & (pixels[..., 3] > 127)


def rough(path, size, seed, spread, blur, threshold):
    """TT2020 Style D's effect: scatter the pixels twice, blur, then threshold."""
    scatter = ("gegl:noise-spread", {"amount-x": spread, "amount-y": spread, "seed": seed})
    return gegl.run(path, size, [
        scatter, scatter,
        ("gegl:gaussian-blur", {"std-dev-x": blur, "std-dev-y": blur}),
        # high: GEGL also blackens anything above it, and rounding can put white just over 1.0
        ("gegl:threshold", {"value": threshold, "high": 2}),
    ])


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
    for curve in potrace.Bitmap(~bitmap).trace(turdsize=8):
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
    if abs(traced - drawn) > 0.05 * drawn + 60:
        raise RuntimeError(f"traced area is {traced:.0f} pixels, but the image has {drawn}")
    return outline


def start_worker(opts):
    global gegl, face
    gegl = Gegl()
    face = ImageFont.truetype(opts.drawing, PX_PER_EM, layout_engine=ImageFont.Layout.BASIC)


def distress_glyph(job):
    """Return the glyph's name, [(outline, ink compared with the source)], and how much the effect was reduced."""
    opts, glyph, char, advance, upem, images = job
    image, origin = draw_glyph(face, char, advance * PX_PER_EM / upem)
    source_ink = (np.array(image.convert("L")) < 128).sum()
    path = Path(images, f"{glyph}.source.png")
    image.save(path)
    changes = variation_for(opts, glyph)
    # Full strength can wipe out very small or thin glyphs, so ease off until they survive.
    for strength in (1, 0.5, 0.25, 0.1):
        bitmaps = [rough(path, image.size, seed_for(opts.seed, glyph, v), round(opts.spread * strength),
                         opts.blur * strength, min(0.95, max(0.05, opts.threshold + change["weight"])))
                   for v, change in enumerate(changes, 1)]
        ratios = [b.sum() / max(1, source_ink) for b in bitmaps]
        if min(ratios) > 0.6 and max(ratios) < 1.5:
            break
    else:
        return glyph, None, 0
    result = []
    for v, (bitmap, change, ratio) in enumerate(zip(bitmaps, changes, ratios), 1):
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


def save_unhinted(font_path, path):
    """Save a copy to draw from. Hinting can move parts of a glyph, even at large sizes."""
    font = TTFont(font_path)
    for table in ("fpgm", "prep", "cvt ", "hdmx", "LTSH", "VDMX"):
        if table in font:
            del font[table]
    if "glyf" in font:
        for glyph in font.getGlyphOrder():
            font["glyf"][glyph].removeHinting()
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


def names_for(source, family, prefix):
    """Family and style names. Weights such as Light become part of the family name."""
    def original(name_id):
        return source["name"].getDebugName(name_id) or ""

    if prefix:
        family = f"{family} {original(16) or original(1)}"
    full_style = original(17) or original(2) or "Regular"
    style = original(2) if original(2) in RIBBI else "Italic" if "Italic" in full_style else "Regular"
    if full_style not in RIBBI:
        family = f"{family} {full_style.removesuffix('Italic').strip()}"
    names = {
        "copyright": original(0),
        "familyName": family,
        "styleName": style,
        "uniqueFontIdentifier": f"{family} {style} 0.1",
        "fullName": f"{family} {style}",
        "version": "Version 0.1",
        "psName": f"{family.replace(' ', '')}-{style.replace(' ', '')}",
        "description": f"Modified version of {original(4)}, made with Distress.",
        "licenseDescription": original(13) or "See the licence file supplied with this font.",
        "licenseInfoURL": original(14),
    }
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


def write_samples(ttf, opts, versions):
    """Draw every glyph: the unmodified original, then each version from the finished font.

    `versions` maps a character to its glyph names. Large fonts take several pages.
    """
    columns, blocks_per_page, size, line, left = 32, 10, 48, 68, 110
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
            height = line * (opts.variants + 1) + 24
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
            path = ttf.with_name(f"{ttf.stem}{'' if number == 1 else f'-{number}'}.png")
            image.save(path)
            pages.append(path)
    return pages


# --- Settings ----------------------------------------------------------------

def read_config(path):
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        sys.exit(f"Can't read {path}: {error}")
    for key, value in config.items():
        if key == "subsets":
            if not isinstance(value, list) or not set(map(str, value)) <= set(SUBSETS):
                sys.exit(f"{path}: subsets must be a list of: {', '.join(SUBSETS)}")
            continue
        if key not in SETTINGS:
            sys.exit(f"{path}: unknown setting '{key}'. The settings are: {', '.join([*SETTINGS, 'subsets'])}")
        kind = type(SETTINGS[key][0])
        if kind is float and type(value) is int:
            config[key] = float(value)
        elif type(value) is not kind:
            sys.exit(f"{path}: {key} must be of type {kind.__name__}, like {SETTINGS[key][0]!r}")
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
    group = p.add_argument_group("subsets", "Use these in place of --glyphs, or with it. They add up.")
    for key, (_, text) in SUBSETS.items():
        group.add_argument(f"--{key}", dest="subsets", action="append_const", const=key, help=text)
    command = vars(p.parse_args())
    config = read_config(command.pop("config")) if "config" in command else {}
    if "glyphs" in command or "subsets" in command:  # a selection replaces the config's selection
        config.pop("glyphs", None)
        config.pop("subsets", None)
    if "font" in command or "google" in command:  # and so does a font
        config.pop("font", None)
        config.pop("google", None)
    given = config | command
    opts = SimpleNamespace(**({k: v[0] for k, v in SETTINGS.items()} | {"subsets": []} | given))
    if opts.subsets and "glyphs" not in given:
        opts.glyphs = ""

    if bool(opts.font) == bool(opts.google):
        p.error("give either a font file or --google, on the command line or in the config file")
    if opts.font and not Path(opts.font).is_file():
        p.error(f"there is no font at {opts.font}")
    if opts.variants < 1 or opts.jobs < 1:
        p.error("variants and jobs must be at least 1")
    if not 0 <= opts.spread <= PAD:
        p.error(f"spread must be from 0 to {PAD}")
    if not 0 < opts.threshold < 1:
        p.error("threshold must be between 0 and 1")
    if min(opts.blur, opts.variation, opts.rotate, opts.shift_x, opts.shift_y, opts.weight) < 0:
        p.error("blur, variation, rotate, shift and weight can't be negative")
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


def main():
    opts = read_settings()
    try:
        ctypes.CDLL("libgegl-0.4.so.0")
    except OSError:
        sys.exit("The GEGL library is missing. On Debian or Ubuntu: sudo apt install gegl")
    with tempfile.TemporaryDirectory() as temporary:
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
    face = ImageFont.truetype(opts.drawing, PX_PER_EM, layout_engine=ImageFont.Layout.BASIC)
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

    folder = Path(opts.out) / source_path.stem
    folder.mkdir(parents=True, exist_ok=True)
    finished, eased, weights = {}, 0, []
    images = folder / "images" if opts.keep_images else temporary / "images"
    images.mkdir(exist_ok=True)
    # Accents get one version, because they aren't part of the rotation.
    items = [(single if g in marks else opts, g, first_char[g], metrics[g][0], upem, str(images.resolve()))
             for g in jobs]
    with ProcessPoolExecutor(opts.jobs, initializer=start_worker, initargs=(opts,)) as pool:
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
    names = names_for(source, opts.name, opts.prefix)
    font = build_font(source, names, {ord(c): cmap[ord(c)] for c in chars}, outlines, widths, code)
    ttf = folder / f"{names['psName']}.ttf"
    font.save(ttf)
    font.flavor = "woff2"
    font.save(ttf.with_suffix(".woff2"))
    for old_page in folder.glob(f"{ttf.stem}-[0-9]*.png"):
        old_page.unlink()
    pages = write_samples(ttf, opts, versions) if versions else []
    licences = [path for pattern in ("OFL*", "UFL*", "LICEN[CS]E*") for path in licence_folder.glob(pattern)]
    for licence in licences:
        shutil.copy(licence, folder)

    print(f"{len(first_char)} source glyphs -> {len(outlines)} glyphs in the font")
    print(f"  {len(rotating)} have {opts.variants} versions; {len(joining)} line and block symbols were copied unchanged")
    if eased or unchanged:
        print(f"  {eased} small or thin glyphs got a weaker effect; {len(unchanged)} couldn't take any")
    if weights:
        print(f"  ink is {np.mean(weights):.0%} of the source (range {min(weights):.0%} to {max(weights):.0%})")
    print(f"Wrote {ttf} ({ttf.stat().st_size / 1e6:.1f} MB), .woff2 and {len(pages)} sample page(s)")
    reserved = reserved_name(source, licences) if opts.prefix else None
    if reserved:
        print(f"Note: the licence reserves the name '{reserved}'. '{names['familyName']}' is fine for your own use, "
              "but leave out --prefix for a font that you share.")


if __name__ == "__main__":
    main()
