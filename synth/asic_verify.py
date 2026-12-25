"""Generate zero-delay cell models from the mapping library and test the netlists."""

import csv
import itertools
import subprocess

from asic import PERIODS
from run import MODES, TOPS
from sky130 import HASHES, ROOT, liberty
from verify import verify

LIBERTY = liberty("tt_025C_1v80")


def check_timing():
    # The short period is a stress test. Both runs must agree on the
    # single-cycle setup bound and hold slack of the very same netlist.
    with (ROOT / "timing.csv").open() as timing:
        rows = list(csv.DictReader(timing))
    expected = set(itertools.product(TOPS + MODES, HASHES, PERIODS))
    results = {(r["design"], r["corner"], float(r["period_ns"])): r for r in rows}
    if results.keys() != expected or len(rows) != len(expected):
        raise ValueError("Incomplete or duplicated STA coverage")
    for (design, corner, period), row in results.items():
        other = results[design, corner, max(PERIODS)]
        for field in ("period_bound_ns", "hold_slack_ns"):
            if abs(float(row[field]) - float(other[field])) > 0.0001:
                raise ValueError(f"{design} {corner}: inconsistent {field}")
        if (float(row["hold_slack_ns"]) < 0 or int(row["slew_violations"])
                or float(other["setup_slack_ns"]) < 0):
            raise ValueError(f"{design} {corner}: inspect timing.csv and path reports")
    print(f"PASS: {len(rows)} STA reports, hold and slew checks, setup at {max(PERIODS):g} ns")


if __name__ == "__main__":
    # Six unused clock-gating cells have no GCLK function. Icarus will reject
    # any design instantiating a cell for which no model was generated.
    cells = ROOT / "cells.v"
    subprocess.run(["yosys", "-ql", ROOT / "cells.log", "-p",
                    f"read_liberty -ignore_miss_func {LIBERTY}; "
                    f"write_verilog -noattr {cells}"], check=True)
    verify("mapped", [cells], ROOT)
    check_timing()
