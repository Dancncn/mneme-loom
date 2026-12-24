"""Stream the routed SKY130 HD core to GDSII and verify a fresh readback."""

import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path("build/physical")
PLATFORM = ROOT / "platform"
TOP = "loom_soc"

# Allow a local wheel without installing into the system Python.
sys.path.insert(0, str(ROOT / "klayout-pkg"))
import klayout.db as db


def read_def(source, tech):
    options = tech.load_layout_options
    config = options.lefdef_config
    config.read_lef_with_def = False  # Load only the pinned technology and cell LEFs.
    config.lef_files = [str((PLATFORM / "lef" / name).resolve()) for name in
                        ("sky130_fd_sc_hd.tlef", "sky130_fd_sc_hd_merged.lef")]
    options.lefdef_config = config
    layout = db.Layout()
    layout.read(str(source), options)
    if not layout.has_cell(TOP):
        raise ValueError(f"Missing DEF design {TOP}")
    return layout


def merge(layout):
    # Retain DEF routing and generated vias. Replace LEF abstracts with real
    # library geometry, then copy just the hierarchy reachable from the core.
    for cell in layout.each_cell():
        if cell.name != TOP and not cell.name.startswith("VIA_"):
            cell.clear()
    layout.read(str(PLATFORM / "gds/sky130_fd_sc_hd.gds"))
    stream = db.Layout()
    stream.dbu = layout.dbu
    stream.create_cell(TOP).copy_tree(layout.cell(TOP))
    missing = sorted(cell.name for cell in stream.each_cell() if cell.is_empty())
    if missing:
        raise ValueError(f"Missing GDS geometry for {missing}")
    return stream


def check_fillers(layout):
    # DRC on merged polygons can miss two electrically different shapes
    # touching. Check direct intersections before merging LI geometry.
    top = layout.top_cell()
    li = layout.find_layer(67, 20)
    signals = db.Region(top.shapes(li))
    rails = db.Region()
    for inst in top.each_inst():
        if inst.cell.name.startswith("sky130_fd_sc_hd__fill_"):
            rails.insert(db.Region(inst.cell.shapes(li)).transformed(inst.trans))
    if rails.is_empty():
        raise ValueError("Missing filler rail geometry")
    overlaps = (signals & rails).count()
    if overlaps:
        raise ValueError(f"Local interconnect overlaps filler rails in {overlaps} places")


def inventory(layout):
    top = layout.top_cell()
    if top is None or top.name != TOP:
        raise ValueError(f"Expected one top cell named {TOP}")
    masters = Counter(inst.cell.name for inst in top.each_inst())
    routes = {}
    for metal in range(1, 6):
        layer = layout.find_layer(67 + metal, 20)
        if layer is None or top.shapes(layer).is_empty():
            raise ValueError(f"Missing met{metal} routing")
        routes[f"met{metal}"] = top.shapes(layer).size()
    boundary = layout.find_layer(235, 4)  # prBoundary.boundary
    if boundary is None or top.shapes(boundary).size() != 1:
        raise ValueError("Expected a single die outline")
    box = top.bbox_per_layer(boundary)
    return {
        "top": top.name,
        "dbu_um": round(layout.dbu, 9),
        "die_um": [round(x * layout.dbu, 6) for x in (box.left, box.bottom, box.right, box.top)],
        "components": sum(n for name, n in masters.items() if not name.startswith("VIA_")),
        "via_instances": sum(n for name, n in masters.items() if name.startswith("VIA_")),
        "top_metal_shapes": routes,
        "masters": dict(sorted(masters.items())),
        "cells": sorted(cell.name for cell in layout.each_cell()),
    }


def export(source):
    # Power stripes and access vias alone can populate all five metal
    # layers in a pre-route DEF. Require regular net routing as well.
    text = source.read_text()
    nets = re.search(r"^NETS\s+\d+\s*;(.*?)^END NETS", text, re.M | re.S)
    if not nets or not re.search(r"\+\s+ROUTED\s", nets[1]):
        raise ValueError("DEF has no routed signal nets")
    tech = db.Technology()
    tech.load(str(PLATFORM / "sky130hd.lyt"))
    stream = merge(read_def(source, tech))
    expected = inventory(stream)
    # Cross-check OpenROAD's rectangular DIEAREA and component count independently.
    units = int(re.search(r"UNITS DISTANCE MICRONS (\d+)", text)[1])
    point = r"\(\s*(-?\d+)\s+(-?\d+)\s*\)"
    area = re.search(rf"DIEAREA\s+{point}\s+{point}\s*;", text)
    if not area or [int(x) / units for x in area.groups()] != expected["die_um"]:
        raise ValueError("GDS boundary differs from DEF DIEAREA")
    if int(re.search(r"\bCOMPONENTS\s+(\d+)\s*;", text)[1]) != expected["components"]:
        raise ValueError("GDS component count differs from DEF")

    options = tech.save_layout_options
    options.gds2_write_timestamps = False
    temporary = source.with_suffix(".tmp.gds")
    stream.write(str(temporary), options)
    check = db.Layout()
    check.read(str(temporary))
    check_fillers(check)
    if inventory(check) != expected:
        raise ValueError("GDSII readback differs from the merged hierarchy")
    temporary.replace(source.with_suffix(".gds"))
    return expected


if __name__ == "__main__":
    report = export(ROOT / f"{TOP}.def")
    (ROOT / "gds.json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"PASS: {TOP} GDSII, {report['components']} components, "
          f"{report['via_instances']} vias, met1..5, die {report['die_um']} um")
