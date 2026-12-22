# Distress Font

Make a distressed font from any font, with several versions of each glyph so that repeats don't look identical. The goal is a font that realistically looks like it was created with a physical typewriter or manually inked printing press. Inspired by [TT2020](https://github.com/jimmckeeth/TT2020-Typwriter-Font).

The distressing works in most any font program, while the multiple variations of each glyph requires a program that supports the [contextual alternates (`calt`)](https://learn.microsoft.com/en-us/typography/opentype/spec/features_ae#calt)  feature of the  [Open Font Format (OFF) standard](https://en.wikipedia.org/wiki/OpenType).

Here is an example of the effects applied to the [Courier Prime](https://fonts.google.com/specimen/Courier+Prime?preview.script=Latn) font.

![effects](samples/effects.webp)

## Contents

* [How it Works](#how-it-works)
* [Limitations](#limitations)
* [Building a Font](#building-a-font)
* [Choosing a font](#choosing-a-font)
* [Effects](#effects)
  * [Rough Effect](#rough-effect)
  * [Worn Effect](#worn-effect)
  * [Halftone Effect](#halftone-effect)
* [Naming](#naming)
* [Choosing Glyphs](#choosing-glyphs)
* [Tuning the Look](#tuning-the-look)
* [Settings](#settings)
* [Font Licenses](#font-licenses)
* [License](#license)

## How it Works

The script takes a font as input, either a local font file, or a Google font from online. It supports mono spaced, variable, and proportional fonts, but mono spaced fonts tend to look the best.

1. Draw each glyph with Pillow.
2. Apply the selected effect. 
   1. Rough scatters the pixels twice and blurs them, using SciPy
   2. Worn varies the ink with random noise, using SciPy. 
   3. Halftone fades and blurs the ink, then compares it with a pattern of dots, using SciPy
   4. A threshold then turns the result back into black and white. Small or thin glyphs that would vanish get a weaker effect.
3. Trace it with potracer, turning and shifting each version slightly, and build a new font with fontTools.
4. Add a `calt` feature that moves to the next version with every glyph, including across spaces.

The source's glyph widths and line spacing are kept.

## Limitations

* The source's own OpenType features are dropped: kerning, coding ligatures, alternates and accent positioning. Arabic letters don't join.
* Box-drawing, block and Powerline symbols are copied unchanged, because rough edges would leave gaps between them.
* The variation rotation needs an application with contextual alternates (`calt`) turned on.

## Building a Font

Designed for Linux, using Python 3.11 or later, and `python3-venv`. On Debian or Ubuntu: `sudo apt install python3-venv`. From this folder:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python distress.py --google "Courier Prime"
```

That downloads the font from Google Fonts. Building all of its 382 characters takes about 45 seconds on a 6-core machine, and larger fonts take longer: Cascadia Code has 2,400 characters and needs about 4 minutes. Add `--ascii` for a quicker try.

The results go in `out/CourierPrime-Regular/`:

* `Distress-Regular.ttf` and `.woff2`
* `Distress-Regular.webp`, showing the first three lines of original glyphs above each version. Add `--full-sample` to show every glyph; large fonts then continue in `-2.webp`, `-3.webp` and so on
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

Choose one with `--effect`, or `effect` in the config file. Sizes are in pixels, at 625 pixels per em. The effects are rough, worn and halftone. The samples folder contains each of them applied to [Courier Prime](https://fonts.google.com/specimen/Courier+Prime?preview.script=Latn). [generate-samples.sh](samples/generate-samples.sh) makes these samples again: the family Courier Distressed, in regular, bold, italic and bold italic for each effect, and the pictures on this page.

### Rough Effect

**`rough`** (the default) has rough edges, like TT2020 Style D. It uses SciPy.

| Option     | Default | Effect    |
| ---------- | ------- | --------- |
| `--spread` | 35      | Roughness |
| `--blur`   | 3.5     | Smoothing |

The included Courier Prime sample uses these settings

```toml
effect = "rough" 
threshold = 0.75        # boldness, 0 to 1
spread = 60             # roughness, 0 to 60
blur = 3.5              # smoothing, 0 to 40
```

See [CourierRough.toml](samples/CourierRough.toml) for full details.

![Courier Rough](samples/rough.webp)

### Worn Effect

**`worn`** has uneven ink with thin, heavy and missing parts, inspired by TT2020 Styles B and E. It uses SciPy.

| Option | Default | Effect |
| --- | --- | --- |
| `--uneven` | 0.3 | How much the inking varies across a letter |
| `--patch` | 45 | Size of the light and heavy areas |
| `--gaps` | 0.15 | How much ink is missing in flecks |
| `--fleck` | 4 | Size of the flecks |
| `--bleed` | 9 | How far the edge can swell and shrink |
| `--grain` | 0.12 | Fine roughness of the edges |

For badly worn type, try `--effect worn --gaps 0.4 --uneven 0.4`.

The Courier Prime sample uses these settings

```toml
effect = "worn" 
threshold = 0.73        # boldness, 0 to 1
bleed = 9               # how far the edge can swell and shrink, 0 to 20
uneven = 0.3            # how much the inking varies across a letter, 0 to 1
patch = 45              # size of the light and heavy areas, 8 to 200
gaps = 0.15             # how much ink is missing in flecks, 0 to 1
fleck = 4               # size of the flecks, 1.5 to 20
```

See [CourierWorn.toml](samples/CourierWorn.toml) for full details.

![Courier Worn](samples/worn.webp)

### Halftone Effect

**`halftone`** prints the letters as dots, like a picture in a newspaper, inspired by TT2020 Style F. The dots shrink toward the edges and where the ink fades. It uses SciPy.

| Option | Default | Effect |
| --- | --- | --- |
| `--cell` | 11 | Distance between dots |
| `--angle` | 45 | Angle of the rows of dots, in degrees |
| `--tone` | 0.9 | Darkness, and so the size of the dots |
| `--spill` | 8 | How far the dots spread past the edge of a letter |
| `--fade` | 0.4 | How much of the ink fades away |
| `--fade-size` | 110 | Size of the faded areas |

For letters without missing parts, use `--fade 0`. For more damage, like TT2020 Style F, try `--fade 0.6`. The dots show at headline sizes and blend to gray in small text. Halftone fonts are larger and take longer to build than the others, especially with small cells.

See [CourierHalftone.toml](samples/CourierHalftone.toml) for full details.

![Courier Halftone](samples/halftone.webp)

In the config file, these go in a section named after the effect, such as `[rough]` or `[worn]`, so you can keep settings for each and switch between them. To add an effect, see [the notes for effects](effects/__init__.py).

## Naming

| Options | New font's name |
| --- | --- |
| (none) | Distress |
| `--name "Old Ribbon"` | Old Ribbon |
| `--prefix` | Distress Courier Prime |
| `--name Worn --prefix` | Worn Courier Prime |
| `--name "Old Ribbon" --style-name Rough` | Old Ribbon, with the style Rough |

`--style-name` groups several fonts into one family. Give them the same `--name` and different style names, and install them together. They go in one folder named after the family, such as `out/OldRibbon/`. Design programs then list one family with styles such as Rough, Rough Bold and Worn. Programs that only know regular, bold and italic, such as Microsoft Word on Windows, list each style as its own font, such as Old Ribbon Rough, where the bold and italic buttons work. Some of these only accept names of up to 31 characters, so Distress prints a note about longer ones.

Many licenses reserve the original name. `--prefix` prints a note when it finds that, because such a font is fine for your own use but shouldn't be shared under that name.

## Choosing Glyphs

All of the font's characters are included by default. For a quicker build, pick some:

```sh
distress.py FONT --glyphs "ABC123"
distress.py FONT --letters --digits
```

The subsets are `--upper`, `--lower`, `--letters`, `--digits`, `--punctuation`, `--ascii`, `--latin`, `--greek` and `--cyrillic`. They can be combined with each other and with `--glyphs`.

## Tuning the Look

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

To write the preview somewhere else, use `--preview-file`, or `preview_file` in the config file. A path that isn't absolute starts from the output folder (`--out`), and snapshots are saved beside the preview:

| Option | Preview |
| --- | --- |
| (none) | `out/preview/preview.png` |
| `--preview-file example.png` | `out/example.png` |
| `--preview-file tests/example.png` | `out/tests/example.png` |
| `--preview-file ~/Desktop/example.png` | `example.png` on your desktop |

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
| `--effect` | rough | `rough`, `worn` or `halftone`; see [Effects](#effects) |
| `--threshold` | 0.73 | Boldness; the script prints ink compared with the source |
| `--seed` | 1 | Gives a different random pattern |
| `--format` | both | Font files to write: `ttf`, `woff2` or `both` |
| `--full-sample` | off | Show every glyph in the sample image, not just the first three lines |

## Font Licenses

The result is a modified version of the source font, so the source's license applies. Check its naming rules before sharing: most open font licenses don't let a modified version use the original name. Be sure the font license allows modification, like the [SIL Open Font License](https://openfontlicense.org/). 

## License

These scripts are available under the [MIT license](LICENSE.md). [Read more [OSI](https://opensource.org/license/mit) | [Wikipedia](https://en.wikipedia.org/wiki/MIT_License) | [MIT.edu](https://tlo.mit.edu/understand-ip/exploring-mit-open-source-license-comprehensive-guide)]
