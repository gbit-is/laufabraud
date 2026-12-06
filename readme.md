![Laufabrauð logo](./misc/logo.svg)

# ATH - Þetta var "væbkóðað" í flýti, stafirnir eru allir AI og svg to stl converterinn líka, en munstrin eru handgerð og hægt er að nota þessar skriftur til þess að búa til fleiri munstur

# Laufabrauð stamp generator

Turn an SVG drawing into a 3D-printable laufabrauð stamp with tapered cutting edges. Requires Blender and Inkscape.

## Draw and export

Fill the backing with a solid green (`#40825c`) and draw each chevron as a separate black (`#000000`) stroke or filled shape. Leave the background and any cutouts transparent. For other colors, pass `--base-color` and `--blade-color` with quoted hex values.

From the repository root:

```bash
blender -b --python-exit-code 1 --python bin/laufabraud_stamp.py -- \
  chevrons.svg --stl stamp.stl --base-mm 2 --edge-mm 0.25
```

Open `stamp.stl` in your slicer. Add `--blend stamp.blend` to also save an editable Blender project.

## Dimensions

| Option | Default | Controls |
| --- | ---: | --- |
| `--size-mm` | 100 mm | Longest dimension of the backing |
| `--base-mm` | 3 mm | Backing thickness |
| `--height-mm` | 4.5 mm | Blade height above the backing |
| `--root-mm` | From drawing | Override the width of every blade where it meets the backing |
| `--edge-mm` | 0.45 mm | Width of the flat cutting edge |

Each blade gets its own root width from the source stroke or the measured thickness of the filled shape. Widths scale with `--size-mm`. If outlines touch or cross, use a smaller `--root-mm` or leave more space between strokes and around the backing edge.
