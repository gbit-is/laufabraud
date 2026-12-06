#!/usr/bin/env python3
"""Generate Icelandic chevron lettering as editable SVG paths using only Python."""

import argparse
from bisect import bisect_right
from dataclasses import dataclass
from math import ceil, cos, floor, hypot, isfinite, radians, sin
from pathlib import Path
import sys
from unicodedata import normalize
from xml.etree import ElementTree as ET


ALPHABET = "AÁBDÐEÉFGHIÍJKLMNOÓPRSTUÚVXYÝÞÆÖ"


def line(x1, y1, x2, y2):
    return ((x1, y1), (x2, y2))


def arc(cx, cy, rx, ry, start, sweep):
    """Sample an elliptical movement. Angles run clockwise in SVG coordinates."""
    steps = ceil(abs(sweep) / 2)
    angles = (radians(start + sweep * index / steps) for index in range(steps + 1))
    return tuple((cx + rx * cos(angle), cy + ry * sin(angle)) for angle in angles)


def join(*sections):
    """Join smooth consecutive sections into one cutter movement."""
    return sections[0] + tuple(point for section in sections[1:] for point in section[1:])


# Paths are defined on a 100-unit cap height, with the top at y=0.
# Each item in a letter's tuple is an independent movement of the cutter.
GLYPHS = {
    "A": (line(0, 100, 35, 0), line(35, 0, 70, 100), line(14, 62, 56, 62)),
    "B": (line(4, 0, 4, 100), arc(4, 25, 49, 25, -90, 180), arc(4, 75, 56, 25, -90, 180)),
    "D": (line(4, 0, 4, 100), arc(4, 50, 64, 50, -90, 180)),
    "Ð": (line(12, 0, 12, 100), arc(12, 50, 62, 50, -90, 180), line(-4, 53, 38, 53)),
    "E": (line(4, 0, 4, 100), line(4, 0, 60, 0), line(4, 49, 51, 49), line(4, 100, 61, 100)),
    "F": (line(4, 0, 4, 100), line(4, 0, 61, 0), line(4, 48, 52, 48)),
    "G": (arc(36, 50, 36, 50, 0, 301), line(72, 50, 42, 50)),
    "H": (line(3, 0, 3, 100), line(66, 0, 66, 100), line(3, 50, 66, 50)),
    "I": (line(24, 0, 24, 100), line(2, 0, 46, 0), line(2, 100, 46, 100)),
    "J": (join(line(53, 0, 53, 76), arc(28, 76, 25, 24, 0, 163)), line(25, 0, 62, 0)),
    "K": (line(5, 0, 5, 100), line(63, 0, 5, 54), line(25, 36, 66, 100)),
    "L": (line(4, 0, 4, 100), line(4, 100, 58, 100)),
    "M": (line(1, 100, 1, 0), line(1, 0, 39, 65), line(39, 65, 77, 0), line(77, 0, 77, 100)),
    "N": (line(3, 100, 3, 0), line(3, 0, 69, 100), line(69, 100, 69, 0)),
    "O": (arc(36, 50, 36, 50, -90, 360),),
    "P": (line(4, 0, 4, 100), arc(4, 26, 56, 26, -90, 180)),
    "R": (line(4, 0, 4, 100), arc(4, 25, 53, 25, -90, 180), line(23, 49, 65, 100)),
    "S": (join(arc(34, 25, 29, 25, 315, -225), arc(34, 75, 33, 25, -90, 226)),),
    "T": (line(0, 0, 70, 0), line(35, 0, 35, 100)),
    "U": (join(line(3, 0, 3, 68), arc(36, 68, 33, 32, 180, -180), line(69, 68, 69, 0)),),
    "V": (line(0, 0, 35, 100), line(35, 100, 70, 0)),
    "X": (line(0, 0, 68, 100), line(68, 0, 0, 100)),
    "Y": (line(0, 0, 35, 52), line(70, 0, 35, 52), line(35, 52, 35, 100)),
    "Þ": (line(4, 0, 4, 100), arc(4, 46, 56, 27, -90, 180)),
    "Æ": (line(0, 100, 47, 0), line(47, 0, 47, 100), line(18, 62, 47, 62),
          line(47, 0, 97, 0), line(47, 48, 92, 48), line(47, 100, 97, 100)),
}
for plain, accented, center in zip("AEIOUY", "ÁÉÍÓÚÝ", (35, 32, 24, 36, 36, 35)):
    GLYPHS[accented] = GLYPHS[plain] + (line(center - 6, -14, center + 12, -32),)
GLYPHS["Ö"] = GLYPHS["O"] + (line(16, -22, 23, -22), line(49, -22, 56, -22))


@dataclass(frozen=True)
class Chevron:
    points: tuple
    bounds: tuple


