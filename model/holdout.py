"""M3 evaluation grid. No training latency or operand stream is reused."""

import argparse
import random
from pathlib import Path

from model.dot64 import LENGTH, dot64

LATENCIES = (1, 2, 3, 5, 6, 7, 9, 10, 11, 13, 14, 15)
COUNTS = (1, 2, 3, 4, 5, 6, 7, 8, 17, 31)
CASES = [(n, latency) for latency in LATENCIES for n in COUNTS]


def write_holdout(path: Path) -> None:
    rng = random.Random(0x4D33)

    def vector() -> list[int]:
        return [rng.randint(-128, 127) for _ in range(LENGTH)]

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="ascii", newline="\n") as output:
        print(len(CASES), file=output)
        for n, latency in CASES:
            print(n, latency, file=output)
            a = vector()
            print(*a, file=output)
            for _ in range(n):
                b = vector()
                print(dot64(a, b), *b, file=output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    write_holdout(parser.parse_args().output)
