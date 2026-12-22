# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Distress is a Linux command-line tool that makes a distressed font from any TTF/OTF or Google font, with several versions of each glyph that rotate through the OpenType `calt` feature. README.md is the user documentation.

## Commands

Needs Python 3.11+. No system libraries are needed.

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# Quick full build (seconds). Leaving out --glyphs builds every character, which takes minutes for large fonts
.venv/bin/python distress.py --google "Courier Prime" --glyphs "Ag&"

# Preview only: writes out/preview/preview.png without tracing or building a font
.venv/bin/python distress.py --google "Courier Prime" --effect halftone --preview
```

`samples/generate-samples.sh` rebuilds every sample font and picture, which takes minutes. Arguments such as `--digits`, for a quick test, are passed on to the font builds.

There are no tests, linter or build step. Check a change by running both a small build and a `--preview`, since they use different code paths, with each effect if the change touches shared code. Then look at the images: a build writes a sample sheet (lossless WebP) next to the font, showing the original above each version. It has the first 96 glyphs, or all of them with `--full-sample`. Use `--out` to avoid overwriting the user's results in `out/`. `out/` and `fonts/` (source fonts and the Google Fonts cache) are git-ignored.

## Architecture

`distress.py` holds everything except the effects (`effects/`) and the Google Fonts downloader (`google_fonts.py`).

**Pipeline per glyph**, in worker processes: `draw_glyph` (Pillow, 625 px per em, from an unhinted copy of the font) -> `EFFECTS[...].soften` (a grayscale float image) -> threshold -> `trace` (potracer, plus the version's rotation and shift) -> TrueType outline. `build` then assembles a new font with FontBuilder. Only outlines, widths, vertical metrics and names come from the source; its OpenType features are dropped.

**Soften and threshold are separate on purpose.** `Previewer` caches `soften` output, so changes to threshold, weight, rotation or shift redraw almost instantly. Anything new that affects `soften` must be in its settings, so that it becomes part of the cache key in `Previewer.soft`.

**Build and preview share `make_versions`** but not the last step: `trace` applies rotation and shift to outlines, and `place` does the same to bitmaps. Keep the two in step, or previews stop matching the font.

**Strength fallback:** `make_versions` retries at strength 1, 0.5, 0.25 and 0.1 until every version's ink, compared with the source, is within the effect's `INK_LIMITS`. If none fits, the glyph is copied unchanged.

**Glyph groups in `build`:** blanks, joining symbols (`JOINING`: box drawing, Powerline) and glyphs that can't take the effect are copied unchanged; combining marks get one distressed version; the rest get all the versions, named `A`, `A.2`, `A.3`. In the `calt` code from `features`, each glyph takes the version after its left neighbor's, including across one blank, and marks are ignored.

**Repeatable output:** random seeds come from `seed_for` (a hash of the seed, glyph name and version), so adding or reordering glyphs doesn't change the others. Google Fonts is pinned to `google_fonts.COMMIT`. Don't introduce unseeded randomness.

## Settings

The `SETTINGS` dict in `distress.py` and the one in each effect module generate the command-line options, config validation, snapshots and change messages. To add a setting, add it there, then to `distress.example.toml` and the README tables. Settings that affect the look also belong in `describe_settings`, which captions previews; effect settings are included automatically.

Precedence is command line, then the effect's `[section]` in the TOML file, then its top level, then defaults. `--watch` reruns `read_settings` on each save and catches `SystemExit`, so report user mistakes with `sys.exit(message)` or `p.error`, not other exceptions.

## Adding an effect

The interface is documented in `effects/__init__.py`: a module with `SETTINGS`, `INK_LIMITS`, `prepare` and `soften`, registered in `EFFECTS`. Points that are easy to miss:

- Setting names must be unique across all effects.
- Brightness is perceptual, so half ink is about 0.73. This keeps `threshold` meaning the same for every effect.
- The image's outer edge must stay white. `PAD` (60 px) must be wider than the effect can move ink.
- Halftone-like effects make hundreds of contours per glyph. `remove_specks` clears specks and holes of up to `TURDSIZE` pixels before tracing, as potrace would. `trace` raises an error if the traced area is too far from the drawn area, so test the extreme settings with a real build, not just `--preview`.
- `effects/shared.py` has the noise and SciPy check that several effects use.
- Import slow or optional dependencies inside functions, and report missing ones from `prepare`.
