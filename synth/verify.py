"""Exercise mapped netlists using the same stimuli as the RTL."""

import subprocess
import sys
from pathlib import Path

from run import MODES, ROOT


def simulate(root, target, library, design, bench, *flags):
    directory = root / design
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


def verify(target, library, root=ROOT):
    simulate(root, target, library, "dot64", "tb_dot64")
    simulate(root, target, library, "read_latency", "tb_read_latency")
    for mode, name in enumerate(MODES):
        simulate(root, target, library, name, "tb_plan_cost", f"-DGATE_MODE={mode}")
    trace = simulate(root, target, library, "loom_soc", "tb_gate_soc")
    (root / f"{target}.trace").write_bytes(trace)
    if trace != (root / "rtl.trace").read_bytes():
        sys.exit(f"CPU event mismatch: compare {root}/{target}.trace with rtl.trace")


if __name__ == "__main__":
    verify("generic", [])
    verify("xc7", [Path(sys.argv[1])])
