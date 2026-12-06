"""Turn solid-color SVG strokes into tapered blades on a stamp.

Run with Blender's Python:
  blender -b --python-exit-code 1 --python laufabraud_stamp.py -- \
    drawing.svg --base-color '#40825c' --blade-color '#000000' --stl stamp.stl

In Blender's Scripting workspace, set IMAGE_PATH and GUI_OPTIONS below,
then open this file and click Run Script. Use flat, solid colors in the
drawing. Each blade should be one separate, open mark without branches.
Blade root widths follow the drawing unless --root-mm is supplied.
SVGs from chevron_letters.py use their vector centerlines directly.
Other SVG input uses Inkscape. Raster image input also works.
"""

import argparse
from collections import defaultdict
import heapq
from math import isfinite, sqrt
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

import bmesh
import bpy
from mathutils import Vector
from mathutils.geometry import delaunay_2d_cdt
import numpy as np


IMAGE_PATH = ""
GUI_OPTIONS = []  # For example: ["--size-mm", "120", "--stl", "/tmp/stamp.stl"]
SVG_SUFFIXES = {".svg", ".svgz"}
DEFAULT_SIZE_MM = 100.0


def parse_options(arguments):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("image", type=Path, help="SVG drawing or raster image")
    parser.add_argument("--svg-resolution", type=int, default=1600, metavar="PX",
                        help="pixels on the longest side when rendering an SVG (default: 1600)")
    parser.add_argument("--inkscape", metavar="PATH", help="path to the Inkscape executable")
    parser.add_argument("--base-color", default="#40825c", metavar="HEX")
    parser.add_argument("--blade-color", default="#000000", metavar="HEX")
    parser.add_argument("--tolerance", type=float, default=75, help="RGB color distance on a 0–255 channel scale")
    parser.add_argument("--size-mm", type=float,
                        help="override the backing size (generated SVG size, otherwise 100 mm)")
    parser.add_argument("--base-mm", type=float, default=3, help="backing thickness")
    parser.add_argument("--height-mm", type=float, default=4.5, help="blade height above backing")
    parser.add_argument("--root-mm", type=float, help="override the measured width at the backing")
    parser.add_argument("--edge-mm", type=float, default=0.45, help="width of the flat cutting edge")
    parser.add_argument("--detail-mm", type=float, default=0.23, help="outline and centerline simplification tolerance")
    parser.add_argument("--min-stroke-mm", type=float, default=1.5, help="ignore shorter marks")
    parser.add_argument("--stl", type=Path, help="write binary STL with coordinates in mm")
    parser.add_argument("--blend", type=Path, help="save the Blender project")
    options = parser.parse_args(arguments)
    if options.svg_resolution < 1:
        parser.error("--svg-resolution must be positive")
    for name in ("tolerance", "base_mm", "height_mm",
                 "edge_mm", "detail_mm", "min_stroke_mm"):
        if not isfinite(getattr(options, name)) or getattr(options, name) <= 0:
            parser.error(f"--{name.replace('_', '-')} must be positive and finite")
    if options.size_mm is not None and (not isfinite(options.size_mm) or options.size_mm <= 0):
        parser.error("--size-mm must be positive and finite")
    if options.root_mm is not None:
        if not isfinite(options.root_mm) or options.root_mm <= 0:
            parser.error("--root-mm must be positive and finite")
        if options.edge_mm >= options.root_mm:
            parser.error("--edge-mm must be smaller than --root-mm")
    for name in ("base_color", "blade_color"):
        value = getattr(options, name).removeprefix("#")
        try:
            if len(value) != 6:
                raise ValueError
            color = np.array(list(bytes.fromhex(value)), dtype=np.float32)
            if len(color) != 3:
                raise ValueError
        except ValueError:
            parser.error(f"--{name.replace('_', '-')} requires a color such as '#40825c'")
        setattr(options, name, color)
    if np.array_equal(options.base_color, options.blade_color):
        parser.error("choose different base and blade colors")
    for suffix in ("stl", "blend"):
        output = getattr(options, suffix)
        if output is not None and output.suffix.lower() != f".{suffix}":
            parser.error(f"--{suffix} must end in .{suffix}")
    return options


