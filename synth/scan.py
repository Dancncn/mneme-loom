"""Map the retrieval engine's logic to SKY130 HD and time it before layout.

Every scan_ram becomes a set of ports, because this flow has no SRAM macros. The
report lists RAM bits separately. Paths that start at a RAM get the input delay
in asic.sdc (2 ns) as their access time, which real macros would exceed.
"""

import csv
import json
import re
import sys

from asic import analyze, buffer_loads, yosys
from sky130 import HASHES, ROOT, liberty, prepare

TOPS = ("scan_array", "scan_topk", "scan_residency", "scan_engine")
LIB = liberty("tt_025C_1v80")
PERIOD = 20.0


def synthesize(top, sources):
    directory = ROOT / top
    directory.mkdir(exist_ok=True)
    yosys(directory, "map", f"""read_liberty -lib -ignore_miss_func {LIB}
read_verilog -sv {sources}
hierarchy -check -top {top}
setattr -mod -set keep_hierarchy 1 *scan_ram*
proc
flatten
tee -o {directory}/rams.txt select -list t:*scan_ram*
expose -evert t:*scan_ram*
synth -top {top} -flatten -noabc
dfflibmap -prepare -liberty {LIB}
abc -liberty {LIB} -constr {ROOT}/abc.constr -D {int(PERIOD * 1000)} -dont_use sky130_fd_sc_hd__lpflow_* -dont_use sky130_fd_sc_hd__probe*
opt -fast
dfflibmap -map-only -liberty {LIB}
setundef -zero
delete t:$scopeinfo
clean -purge
check -assert -mapped
write_json {directory}/design.json
""")
    design = json.loads((directory / "design.json").read_text())
    module = design["modules"][top]
    # RAM clock pins and constant RAM pins are not timing endpoints.
    for name, port in list(module["ports"].items()):
        if name.endswith(".clk") or all(isinstance(bit, str) for bit in port["bits"]):
            del module["ports"][name]
    # OpenSTA cannot parse array indices of generate blocks inside port names.
    for table in ("ports", "netnames"):
        module[table] = {name.replace("[", "_").replace("]", "_") if ".ram." in name else name: x
                         for name, x in module[table].items()}
    constants = {f"{name}[{i}]" for name, port in module["ports"].items()
                 for i, bit in enumerate(port["bits"]) if isinstance(bit, str)}
    buffer_loads(module)
    (directory / "buffered.json").write_text(json.dumps(design))
    yosys(directory, "export", f"""read_json {directory}/buffered.json
hierarchy -check -top {top}
check -assert -mapped
rename -wire -suffix _reg t:sky130_fd_sc_hd__*dfxtp*
tee -o {directory}/stat.json stat -json -liberty {LIB}
write_verilog -simple-lhs -noattr -noexpr -nodec {directory}/mapped.v
""")
    stats = json.loads((directory / "stat.json").read_text())["design"]
    counts = stats["num_cells_by_type"]
    if stats["num_memories"] or not all(k.startswith("sky130_fd_sc_hd__") for k in counts):
        raise ValueError(f"Incomplete mapping of {top}")
    return {"cells": stats["num_cells"], "area_um2": stats["area"],
            "ff": sum(n for k, n in counts.items() if "dfxtp" in k)}, constants


def ram_bits(sources) -> dict:
    out = {}
    for path in sources:
        text = open(path, encoding="utf8").read()
        for width, depth, name in re.findall(
                r"scan_ram #\(\.WIDTH\((\d+)\), \.DEPTH\((\d+)\)\) (\w+)", text):
            copies = 4 if name == "ram" else 1        # One query store per lane group.
            out[name if name != "ram" else "query_ram"] = int(width) * int(depth) * copies
    return out


if __name__ == "__main__":
    prepare()
    (ROOT / "abc.constr").write_text("set_driving_cell sky130_fd_sc_hd__buf_1\nset_load 5\n")
    bits = ram_bits(sys.argv[1:])
    print("RAM bits", bits, "total", sum(bits.values()))
    rows = []
    for top in TOPS:
        stats, constants = synthesize(top, " ".join(sys.argv[1:]))
        for corner in HASHES:
            row = analyze(ROOT / top, top, corner, stats, PERIOD, constants)
            rows.append(row)
            print(f"{top:15} {corner} {stats['cells']:7} cells {stats['area_um2']:10.0f} um^2 "
                  f"limit {row['setup_limit_mhz']:7.2f} MHz  {row['setup_from']} -> "
                  f"{row['setup_to']}", flush=True)
    with (ROOT / "scan_timing.csv").open("w", newline="") as output:
        writer = csv.DictWriter(output, rows[0])
        writer.writeheader()
        writer.writerows(rows)