def bounds(points):
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def make_chevron(x, y, dx, dy, options):
    half_depth = options.depth / 2
    half_span = options.span / 2
    front = (x + dx * half_depth, y + dy * half_depth)
    rear_x, rear_y = x - dx * half_depth, y - dy * half_depth
    points = ((rear_x - dy * half_span, rear_y + dx * half_span),
              front,
              (rear_x + dy * half_span, rear_y - dx * half_span))
    return Chevron(points, bounds(points))


def side(a, b, p):
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def point_segment_distance(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)
    t = max(0, min(1, t))
    return hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def segments_too_close(a, b, c, d, gap):
    if side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0:
        return True
    return min(point_segment_distance(a, c, d), point_segment_distance(b, c, d),
               point_segment_distance(c, a, b), point_segment_distance(d, a, b)) < gap


def collides(mark, placed, gap):
    x1, y1, x2, y2 = mark.bounds
    a, b, c = mark.points
    for other in placed:
        u1, v1, u2, v2 = other.bounds
        if x2 + gap <= u1 or u2 + gap <= x1 or y2 + gap <= v1 or v2 + gap <= y1:
            continue
        p, q, r = other.points
        if any(segments_too_close(x, y, u, v, gap)
               for x, y in ((a, b), (b, c)) for u, v in ((p, q), (q, r))):
            return True
    return False


def movement_marks(points, placed, options):
    scale = options.cap_height / 100
    points = [(x * scale, y * scale) for x, y in points]
    distances = [0.0]
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        distances.append(distances[-1] + hypot(x2 - x1, y2 - y1))
    length = distances[-1]

    def sample(distance):
        index = min(len(points) - 2, bisect_right(distances, distance) - 1)
        x, y = points[index]
        end_x, end_y = points[index + 1]
        segment = distances[index + 1] - distances[index]
        dx, dy = (end_x - x) / segment, (end_y - y) / segment
        offset = distance - distances[index]
        return make_chevron(x + offset * dx, y + offset * dy, dx, dy, options)

    count = max(1, floor(length / options.pitch + 0.25))
    best = []
    # Try centered spacing first, then shift the run to make room at junctions.
    # Also try a slightly sparser run if corners or neighboring strokes collide.
    for n in range(count, max(0, count - 2), -1):
        step = length / n
        for phase in (0.5, 0.35, 0.65, 0.2, 0.8):
            run = []
            candidates = [sample((index + phase) * step) for index in range(n)]
            for candidate in candidates:
                if not collides(candidate, placed, options.gap) and not collides(candidate, run, options.gap):
                    run.append(candidate)
            if len(run) > len(best):
                best = run
            if len(best) >= n:
                return best
    return best


def draw_glyph(letter, options):
    movements, placed = [], []
    for movement in GLYPHS[letter]:
        marks = movement_marks(movement, placed, options)
        if not marks:
            raise ValueError(
                f"{letter!r} has a movement with no room for a chevron. "
                "Increase --cap-height or reduce --span, --depth, or --gap."
            )
        placed.extend(marks)
        movements.append(marks)
    return movements, bounds(point for mark in placed for point in mark.points)


def number(value):
    return f"{value:.4f}".rstrip("0").rstrip(".") or "0"


def add_glyph(parent, letter, movements, x=0, y=0, mirror_width=None):
    glyph = ET.SubElement(parent, "g", {"data-letter": letter})
    for index, marks in enumerate(movements, 1):
        group = ET.SubElement(glyph, "g", {"data-movement": str(index)})
        for mark in marks:
            points = [(px + x, py + y) for px, py in mark.points]
            if mirror_width is not None:
                points = [(mirror_width - px, py) for px, py in points]
            data = "M" + " L".join(f"{number(px)} {number(py)}" for px, py in points)
            ET.SubElement(group, "path", {"d": data})


def make_svg(width, height, title):
    root = ET.Element("svg", {
        "xmlns": "http://www.w3.org/2000/svg",
        "width": number(width) + "mm",
        "height": number(height) + "mm",
        "viewBox": f"0 0 {number(width)} {number(height)}",
    })
    ET.SubElement(root, "title").text = title
    return root


def blade_group(parent, options):
    return ET.SubElement(parent, "g", {
        "fill": "none", "stroke": "#000000", "stroke-width": number(options.stroke_width),
        "stroke-linecap": "round", "stroke-linejoin": "round",
    })