def inkscape_executable(explicit_path):
    if explicit_path:
        return str(Path(explicit_path).expanduser().resolve())
    executable = shutil.which("inkscape")
    if executable:
        return executable
    mac_app = Path("/Applications/Inkscape.app/Contents/MacOS/inkscape")
    if sys.platform == "darwin" and mac_app.is_file():
        return str(mac_app)
    raise ValueError("SVG input requires Inkscape. Install it or pass --inkscape /path/to/inkscape.")


def run_inkscape(executable, *arguments):
    try:
        result = subprocess.run([executable, *arguments], capture_output=True, text=True, check=True)
    except OSError as error:
        raise ValueError(f"Could not start Inkscape at {executable}: {error}") from error
    except subprocess.CalledProcessError as error:
        message = error.stderr.strip() or error.stdout.strip() or f"exit status {error.returncode}"
        raise ValueError(f"Inkscape could not render the SVG: {message}") from error
    return result.stdout


def render_svg(source, target, options):
    inkscape = inkscape_executable(options.inkscape)
    dimensions = run_inkscape(inkscape, "--query-width", "--query-height", str(source))
    try:
        width, height = map(float, dimensions.split())
        if not all(isfinite(value) and value > 0 for value in (width, height)):
            raise ValueError
    except ValueError:
        raise ValueError(f"Inkscape could not find a non-empty drawing in {source.name}.") from None
    axis = "width" if width >= height else "height"
    run_inkscape(
        inkscape,
        "--export-area-drawing",
        "--export-background-opacity=0",
        f"--export-{axis}={options.svg_resolution}",
        f"--export-filename={target}",
        str(source),
    )
    if not target.is_file():
        raise ValueError(f"Inkscape did not produce an image for {source.name}.")


def read_pixels(path):
    image = bpy.data.images.load(str(path))
    try:
        image.colorspace_settings.name = "Non-Color"
        width, height = image.size
        pixels = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(pixels)
    finally:
        bpy.data.images.remove(image)
    return pixels.reshape(height, width, 4)  # Blender's first row is the bottom.


def read_masks(options):
    source = options.image.expanduser().resolve()
    if not source.is_file():
        raise ValueError(f"Input drawing does not exist: {source}")
    if source.suffix.lower() in SVG_SUFFIXES:
        with TemporaryDirectory(prefix="laufabraud-") as folder:
            rendered = Path(folder) / "drawing.png"
            render_svg(source, rendered, options)
            pixels = read_pixels(rendered)
    else:
        pixels = read_pixels(source)
    rgb = pixels[:, :, :3] * 255
    visible = pixels[:, :, 3] >= 0.5
    base_distance = np.sum((rgb - options.base_color) ** 2, axis=2)
    blade_distance = np.sum((rgb - options.blade_color) ** 2, axis=2)
    limit = options.tolerance ** 2
    base = visible & (base_distance <= limit) & (base_distance <= blade_distance)
    blades = visible & (blade_distance <= limit) & (blade_distance < base_distance)
    if options.root_mm is None and source.suffix.lower() in SVG_SUFFIXES:
        # Accept antialiasing blends between backing and blade, even if the
        # midpoint is outside both color tolerances. Assign by majority color.
        delta = options.blade_color - options.base_color
        offset = rgb - options.base_color
        blend = (offset @ delta) / (delta @ delta)
        residual = offset - blend[:, :, None] * delta
        transition = visible & (blend > 0) & (blend < 1) & (np.sum(residual ** 2, axis=2) <= limit)
        base |= transition & (blend <= 0.5)
        blades |= transition & (blend > 0.5)
    if not base.any() or not blades.any():
        raise ValueError("Both colors must match pixels. Check the hex values, alpha and --tolerance.")
    return base | blades, blades


