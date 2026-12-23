"""Exercise both netlist formats using the same stimuli as the RTL."""

import subprocess
import sys
from pathlib import Path

from run import MODES, ROOT


def simulate(target, library, design, bench, *flags):
    directory = ROOT / design
    binary = directory / f"{target}.vvp"
    subprocess.run(["iverilog", "-g2012", "-s", bench, *flags, "-o", binary,
                    *library, directory / f"{target}.v", f"tb/{bench}.sv"], check=True)
    result = subprocess.run(["vvp", binary], stdout=subprocess.PIPE)
    if result.returncode or b"PASS:" not in result.stdout:
        sys.exit(f"{design} ({target}) failed\n{result.stdout.decode()}")
    for line in result.stdout.decode().splitlines():
        if line.startswith("PASS:"):
            print(design, target, line)
    return result.stdout


if __name__ == "__main__":
    for target, library in (("generic", []), ("xc7", [Path(sys.argv[1])])):
        simulate(target, library, "dot64", "tb_dot64")
        simulate(target, library, "read_latency", "tb_read_latency")
        for mode, name in enumerate(MODES):
            simulate(target, library, name, "tb_plan_cost", f"-DGATE_MODE={mode}")
        trace = simulate(target, library, "loom_soc", "tb_gate_soc")
        (ROOT / f"{target}.trace").write_bytes(trace)
        if trace != (ROOT / "rtl.trace").read_bytes():
            sys.exit(f"CPU event mismatch: compare build/synth/{target}.trace with rtl.trace")
