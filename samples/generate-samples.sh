#!/bin/bash
# Make the samples again: the fonts of the family Courier Distressed, and the pictures in the README.
# Arguments are passed on to the font builds, such as --digits for a quick try.
set -euo pipefail
cd "$(dirname "$0")"
python=../.venv/bin/python
effects=(Rough Worn Halftone)

# The pictures: rough.webp, worn.webp and halftone.webp, each showing the effect's name.
for effect in "${effects[@]}"; do
    "$python" ../distress.py --config "Courier$effect.toml" --preview "$effect"
done

# effects.webp: the last version and the settings from each of those, side by side.
"$python" - "${effects[@]}" <<'PYTHON'
import sys
from PIL import Image

panels = []
for effect in sys.argv[1:]:
    image = Image.open(f"{effect.lower()}.webp").convert("RGB")
    # The first row has a gray background, and all rows are the same height.
    row = next(y for y in range(image.height) if image.getpixel((2, y))[0] > 242)
    # A gray line separates the last row from the settings.
    line = next(y for y in range(row, image.height) if image.getpixel((2, y))[0] < 225)
    panels.append(image.crop((0, line - row, image.width, image.height)))
gap, margin = 40, 16
size = (sum(p.width for p in panels) + gap * (len(panels) - 1) + 2 * margin, max(p.height for p in panels) + 2 * margin)
sheet = Image.new("RGB", size, "#f9fafb")
x = margin
for panel in panels:
    sheet.paste(panel, (x, margin))
    x += panel.width + gap
sheet.save("effects.webp", lossless=True)
print("Wrote effects.webp")
PYTHON

# The fonts, all in the folder CourierDistressed.
for style in Regular Bold Italic "Bold Italic"; do
    for effect in "${effects[@]}"; do
        echo
        echo "== $effect, $style"
        "$python" ../distress.py --config "Courier$effect.toml" --style "$style" "$@"
    done
done
