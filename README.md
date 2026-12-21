# Distress

Make a distressed font from any font, with several versions of each glyph so that repeats don't look identical. Inspired by [TT2020](https://github.com/jimmckeeth/TT2020-Typwriter-Font).

## Use

This needs Linux, Python 3.11 or later, and `python3-venv`. The rough effect also needs [GEGL](https://www.gegl.org/). On Debian or Ubuntu: `sudo apt install gegl python3-venv`. From this folder:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python distress.py --google "Courier Prime"
```

That downloads the font from Google Fonts. Building all of its 382 characters takes about 45 seconds on a 6-core machine, and larger fonts take longer: Cascadia Code has 2,400 characters and needs about 4 minutes. Add `--ascii` for a quicker try.

The results go in `out/CourierPrime-Regular/`:

* `Distress-Regular.ttf` and `.woff2`
* `Distress-Regular.png`, showing the original glyphs above each version. Large fonts continue in `-2.png`, `-3.png` and so on
* the source font's license

## Choosing a font

```sh
distress.py --google "Courier Prime" --style "Bold Italic"
distress.py path/to/font.ttf
distress.py path/to/variable-font.ttf --style Light
```

`--google` takes any family on [Google Fonts](https://fonts.google.com). The font and its license are kept in `fonts/google/`, so it is only downloaded once. The version is pinned so that builds stay repeatable; `--google-commit main` gets the latest.

`--style` picks a weight, from Thin to Black, with or without Italic. Any other axes of a variable font stay at their defaults.

## Effects

Choose one with `--effect`, or `effect` in the config file. Sizes are in pixels, at 625 pixels per em.

**`rough`** (the default) has rough edges, like TT2020 Style D.

| Option | Default | Effect |
| --- | --- | --- |
| `--spread` | 35 | Roughness |
| `--blur` | 3.5 | Smoothing |

**`worn`** has uneven ink with thin, heavy and missing parts, inspired by TT2020 Styles B and E.

| Option | Default | Effect |
| --- | --- | --- |
| `--uneven` | 0.3 | How much the inking varies across a letter |
| `--patch` | 45 | Size of the light and heavy areas |
| `--gaps` | 0.15 | How much ink is missing in flecks |
| `--fleck` | 4 | Size of the flecks |
| `--bleed` | 9 | How far the edge can swell and shrink |
| `--grain` | 0.12 | Fine roughness of the edges |

For badly worn type, try `--effect worn --gaps 0.4 --uneven 0.4`.

In the config file, these go in a `[rough]` or `[worn]` section, so you can keep settings for both and switch between them. To add an effect, see [the notes for effects](effects/__init__.py).

## Naming

| Options | New font's name |
| --- | --- |
| (none) | Distress |
| `--name "Old Ribbon"` | Old Ribbon |
| `--prefix` | Distress Courier Prime |
| `--name Worn --prefix` | Worn Courier Prime |

Many licenses reserve the original name. `--prefix` prints a note when it finds that, because such a font is fine for your own use but shouldn't be shared under that name.

## Choosing glyphs

All of the font's characters are included by default. For a quicker build, pick some:

```sh
distress.py FONT --glyphs "ABC123"
distress.py FONT --letters --digits
```

The subsets are `--upper`, `--lower`, `--letters`, `--digits`, `--punctuation`, `--ascii`, `--latin`, `--greek` and `--cyrillic`. They can be combined with each other and with `--glyphs`.

## Tuning the look

Preview a few glyphs instead of building the font each time:

```sh
cp distress.example.toml my-font.toml
distress.py --config my-font.toml --watch
```

Open `out/preview/preview.png` in a viewer that reloads changed files, then edit `my-font.toml`. The preview updates each time you save, usually in under a second on a 6-core machine. The terminal says when an update starts and finishes. The settings are written below the glyphs.

| Key | Action |
| --- | --- |
| S | Save a snapshot: the preview and its settings, as `out/preview/DATE_TIME.png` and `.toml` |
| Q | Quit |

Use a snapshot's `.toml` with `--config` to go back to it or to build the font.

Changes to `threshold`, `variation`, `rotate`, `shift_x`, `shift_y` and `weight` are the fastest, because they reuse the roughened images.

`--preview` draws the picture once and stops. Both use nine glyphs unless you choose others, such as `--preview "Qg&"`; the `glyphs` and subset settings are ignored. When it looks right, run the same command without `--watch` or `--preview` to build the font.

## Settings

Set these on the command line or in a TOML file given with `--config`. The command line wins. [distress.example.toml](distress.example.toml) lists every setting, and `--help` describes them.

| Option | Default | Effect |
| --- | --- | --- |
| `--variants` | 4 | Versions of each glyph |
| `--variation` | 1.0 | How much the versions differ; 0 leaves only the random roughness |
| `--rotate`, `--shift-x`, `--shift-y`, `--weight` | | The most a version can change in each way, multiplied by `--variation` |
| `--effect` | rough | `rough` or `worn`; see [Effects](#effects) |
| `--threshold` | 0.73 | Boldness; the script prints ink compared with the source |
| `--seed` | 1 | Gives a different random pattern |

## How it works

1. Draw each glyph with Pillow.
2. Apply the effect. Rough scatters the pixels twice and blurs them, using GEGL; worn varies the ink with random noise, using SciPy. A threshold then turns the result back into black and white. Small or thin glyphs that would vanish get a weaker effect.
3. Trace it with potracer, turning and shifting each version slightly, and build a new font with fontTools.
4. Add a `calt` feature that moves to the next version with every glyph, including across spaces.

The source's glyph widths and line spacing are kept.

## Limits

* The source's own OpenType features are dropped: kerning, coding ligatures, alternates and accent positioning. Arabic letters don't join.
* Box-drawing, block and Powerline symbols are copied unchanged, because rough edges would leave gaps between them.
* The rotation needs an application with contextual alternates (`calt`) turned on.

## Licenses

The result is a modified version of the source font, so the source's license applies. Check its naming rules before sharing: most open font licenses don't let a modified version use the original name.
