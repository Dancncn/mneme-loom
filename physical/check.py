"""Check post-route functionality and compare extracted timing with synthesis."""

import csv
import os
from pathlib import Path
import re
import subprocess

ROOT = Path("build/physical")
ASIC = Path("build/asic")


def simulate():
    binary = ROOT / "routed.vvp"
    subprocess.run(["iverilog", "-g2012", "-DROUTED", "-s", "tb_gate_soc", "-o", binary,
                    ASIC / "cells.v", ROOT / "routed.v", "tb/tb_gate_soc.sv"], check=True)
    trace = subprocess.check_output(["vvp", binary])
    (ROOT / "routed.trace").write_bytes(trace)
    if b"PASS:" not in trace or trace != (ASIC / "rtl.trace").read_bytes():
        raise ValueError("Post-route CPU events differ from the RTL trace")
    print(trace.decode().splitlines()[-1])


def timing(before):
    corner = before["corner"]
    log = ROOT / f"{corner}.rpt"
    with log.open("w") as output:
        subprocess.run([os.environ.get("OPENROAD", "openroad"), "-no_init", "-threads", "4",
                        "-exit", "../../physical/timing.tcl"], cwd=ROOT, stdout=output,
                       stderr=subprocess.STDOUT, env=dict(os.environ, CORNER=corner), check=True)
    report = log.read_text()
    if "unconstrained endpoint" in report or "Found 0 partially unannotated drivers." not in report:
        raise ValueError(f"Check constraints and parasitic coverage in {log}")
    # Tie-high outputs and clock load outputs intentionally have no receivers.
    unused = re.search(r"Found (\d+) unannotated drivers\.\n(.*?)Found 0 partially", report, re.S)
    if not unused:
        raise ValueError(f"Missing SPEF coverage summary in {log}")
    pins = unused[2].split()
    if len(pins) != int(unused[1]) or any(
            not re.fullmatch(r"_\d+_/HI|clkload\d+/[XY]", pin) for pin in pins):
        raise ValueError(f"Unexpected driver without extracted RC in {log}")
    setup, hold = map(float, re.findall(r"([-\d.]+)\s+slack \(", report))
    electrical = report.count("(VIOLATED)") - int(setup < 0) - int(hold < 0)
    start, end = re.findall(r"^(?:Startpoint|Endpoint): (\S+)", report, re.M)[:2]
    print(f"{corner}: setup {setup:+.5f} ns, hold {hold:+.5f} ns")
    return dict(corner=corner, period_ns=50, pre_setup_ns=before["setup_slack_ns"],
                post_setup_ns=setup, pre_hold_ns=before["hold_slack_ns"], post_hold_ns=hold,
                electrical_violations=electrical,
                setup_limit_mhz=round(1000 / (50 - setup), 2), setup_from=start, setup_to=end)


if __name__ == "__main__":
    simulate()
    with (ASIC / "timing.csv").open() as source:
        rows = [timing(row) for row in csv.DictReader(source)
                if row["design"] == "loom_soc" and float(row["period_ns"]) == 50]
    if len({r["corner"] for r in rows}) != 3:
        raise ValueError("Missing synthesis timing corners")
    with (ROOT / "timing.csv").open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    if (ROOT / "eco_drc.rpt").read_text().strip():
        raise ValueError("Review detailed routing violations in eco_drc.rpt")
    finish = (ROOT / "finish.log").read_text()
    for message in ("Found 0 net violations.", "Found 0 pin violations.",
                    "All shapes on net VDD are connected.", "All shapes on net VSS are connected."):
        if message not in finish:
            raise ValueError(f"Missing physical check in finish.log: {message}")
    if any(min(r["post_setup_ns"], r["post_hold_ns"]) < 0 for r in rows):
        raise ValueError("20 MHz timing violations, see timing.csv")
    if any(r["electrical_violations"] for r in rows):
        raise ValueError("Slew or capacitance violations, see timing.csv")
    print("PASS: route, power connectivity, antenna and three-corner timing checks")
