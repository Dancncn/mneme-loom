"""Map each top independently, preserving the same source set and synthesis flags."""

import csv
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path("build/synth")
TOPS = ("dot64", "dot64_mem", "dot64_select", "read_latency", "loom_soc")
MODES = ("threshold", "policies", "history", "history_shift")


def synthesize(name, sources):
    directory = ROOT / name
    directory.mkdir(parents=True, exist_ok=True)
    top = "plan_cost" if name in MODES else name
    param = f"chparam -set MODE {MODES.index(name)} plan_cost" if name in MODES else ""
    script = directory / "run.ys"
    # Restore the same elaborated design before each target-specific flow.
    script.write_text(f"""read_verilog -sv -Ibuild {sources}
{param}
hierarchy -check -top {top}
design -save source
proc
flatten
opt
memory_collect
opt_clean
check -assert
write_json {directory}/inferred.json

design -load source
synth -top {top} -flatten
check -assert
write_json {directory}/gates.json
write_verilog -noattr {directory}/generic.v
tee -o {directory}/generic.json stat -json

design -load source
synth_xilinx -family xc7 -flatten -noiopad -noclkbuf -top {top}
check -assert
write_verilog -noattr {directory}/xc7.v
tee -o {directory}/xc7.json stat -json
""", encoding="ascii")
    subprocess.run(["yosys", "-ql", directory / "yosys.log", script], check=True)

    cells = json.loads((directory / "inferred.json").read_text())["modules"][top]["cells"]
    memories = {}
    multipliers = products = 0
    for cell_name, cell in cells.items():
        params = cell["parameters"]
        if cell["type"] == "$mem_v2":
            memories[cell_name] = (int(params["SIZE"], 2), int(params["WIDTH"], 2))
        if cell["type"] == "$mul":
            products += 1
            fields = ("A_WIDTH", "B_WIDTH", "A_SIGNED", "B_SIGNED", "Y_WIDTH")
            if tuple(int(params[k], 2) for k in fields) == (8, 8, 1, 1, 16):
                multipliers += 1
    if multipliers != int(name != "read_latency"):
        raise ValueError(f"{name}: unexpected number of INT8 products: {multipliers}")

    def counts(target):
        stats = json.loads((directory / f"{target}.json").read_text())["design"]
        return stats["num_cells_by_type"]

    # $scopeinfo is hierarchy metadata, not a logic cell.
    gates = counts("generic")
    fpga = counts("xc7")
    return {
        "design": name,
        "generic_cells": sum(v for k, v in gates.items() if k != "$scopeinfo"),
        "generic_ff": sum(v for k, v in gates.items() if "DFF" in k),
        "all_mul": products,
        "int8_mul": multipliers,
        "memory_bits": sum(n * w for n, w in memories.values()),
        "lut": sum(fpga.get(f"LUT{i}", 0) for i in range(1, 7)),
        "ff": sum(v for k, v in fpga.items() if k.startswith("FD")),
        "dsp": fpga.get("DSP48E1", 0),
        "lutram": sum(v for k, v in fpga.items() if k.startswith("RAM") and not k.startswith("RAMB")),
        "ramb18": fpga.get("RAMB18E1", 0),
        "ramb36": fpga.get("RAMB36E1", 0),
        "carry4": fpga.get("CARRY4", 0),
        "memories": " ".join(f"{k}={n}x{w}" for k, (n, w) in sorted(memories.items())),
    }


if __name__ == "__main__":
    ROOT.mkdir(parents=True, exist_ok=True)
    version = subprocess.check_output(["yosys", "-V"], text=True)
    (ROOT / "version.txt").write_text(version)
    print(version.strip())
    rows = []
    for design in TOPS + MODES:
        row = synthesize(design, " ".join(sys.argv[1:]))
        rows.append(row)
        print(f"{design:14} {row['generic_cells']:6} generic cells | "
              f"{row['lut']:5} LUT {row['ff']:5} FF {row['dsp']:2} DSP {row['lutram']:3} LUTRAM", flush=True)
    with (ROOT / "resources.csv").open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
