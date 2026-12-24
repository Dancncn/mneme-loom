"""Draw placed LEF footprints and routed DEF centerlines, not a mask view.

Run with Python 3.9+, Pillow 9.1+ and DejaVu Sans / Mono. The detail uses the same geometry
as the full die. Vias, pin shapes and intra-cell polygons are not drawn.
"""

from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFont


ROOT = Path("build/physical")
LEF = ROOT / "platform/lef"
COLORS = {"li1": "#9987dc", "met1": "#39bcef", "met2": "#f98d55",
          "met3": "#45e4ad", "met4": "#e376ca", "met5": "#ffda6b"}
WHITE, GRAY, CYAN = "#eef7ff", "#a0b5ca", "#76e7ef"


def layer_widths():
    widths = {}
    layer = None
    for line in (LEF / "sky130_fd_sc_hd.tlef").read_text(encoding="utf-8").splitlines():
        if line.startswith("LAYER "):
            layer = line.split()[1]
        elif line.startswith("  WIDTH ") and layer in COLORS:
            widths.setdefault(layer, float(line.split()[1]))
    return widths


def placements(section, units):
    sizes = {}
    for line in (LEF / "sky130_fd_sc_hd_merged.lef").read_text(encoding="utf-8").splitlines():
        if line.startswith("MACRO "):
            name = line.split()[1]
        elif line.startswith("  SIZE "):
            fields = line.split()
            sizes[name] = float(fields[1]) * units, float(fields[3]) * units
    placed = re.compile(r"-\s+\S+\s+(\S+).*?\+\s+(?:PLACED|FIXED)\s+"
                        r"\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+(\w+)", re.S)
    for record in section.split(";"):
        match = placed.search(record)
        if match:
            name, x, y, orient = match.groups()
            w, h = sizes[name]
            if orient in ("E", "W", "FE", "FW"):
                w, h = h, w
            yield int(x), int(y), int(x) + w, int(y) + h


def routes(section, units, widths):
    # Each NEW path restarts on its own layer. A star repeats a coordinate.
    # Ignore endpoint extensions when drawing centerlines.
    path = re.compile(r"\b(?:ROUTED|NEW|FIXED|COVER)\s+(\w+)\s*(\d+)?(.*?)(?=\bNEW\b|;)", re.S)
    point = re.compile(r"\(\s*(\*|-?\d+)\s+(\*|-?\d+)(?:\s+-?\d+)?\s*\)")
    for layer, width, geometry in path.findall(section):
        size = int(width) if width else units * widths[layer]
        last = None
        for x, y in point.findall(geometry):
            xy = (last[0] if x == "*" else int(x), last[1] if y == "*" else int(y))
            if last and last != xy:
                yield layer, (*last, *xy, size)
            last = xy


def read_layout(path):
    text = path.read_text(encoding="utf-8")
    units = int(re.search(r"UNITS DISTANCE MICRONS (\d+)", text)[1])
    die = tuple(map(int, re.findall(r"-?\d+", re.search(r"DIEAREA ([^;]+);", text)[1])))

    def section(name):
        match = re.search(rf"^{name}\s+(\d+)\s*;", text, re.M)
        if not match and name == "SPECIALNETS":
            return 0, ""
        return int(match[1]), text[match.end():text.index(f"END {name}", match.end())]

    components, records = section("COMPONENTS")
    cells = list(placements(records, units))
    if len(cells) != components:
        raise ValueError("DEF contains unplaced or unrecognized components")
    net_count, signals = section("NETS")
    widths = layer_widths()
    wires = {name: [] for name in COLORS}
    for layer, segment in routes(signals, units, widths):
        wires[layer].append(segment)
    if not any(wires.values()):
        raise ValueError("No routed signal paths in DEF")
    wires["power"] = [line for _, line in routes(section("SPECIALNETS")[1], units, widths)]
    return units, die, cells, net_count, wires