def draw_stamp(text, options):
    contents, cache, start = [], {}, 0.0
    for letter in text:
        if letter == " ":
            start += options.cap_height * 0.34
            continue
        if letter not in cache:
            cache[letter] = draw_glyph(letter, options)
        movements, (left, top, right, bottom) = cache[letter]
        contents.append((letter, movements, start - left, start, top, start + right - left, bottom))
        start += right - left + max(options.tracking, options.gap)
    x0 = min(item[3] for item in contents)
    y0 = min(item[4] for item in contents)
    x1 = max(item[5] for item in contents)
    y1 = max(item[6] for item in contents)
    width, height = x1 - x0, y1 - y0
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    padding = options.margin + options.stroke_width / 2
    if options.plate == "circle":
        radius = max(
            hypot(x + shift - cx, y - cy)
            for _, movements, shift, *_ in contents
            for marks in movements for mark in marks for x, y in mark.points
        )
        width = height = max(options.diameter, 2 * (radius + padding))
    else:
        width += 2 * padding
        height += 2 * padding
    root = make_svg(width, height, text)
    if options.plate != "none":
        root.set("data-laufabraud", "chevron-centerlines-v1")
    if options.plate == "circle":
        ET.SubElement(root, "circle", {
            "cx": number(width / 2), "cy": number(height / 2),
            "r": number(width / 2), "fill": "#00ff00",
        })
    elif options.plate == "rectangle":
        ET.SubElement(root, "rect", {"width": number(width), "height": number(height), "fill": "#00ff00"})
    blades = blade_group(root, options)
    mirror_width = width if options.mirror else None
    for letter, movements, offset, *_ in contents:
        add_glyph(blades, letter, movements, offset + width / 2 - cx, height / 2 - cy, mirror_width)
    return root, max(width, height)


def draw_alphabet(options):
    glyphs = [(letter, *draw_glyph(letter, options)) for letter in ALPHABET]
    cell_width = max(right - left for _, _, (left, _, right, _) in glyphs) + 15
    min_y = min(top for _, _, (_, top, _, _) in glyphs)
    max_y = max(bottom for _, _, (_, _, _, bottom) in glyphs)
    cell_height = max_y - min_y + 19
    columns = 8
    rows = ceil(len(glyphs) / columns)
    root = make_svg(columns * cell_width, rows * cell_height, "Laufabrauð chevron alphabet")
    ET.SubElement(root, "rect", {"width": "100%", "height": "100%", "fill": "#ffffff"})
    blades = blade_group(root, options)
    for index, (letter, movements, (left, _, right, _)) in enumerate(glyphs):
        row, column = divmod(index, columns)
        center_x, top = (column + 0.5) * cell_width, row * cell_height
        add_glyph(blades, letter, movements, center_x - (left + right) / 2, top + 4 - min_y)
        ET.SubElement(root, "text", {
            "x": number(center_x), "y": number(top + cell_height - 4),
            "text-anchor": "middle", "font-family": "sans-serif", "font-size": "5", "fill": "#454545",
        }).text = letter
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text", nargs="?", help="Icelandic lettering, converted to uppercase")
    parser.add_argument("--alphabet", action="store_true", help="write a labeled alphabet sheet")
    parser.add_argument("-o", "--output", type=Path, required=True, help="output SVG path")
    parser.add_argument("--plate", choices=("circle", "rectangle", "none"), default="circle")
    parser.add_argument("--mirror", action="store_true", help="flip the lettering for a readable impression")
    parser.add_argument("--diameter", type=float, default=100, help="minimum circular backing diameter in mm")
    parser.add_argument("--cap-height", type=float, default=58, help="letter height in mm, excluding accents")
    parser.add_argument("--pitch", type=float, default=4.35, help="target distance between chevrons in mm")
    parser.add_argument("--span", type=float, default=6, help="tip-to-tip width across each chevron in mm")
    parser.add_argument("--depth", type=float, default=3, help="front-to-back chevron length in mm")
    parser.add_argument("--gap", type=float, default=1.85, help="minimum gap between chevron centerlines in mm")
    parser.add_argument("--stroke-width", type=float, default=0.65, help="SVG stroke thickness in mm")
    parser.add_argument("--tracking", type=float, default=7, help="gap between glyphs in mm")
    parser.add_argument("--margin", type=float, default=5, help="margin around the design in mm")
    options = parser.parse_args()
    if options.alphabet == (options.text is not None):
        parser.error("provide either text or --alphabet")
    if options.alphabet and options.mirror:
        parser.error("--mirror applies to stamp layouts")
    if options.output.suffix.lower() != ".svg":
        parser.error("--output must end in .svg")
    for field in ("diameter", "cap_height", "pitch", "span", "depth", "gap", "stroke_width", "tracking", "margin"):
        value = getattr(options, field)
        if not isfinite(value) or value <= 0:
            parser.error(f"--{field.replace('_', '-')} must be positive and finite")
    if options.gap < options.stroke_width:
        parser.error("--gap must be at least --stroke-width to keep SVG marks separate")
    try:
        if options.alphabet:
            root = draw_alphabet(options)
            summary = f"{len(ALPHABET)} capitals"
        else:
            text = " ".join(normalize("NFC", options.text).upper().split())
            if not text:
                parser.error("provide at least one letter")
            unsupported = sorted(set(text) - (GLYPHS.keys() | {" "}))
            if unsupported:
                parser.error(f"unsupported character(s): {', '.join(unsupported)}")
            root, size = draw_stamp(text, options)
            summary = f"longest dimension {size:.2f} mm"
        tree = ET.ElementTree(root)
        ET.indent(tree)
        tree.write(options.output, encoding="utf-8", xml_declaration=True)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(f"{options.output} ({summary})")


if __name__ == "__main__":
    main()