def generated_svg_size(root, override):
    if override is not None:
        return override
    lengths = [root.get(key, "").strip() for key in ("width", "height")]
    if all(value.endswith("mm") for value in lengths):
        try:
            dimensions = [float(value[:-2]) for value in lengths]
        except ValueError:
            return DEFAULT_SIZE_MM
        if all(isfinite(value) and value > 0 for value in dimensions):
            return max(dimensions)
    return DEFAULT_SIZE_MM


def generated_svg_geometry(options):
    """Read the simple circle/rectangle and open paths emitted by chevron_letters.py."""
    source = options.image.expanduser()
    if source.suffix.lower() != ".svg" or not source.is_file():
        return None
    svg = "{http://www.w3.org/2000/svg}"
    try:
        root = ET.parse(source).getroot()
        if root.get("data-laufabraud") != "chevron-centerlines-v1":
            return None
        if any("transform" in node.attrib or "style" in node.attrib for node in root.iter()):
            return None
        plate, blades = [node for node in root if node.tag != svg + "title"]
        base_hex = "#" + bytes(options.base_color.astype(np.uint8)).hex()
        blade_hex = "#" + bytes(options.blade_color.astype(np.uint8)).hex()
        if plate.get("fill") != base_hex or blades.get("stroke") != blade_hex:
            return None
        if blades.tag != svg + "g" or blades.get("fill") != "none":
            return None
        paths = []
        for glyph in blades:
            if glyph.tag != svg + "g" or set(glyph.attrib) != {"data-letter"}:
                return None
            for movement in glyph:
                if movement.tag != svg + "g" or set(movement.attrib) != {"data-movement"}:
                    return None
                for path in movement:
                    if path.tag != svg + "path" or set(path.attrib) != {"d"}:
                        return None
                    tokens = path.get("d").replace("M", " M ").replace("L", " L ").split()
                    if len(tokens) != 9 or tokens[::3] != ["M", "L", "L"]:
                        return None
                    paths.append([[float(tokens[i + 1]), float(tokens[i + 2])] for i in (0, 3, 6)])

        size_mm = generated_svg_size(root, options.size_mm)
        if plate.tag == svg + "circle" and set(plate.attrib) == {"cx", "cy", "r", "fill"}:
            cx, cy, radius = (float(plate.get(key)) for key in ("cx", "cy", "r"))
            origin = (cx, cy)
            scale = size_mm / (2 * radius)
            angle = np.linspace(0, 2 * np.pi, 180, endpoint=False)
            backing = np.column_stack((np.cos(angle), np.sin(angle))) * size_mm / 2
        elif plate.tag == svg + "rect" and set(plate.attrib) == {"width", "height", "fill"}:
            width, height = (float(plate.get(key)) for key in ("width", "height"))
            origin = (width / 2, height / 2)
            scale = size_mm / max(width, height)
            x, y = np.array(origin) * scale
            backing = np.array([[-x, -y], [x, -y], [x, y], [-x, y]])
        else:
            return None
        stroke_width = float(blades.get("stroke-width", "1")) if options.root_mm is None else None
    except (ET.ParseError, OSError, ValueError, ZeroDivisionError):
        return None

    if not isfinite(scale) or scale <= 0 or not np.isfinite(backing).all():
        return None
    width = options.root_mm if stroke_width is None else stroke_width * scale
    if not isfinite(width) or width <= 0:
        return None
    # SVG has Y down, while the stamp's top view has Y up.
    centerlines = [(np.asarray(path) - origin) * (scale, -scale) for path in paths]
    if any(not np.isfinite(path).all() or (np.diff(path, axis=0) == 0).all(axis=1).any()
           for path in centerlines):
        return None
    blades = [
        (path, width) for path in centerlines
        if np.linalg.norm(np.diff(path, axis=0), axis=1).sum() >= options.min_stroke_mm
    ]
    return [backing], blades, size_mm


