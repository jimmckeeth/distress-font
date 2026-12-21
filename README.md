# Distress

Make a distressed font from any font, with several versions of each glyph so that repeats don't look identical. Inspired by [TT2020](https://github.com/jimmckeeth/TT2020-Typwriter-Font), and using an effect modelled on its Style D.

## Use

This needs Linux, Python 3.11 or later, and [GEGL](https://www.gegl.org/) (`sudo apt install gegl python3-venv`). From this folder:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python distress.py --google "Cascadia Code"
```

That downloads the font from Google Fonts. Building all of its 2,400 characters takes about 4 minutes on a 12-core machine; add `--ascii` to try it in seconds.

The results go in `out/CascadiaCode-Regular/`:

* `Distress-Regular.ttf` and `.woff2`
* `Distress-Regular.png`, showing the original glyphs above each version. Large fonts continue in `-2.png`, `-3.png` and so on
* the source font's license

## Choosing a font

```sh
distress.py --google "Cascadia Code" --style "Bold Italic"
distress.py path/to/font.ttf
distress.py path/to/variable-font.ttf --style Light
```

`--google` takes any family on [Google Fonts](https://fonts.google.com). The font and its license are kept in `fonts/google/`, so it is only downloaded once. The version is pinned so that builds stay repeatable; `--google-commit main` gets the latest.

`--style` picks a weight, from Thin to Black, with or without Italic. Any other axes of a variable font stay at their defaults.

## Naming

| Options | New font's name |
| --- | --- |
| (none) | Distress |
| `--name "Old Ribbon"` | Old Ribbon |
| `--prefix` | Distress Cascadia Code |
| `--name Worn --prefix` | Worn Cascadia Code |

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
| `--spread` | 35 | Roughness |
| `--blur` | 3.5 | Smoothing |
| `--threshold` | 0.73 | Boldness; the script prints ink compared with the source |
| `--seed` | 1 | Gives a different random pattern |

## How it works

1. Draw each glyph with Pillow.
2. Roughen it with GEGL: scatter the pixels twice, blur, then threshold. Small or thin glyphs that would vanish get a weaker effect.
3. Trace it with potracer, turning and shifting each version slightly, and build a new font with fontTools.
4. Add a `calt` feature that moves to the next version with every glyph, including across spaces.

The source's glyph widths and line spacing are kept.

## Limits

* The source's own OpenType features are dropped: kerning, coding ligatures, alternates and accent positioning. Arabic letters don't join.
* Box-drawing, block and Powerline symbols are copied unchanged, because rough edges would leave gaps between them.
* The rotation needs an application with contextual alternates (`calt`) turned on.

## Licenses

The result is a modified version of the source font, so the source's license applies. Check its naming rules before sharing: most open font licenses don't let a modified version use the original name.
