"""SKY130 HD standard-cell mapping and single-clock pre-layout STA."""

import csv
import itertools
import json
import os
import re
import subprocess
import sys
from collections import defaultdict

from run import TOPS, MODES
from sky130 import HASHES, ROOT, liberty, prepare

LIB = liberty("tt_025C_1v80")
PERIODS = (20.0, 50.0)


def buffer_loads(module):
    # ABC sees a shared register enable as one output, even when it drives
    # dozens of pins. Split large loads after FF mapping, leaving CTS for P&R.
    loads = defaultdict(list)
    cells = module["cells"]
    clock, = module["ports"]["clk"]["bits"]
    for cell in cells.values():
        for pin, bits in cell["connections"].items():
            bit, = bits  # SKY130 HD mapped pins are scalar.
            if cell["port_directions"][pin] == "input" and isinstance(bit, int) and bit != clock:
                loads[bit].append(bits)
    last = max(b for net in module["netnames"].values() for b in net["bits"]
               if isinstance(b, int))
    ids = itertools.count(last + 1)
    fanout = 6
    for bit, sinks in loads.items():
        while len(sinks) > fanout:
            upstream = []
            for start in range(0, len(sinks), fanout):
                branch = next(ids)
                for pin in sinks[start:start + fanout]:
                    pin[0] = branch
                source = [bit]
                cells[f"fanout_buf_{branch}"] = {
                    "type": "sky130_fd_sc_hd__buf_2",
                    "port_directions": {"A": "input", "X": "output"},
                    "connections": {"A": source, "X": [branch]},
                }
                upstream.append(source)
            sinks = upstream


def yosys(directory, name, commands):
    script = directory / f"{name}.ys"
    script.write_text(commands, encoding="ascii")
    subprocess.run(["yosys", "-ql", script.with_suffix(".log"), script], check=True)


def synthesize(directory, top, param, sources):
    directory.mkdir(exist_ok=True)
    yosys(directory, "map", f"""read_liberty -lib -ignore_miss_func {LIB}
read_verilog -sv -Ibuild {sources}
{param}
hierarchy -check -top {top}
synth -top {top} -flatten -noabc
dfflibmap -prepare -liberty {LIB}
abc -liberty {LIB} -constr {ROOT}/abc.constr -D {int(PERIODS[0] * 1000)} -dont_use sky130_fd_sc_hd__lpflow_* -dont_use sky130_fd_sc_hd__probe*
opt -fast
dfflibmap -map-only -liberty {LIB}
setundef -zero
delete t:$scopeinfo
clean -purge
check -assert -mapped
write_json {directory}/design.json
""")
    design = json.loads((directory / "design.json").read_text())
    if directory.name == "threshold":
        if design["modules"][top]["ports"]["prepared_hit"]["bits"] != ["0"]:
            raise ValueError("The threshold-only design must tie prepared_hit low")
    buffer_loads(design["modules"][top])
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
    if stats["num_memories"] or stats["area"] <= 0 or not all(
            k.startswith("sky130_fd_sc_hd__") for k in counts):
        raise ValueError(f"Incomplete mapping of {top}")
    return {"cells": stats["num_cells"], "area_um2": stats["area"],
            "ff": sum(n for k, n in counts.items() if "dfxtp" in k)}


def analyze(directory, top, corner, stats, period, constants=()):
    log = directory / f"{corner}_{period:g}ns.rpt"
    with log.open("w") as output:
        subprocess.run(["sta", "-no_init", "-no_splash", "-exit", "../../../synth/sta.tcl"],
                       cwd=directory, env=dict(os.environ, TOP=top, CORNER=corner,
                                               PERIOD_NS=str(period)),
                       stdout=output, stderr=subprocess.STDOUT, check=True)
    report = log.read_text()
    # OpenSTA 2.0.17 warns when the default precedes the operating_conditions
    # definition. sta.tcl selects the condition explicitly after read_liberty.
    lines = report.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("Warning") and f"default_operating_condition {corner} not found." in line:
            continue
        # The only endpoint without a timing path is a verified constant.
        if (directory.name == "threshold" and line == "Warning: There is 1 unconstrained endpoint."
                and lines[i + 1].strip() == "prepared_hit"):
            continue
        # Output bits tied to a constant have no timing path either.
        found = re.match(r"Warning: There (?:is|are) (\d+) unconstrained endpoints?\.", line)
        if found and constants and {x.strip() for x in lines[i + 1:i + 1 + int(found[1])]} <= constants:
            continue
        if line.startswith(("Error", "Warning")):
            raise ValueError(f"{log}: {line}")
    if f"registers {stats['ff']}\n" not in report or not stats["ff"]:
        raise ValueError(f"Register count mismatch in {log}")
    paths, transitions = report.split("transition checks")
    setup, hold = map(float, re.findall(r"([-\d.]+)\s+slack \(", paths))
    start, end = re.findall(r"^(?:Startpoint|Endpoint): (\S+)", paths, re.M)[:2]
    return {"design": directory.name, "corner": corner, **stats,
            "period_ns": period, "setup_slack_ns": setup, "hold_slack_ns": hold,
            "period_bound_ns": round(period - setup, 5),
            "setup_limit_mhz": round(1000 / (period - setup), 2),
            "slew_violations": transitions.count("(VIOLATED)"),
            "setup_from": start, "setup_to": end}


if __name__ == "__main__":
    prepare()
    (ROOT / "abc.constr").write_text("set_driving_cell sky130_fd_sc_hd__buf_1\nset_load 5\n")
    versions = [subprocess.check_output(cmd, text=True).strip()
                for cmd in (["yosys", "-V"], ["sta", "-version"])]
    (ROOT / "versions.txt").write_text(f"{versions[0]}\nOpenSTA {versions[1]}\n")
    rows = []
    for name in TOPS + MODES:
        directory = ROOT / name
        top = "plan_cost" if name in MODES else name
        param = f"chparam -set MODE {MODES.index(name)} plan_cost" if name in MODES else ""
        stats = synthesize(directory, top, param, " ".join(sys.argv[1:]))
        for corner, period in itertools.product(HASHES, PERIODS):
            row = analyze(directory, top, corner, stats, period)
            rows.append(row)
            print(f"{name:14} {corner} {period:g} ns {stats['area_um2']:10.1f} um^2 "
                  f"setup {row['setup_slack_ns']:+9.4f} hold {row['hold_slack_ns']:+8.4f} ns "
                  f"slew violations {row['slew_violations']}", flush=True)
    with (ROOT / "timing.csv").open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