def simplify(points, tolerance):
    """Ramer–Douglas–Peucker simplification, with fixed endpoints."""
    points = np.asarray(points, dtype=float)
    keep = np.zeros(len(points), dtype=bool)
    keep[[0, -1]] = True
    stack = [(0, len(points) - 1)]
    while stack:
        first, last = stack.pop()
        if last - first < 2:
            continue
        span = points[last] - points[first]
        section = points[first + 1:last] - points[first]
        length_squared = span @ span
        if length_squared:
            section = section - np.clip(section @ span / length_squared, 0, 1)[:, None] * span
        distances = np.sum(section ** 2, axis=1)
        offset = int(np.argmax(distances))
        if distances[offset] > tolerance ** 2:
            middle = first + 1 + offset
            keep[middle] = True
            stack.extend(((first, middle), (middle, last)))
    return points[keep]


def mask_loops(mask):
    """Trace pixel boundaries with filled pixels consistently on the left."""
    padded = np.pad(mask, 1)
    successors = defaultdict(set)
    sides = (
        (padded[:-2, 1:-1], (0, 0), (1, 0)),
        (padded[1:-1, 2:], (1, 0), (1, 1)),
        (padded[2:, 1:-1], (1, 1), (0, 1)),
        (padded[1:-1, :-2], (0, 1), (0, 0)),
    )
    for adjacent, start, end in sides:
        for y, x in np.argwhere(mask & ~adjacent).tolist():
            successors[x + start[0], y + start[1]].add((x + end[0], y + end[1]))
    while successors:
        start = next(iter(successors))
        previous, current = start, successors[start].pop()
        if not successors[start]:
            del successors[start]
        loop = [start]
        while current != start:
            loop.append(current)
            dx, dy = current[0] - previous[0], current[1] - previous[1]
            candidates = successors[current]
            following = max(candidates, key=lambda p: dx * (p[1] - current[1]) - dy * (p[0] - current[0]))
            candidates.remove(following)
            if not candidates:
                del successors[current]
            previous, current = current, following
        yield np.asarray(loop, dtype=float)


def signed_area(polygon):
    x, y = polygon.T
    return 0.5 * np.sum(x * np.roll(y, -1) - y * np.roll(x, -1))


def trace_backing(mask, scale, origin, tolerance):
    contours = []
    for loop in mask_loops(mask):
        points = (loop - origin) * scale
        if abs(signed_area(points)) < tolerance ** 2:
            continue
        split = int(np.argmax(np.sum((points - points[0]) ** 2, axis=1)))
        first = simplify(points[:split + 1], tolerance)
        second = simplify(np.vstack((points[split:], points[0])), tolerance)
        polygon = np.vstack((first[:-1], second[:-1]))
        if len(polygon) >= 3:
            contours.append(polygon)
    if not contours:
        raise ValueError("No backing outline survived simplification. Reduce --detail-mm.")
    return contours


def thin(mask):
    """Zhang–Suen thinning, retaining the connectivity of the drawn strokes."""
    image = np.pad(mask, 1)
    center = image[1:-1, 1:-1]
    neighbors = (
        image[2:, 1:-1], image[2:, 2:], image[1:-1, 2:], image[:-2, 2:],
        image[:-2, 1:-1], image[:-2, :-2], image[1:-1, :-2], image[2:, :-2],
    )
    while True:
        changed = False
        for required_triples in (((0, 2, 4), (2, 4, 6)), ((0, 2, 6), (0, 4, 6))):
            count = np.zeros_like(center, dtype=np.uint8)
            transitions = np.zeros_like(count)
            for index, neighbor in enumerate(neighbors):
                count += neighbor
                transitions += ~neighbor & neighbors[(index + 1) % 8]
            remove = center & (count >= 2) & (count <= 6) & (transitions == 1)
            for a, b, c in required_triples:
                remove &= ~(neighbors[a] & neighbors[b] & neighbors[c])
            changed |= bool(remove.any())
            center[remove] = False
        if not changed:
            return center


def stroke_graph(skeleton):
    pixels = {(x, y) for y, x in np.argwhere(skeleton).tolist()}
    graph = {}
    for x, y in pixels:
        connected = []
        for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-1, 1), (-1, -1), (1, -1)):
            neighbor = (x + dx, y + dy)
            if neighbor not in pixels:
                continue
            if dx and dy and ((x + dx, y) in pixels or (x, y + dy) in pixels):
                continue
            connected.append((neighbor, sqrt(2) if dx and dy else 1))
        graph[x, y] = connected
    return graph


