"""Generate one reusable A and a sequence of distinct B vectors for M2."""

import argparse
import random
from pathlib import Path

from model.dot64 import LENGTH, dot64


def write_workload(path: Path) -> None:
    rng = random.Random(0x4D32)
    a = [rng.randint(-128, 127) for _ in range(LENGTH)]
    # Exercise both INT8 limits across tile and word boundaries.
    a[15:17] = [-128, 127]
    count = 64
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="ascii", newline="\n") as output:
        print(count, *a, sep="\n", file=output)
        for _ in range(count):
            b = [rng.randint(-128, 127) for _ in range(LENGTH)]
            print(dot64(a, b), *b, sep="\n", file=output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    write_workload(parser.parse_args().output)