def viewport(box, pixels, cells, wires):
    x0, y0, x1, y1 = box
    scale = 2 * pixels / max(x1 - x0, y1 - y0)
    image = Image.new("RGB", (pixels * 2, pixels * 2), "#09131f")
    draw = ImageDraw.Draw(image, "RGBA")
    for x, y, r, t in cells:
        if r >= x0 and x <= x1 and t >= y0 and y <= y1:
            draw.rectangle(((x - x0) * scale, (y1 - t) * scale,
                            (r - x0) * scale, (y1 - y) * scale), "#23364d", "#0e1c30")
    for layer, lines in wires.items():
        color = "#a7c1dc60" if layer == "power" else COLORS[layer] + "ed"
        for x, y, r, t, width in lines:
            if min(x, r) <= x1 and max(x, r) >= x0 and min(y, t) <= y1 and max(y, t) >= y0:
                draw.line(((x - x0) * scale, (y1 - y) * scale,
                           (r - x0) * scale, (y1 - t) * scale),
                          color, max(1, round(width * scale)))
    return image.resize((pixels, pixels), Image.Resampling.LANCZOS)


def render(source, output):
    units, (x, y, r, t), cells, nets, wires = read_layout(source)
    width, height = (r - x) / units, (t - y) / units
    side = max(r - x, t - y)
    cx, cy = (r + x) / 2, (t + y) / 2
    frame = Image.new("RGB", (2632, 1920), "#07101a")
    draw = ImageDraw.Draw(frame)

    def label(left, top, value, size=36, color=WHITE, anchor="lt", mono=False):
        font = "DejaVuSansMono.ttf" if mono else "DejaVuSans.ttf"
        draw.text((left, top), value, font=ImageFont.truetype(font, size),
                  fill=color, anchor=anchor)

    def view(left, top, pixels, span):
        half = span / 2
        box = (cx - half, cy - half, cx + half, cy + half)
        frame.paste(viewport(box, pixels, cells, wires), (left, top))
        draw.rectangle((left, top, left + pixels, top + pixels), outline="#50677b", width=2)
        bar = max(n for n in [.1, .2, .5, 1, 2, 5, 10, 20, 50, 100, 200] if n < span / units / 3)
        end = left + round(bar * units * pixels / span)
        base = top + pixels + 45
        draw.line((left, base, end, base), fill=WHITE, width=5)
        for edge in (left, end):
            draw.line((edge, base - 9, edge, base + 9), fill=WHITE, width=3)
        label(end + 20, base, f"{bar} µm", 30, anchor="lm", mono=True)

    label(64, 48, "Mneme Loom", 70)
    label(2568, 72, "loom_soc   /   SKY130 HD   /   OpenROAD", 36, GRAY, "rt", True)
    view(64, 172, 1600, side)
    view(1748, 172, 820, side * 820 / 1600 / 6)
    # The outlined square corresponds exactly to the enlarged window.
    half = 820 / 12
    draw.rectangle((864 - half, 972 - half, 864 + half, 972 + half), outline=WHITE, width=4)
    label(1664, 1817, f"{width:g} × {height:g} µm", 32, GRAY, "rm", True)
    label(2568, 1037, "6× DETAIL", 32, CYAN, "rm", True)
    for i, (title, value) in enumerate([("Placed instances", len(cells)), ("Signal & clock nets", nets)]):
        label(1748, 1152 + 80 * i, title, 40)
        label(2568, 1152 + 80 * i, f"{value:,}", 40, CYAN, "rt", True)
    draw.line((1748, 1350, 2568, 1350), fill="#334962", width=2)
    legend = [(name.upper(), color) for name, color in COLORS.items() if wires[name]]
    if wires["power"]:
        legend.append(("Power", "#8099b5"))
    for i, (name, color) in enumerate(legend):
        left = 1748 + i % 2 * 420
        top = 1416 + i // 2 * 74
        draw.rectangle((left, top + 8, left + 60, top + 22), color)
        label(left + 84, top, name, 36, mono=True)
    label(1748, 1740, "Cell footprints and routed paths", 34, GRAY)
    label(1748, 1798, "Vias and pin shapes omitted", 34, GRAY)
    frame.save(output)
    frame.resize((1645, 1200), Image.Resampling.LANCZOS).save(
        output.with_suffix(".jpg"), quality=90, subsampling=0)


if __name__ == "__main__":
    render(ROOT / "loom_soc.def", ROOT / "layout.png")