def shortest_paths(graph, start):
    distances, parents = {start: 0.0}, {}
    queue = [(0.0, start)]
    while queue:
        distance, point = heapq.heappop(queue)
        if distance > distances[point]:
            continue
        for neighbor, length in graph[point]:
            step = distance + length
            if step < distances.get(neighbor, float("inf")):
                distances[neighbor] = step
                parents[neighbor] = point
                heapq.heappush(queue, (step, neighbor))
    return distances, parents


def measure_stroke(mask, points):
    """Estimate one representative width from cross-sections along a stroke."""
    distances = np.r_[0, np.linalg.norm(np.diff(points, axis=0), axis=1).cumsum()]
    length = distances[-1]
    stations = np.linspace(length * 0.15, length * 0.85, 25)
    window = min(8, length * 0.12)

    def interpolate(at):
        return np.column_stack([np.interp(at, distances, axis) for axis in points.T])

    # Use real skeleton pixels as starting points and a longer chord to
    # estimate direction through pixel stair steps.
    centers = points[np.searchsorted(distances, stations)] + 0.5
    tangent = interpolate(stations + window) - interpolate(stations - window)
    normals = tangent[:, [1, 0]] * (-1, 1)
    lengths = np.linalg.norm(normals, axis=1)
    valid = lengths > 0
    centers, normals = centers[valid], normals[valid] / lengths[valid, None]
    if not len(centers):
        raise ValueError("Could not measure a blade width. Set --root-mm to override it.")

    height, width = mask.shape

    def reach(direction):
        indices = np.arange(len(centers))
        distances_to_edge = np.empty(len(centers))
        distance = 0.0
        while len(indices):
            distance += 0.5
            positions = np.floor(centers[indices] + distance * direction[indices]).astype(int)
            x, y = positions.T
            inside = (x >= 0) & (x < width) & (y >= 0) & (y < height)
            inside[inside] = mask[y[inside], x[inside]]
            distances_to_edge[indices[~inside]] = distance - 0.25
            indices = indices[inside]
        return distances_to_edge

    return float(np.median(reach(normals) + reach(-normals)))


def trace_strokes(mask, scale, origin, options):
    graph = stroke_graph(thin(mask))
    remaining = set(graph)
    while remaining:
        component, _ = shortest_paths(graph, min(remaining))
        remaining.difference_update(component)
        if len(component) < 2 or len(component) * sqrt(2) * scale < options.min_stroke_mm:
            continue
        endpoints = [point for point in component if len(graph[point]) == 1]
        if len(endpoints) < 2:
            raise ValueError("A blade is a closed loop. Draw each chevron as a separate open stroke.")
        # Keep the longest path between endpoints, dropping short thinning spurs.
        best = (0.0, None, None)
        for index, start in enumerate(endpoints[:-1]):
            distances, parents = shortest_paths(graph, start)
            end = max(endpoints[index + 1:], key=distances.__getitem__)
            if distances[end] > best[0]:
                best = distances[end], end, parents
        length, endpoint, parents = best
        if length * scale < options.min_stroke_mm:
            continue
        if len(endpoints) > 2:
            print(f"Stroke near image pixel {endpoint} has extra branches. Using its longest path.")
        path = [endpoint]
        while path[-1] in parents:
            path.append(parents[path[-1]])
        pixels = np.asarray(path, dtype=float)
        width = options.root_mm
        if width is None:
            width = measure_stroke(mask, pixels) * scale
        tolerance = options.detail_mm
        if options.image.suffix.lower() in SVG_SUFFIXES:
            # Smooth tiny raster kinks at the scale of the blade root.
            tolerance = max(tolerance, width / 4)
        points = (pixels + 0.5 - origin) * scale
        yield simplify(points, tolerance), width


def stroke_polygon(path, width):
    directions = np.diff(path, axis=0)
    directions /= np.linalg.norm(directions, axis=1)[:, None]
    normals = np.column_stack((-directions[:, 1], directions[:, 0]))
    bisectors = normals[:-1] + normals[1:]
    # Limit miters so tightly bent strokes do not produce a long spike.
    projection = np.sum(bisectors * normals[:-1], axis=1)
    offsets = np.vstack((normals[0], bisectors / np.maximum(projection, 0.25)[:, None], normals[-1]))
    left = path + offsets * width / 2
    right = path - offsets * width / 2
    return np.vstack((right, left[::-1]))


def mesh_geometry(backing, blades, options):
    roots = [stroke_polygon(path, width) for path, width in blades]
    polygons = backing + roots
    points, outlines = [], []
    for polygon in polygons:
        outlines.append(list(range(len(points), len(points) + len(polygon))))
        points.extend(Vector(point) for point in polygon)
    winding = [1 if signed_area(polygon) > 0 else -1 for polygon in backing]
    # CDT input faces are CCW, including boundaries that represent backing holes.
    constraints = [loop if sign > 0 else loop[::-1] for loop, sign in zip(outlines, winding + [1] * len(roots))]
    xy, _, triangles, source_vertices, _, source_faces = delaunay_2d_cdt(
        points, [], constraints, 0, 1e-6
    )
    if any(len(source) != 1 for source in source_vertices) or len(xy) != len(points):
        raise ValueError("Outlines touch or cross. Try a smaller --root-mm, more separation between blades, or a cleaner source image.")
    on_backing = []
    seen_blades = set()
    for triangle, labels in zip(triangles, source_faces):
        inside = sum(winding[index] for index in labels if index < len(backing)) > 0
        blade_labels = [index for index in labels if index >= len(backing)]
        if len(blade_labels) > 1 or (blade_labels and not inside):
            raise ValueError("A blade root overlaps another blade or extends beyond the backing. Reduce --root-mm.")
        if inside:
            on_backing.append((triangle, bool(blade_labels)))
            seen_blades.update(blade_labels)
    if len(seen_blades) != len(roots):
        raise ValueError("A blade footprint collapsed. Reduce --root-mm or smooth the stroke.")

    n = len(xy)
    vertices = [(x, y, z) for z in (0, options.base_mm) for x, y in xy]
    faces, boundary = [], set()
    for triangle, has_blade in on_backing:
        a, b, c = triangle
        faces.append((c, b, a))
        if not has_blade:
            faces.append((n + a, n + b, n + c))
        for start, end in ((a, b), (b, c), (c, a)):
            if (end, start) in boundary:
                boundary.remove((end, start))
            else:
                boundary.add((start, end))
    faces.extend((a, b, n + b, n + a) for a, b in sorted(boundary))
    output_index = {source[0]: index for index, source in enumerate(source_vertices)}
    for (path, _), outline in zip(blades, outlines[len(backing):]):
        lower = [n + output_index[index] for index in outline]
        tip = stroke_polygon(path, options.edge_mm)
        upper = list(range(len(vertices), len(vertices) + len(tip)))
        vertices.extend((x, y, options.base_mm + options.height_mm) for x, y in tip)
        for index, a in enumerate(lower):
            following = (index + 1) % len(lower)
            faces.append((a, lower[following], upper[following], upper[index]))
        faces.append(upper)

    # Remove unused top vertices inside blade footprints and outside the backing.
    used = sorted({index for face in faces for index in face})
    remap = {old: new for new, old in enumerate(used)}
    return [vertices[index] for index in used], [tuple(remap[index] for index in face) for face in faces]


def validate_mesh(mesh):
    if mesh.validate():
        raise ValueError("Invalid mesh geometry.")
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        if any(not edge.is_manifold or not edge.is_contiguous for edge in bm.edges):
            raise ValueError("The stamp mesh is not watertight. Check for touching or intersecting strokes.")
        if any(not vertex.is_manifold for vertex in bm.verts):
            raise ValueError("The backing has a pinched point. Separate touching outlines or join them with a wider bridge.")
        remaining = set(bm.verts)
        stack = [remaining.pop()]
        while stack:
            for edge in stack.pop().link_edges:
                for vertex in edge.verts:
                    if vertex in remaining:
                        remaining.remove(vertex)
                        stack.append(vertex)
        if remaining:
            raise ValueError("The backing must be one connected piece. Check the base color and the drawing.")
        if bm.calc_volume(signed=True) <= 0:
            raise ValueError("The mesh has invalid face orientation or zero volume.")
    finally:
        bm.free()


def write_stl(mesh, path):
    mesh.calc_loop_triangles()
    triangle_record = struct.Struct("<12fH")
    header = b"Laufabraud stamp | coordinates in millimeters".ljust(80, b"\0")
    with path.expanduser().open("wb") as output:
        output.write(header)
        output.write(struct.pack("<I", len(mesh.loop_triangles)))
        for triangle in mesh.loop_triangles:
            coords = [value for index in triangle.vertices for value in mesh.vertices[index].co]
            output.write(triangle_record.pack(*triangle.normal, *coords, 0))


def main():
    if "--" in sys.argv:
        arguments = sys.argv[sys.argv.index("--") + 1:]
    elif IMAGE_PATH:
        arguments = [bpy.path.abspath(IMAGE_PATH), *GUI_OPTIONS]
    else:
        raise SystemExit("Pass the image after -- on the command line, or set IMAGE_PATH for Run Script.")
    options = parse_options(arguments)
    if bpy.app.background:
        if not (options.stl or options.blend):
            raise SystemExit("In background mode, provide --stl, --blend, or both.")
        bpy.ops.wm.read_factory_settings(use_empty=True)

    vector_geometry = generated_svg_geometry(options)
    if vector_geometry is None:
        size_mm = options.size_mm if options.size_mm is not None else DEFAULT_SIZE_MM
        backing_mask, blade_mask = read_masks(options)
        ys, xs = np.nonzero(backing_mask)
        bounds_min = np.array([xs.min(), ys.min()])
        bounds_max = np.array([xs.max() + 1, ys.max() + 1])
        origin = (bounds_min + bounds_max) / 2
        scale = size_mm / max(bounds_max - bounds_min)
        backing = trace_backing(backing_mask, scale, origin, options.detail_mm)
        blades = list(trace_strokes(blade_mask, scale, origin, options))
    else:
        backing, blades, size_mm = vector_geometry
    if not blades:
        raise ValueError("No usable strokes found. Check --blade-color, --tolerance and --min-stroke-mm.")
    widths = [width for _, width in blades]
    narrowest, widest = min(widths), max(widths)
    if narrowest <= options.edge_mm:
        raise ValueError(
            f"The narrowest blade root is {narrowest:.3g} mm. "
            f"Set --edge-mm below that width or use --root-mm to override the measurement."
        )
    vertices, faces = mesh_geometry(backing, blades, options)
    mesh = bpy.data.meshes.new("Laufabrauð stamp")
    try:
        mesh.from_pydata(vertices, [], faces)
        validate_mesh(mesh)
    except Exception:
        bpy.data.meshes.remove(mesh)
        raise
    stamp = bpy.data.objects.new("Laufabrauð stamp", mesh)
    bpy.context.collection.objects.link(stamp)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 0.001
    scene.unit_settings.length_unit = "MILLIMETERS"
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    stamp.select_set(True)
    bpy.context.view_layer.objects.active = stamp
    if not bpy.app.background:
        for area in bpy.context.screen.areas:
            if area.type == "VIEW_3D":
                view = area.spaces.active.region_3d
                view.view_location = (0, 0, options.base_mm / 2)
                view.view_distance = max(size_mm * 1.65, options.base_mm + options.height_mm)
    if options.stl:
        write_stl(mesh, options.stl)
    if options.blend:
        bpy.ops.wm.save_as_mainfile(filepath=str(options.blend.expanduser().resolve()))
    if options.root_mm is None:
        width_label = f"{narrowest:.3g}" if narrowest == widest else f"{narrowest:.3g}–{widest:.3g}"
        print(f"Root widths from drawing: {width_label} mm.")
    print(f"Generated a watertight stamp with {len(blades)} blades and a {options.edge_mm:g} mm edge.")


if __name__ == "__main__":
    main()
