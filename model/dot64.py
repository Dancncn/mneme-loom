"""Signed INT8 dot product and reproducible input pairs for tb_dot64."""

import argparse
import random
from collections.abc import Iterator, Sequence
from pathlib import Path

LENGTH = 64
SEED = 0x4D4C  # ML
RANDOM_CASES = 128


def dot64(a: Sequence[int], b: Sequence[int]) -> int:
    """Return the exact signed INT32 sum of 64 signed INT8 products."""
    for vector in (a, b):
        if len(vector) != LENGTH:
            raise ValueError("each vector must contain 64 elements")
        for value in vector:
            if type(value) is not int:
                raise TypeError("INT8 elements must be integers")
            if not -128 <= value <= 127:
                raise ValueError("INT8 elements must be in [-128, 127]")

    # All sums are in [-1_040_384, 1_048_576], so INT32 never wraps.
    return sum(x * y for x, y in zip(a, b))


def vectors() -> Iterator[tuple[str, list[int], list[int]]]:
    yield "zero", [0] * LENGTH, [0] * LENGTH
    yield "mixed", [-5, 6, -7, 8] * 16, [3, -2, -4, 5] * 16
    yield "min_min", [-128] * LENGTH, [-128] * LENGTH
    yield "min_max", [-128] * LENGTH, [127] * LENGTH
    yield "max_max", [127] * LENGTH, [127] * LENGTH
    yield "cancel", [-128] * LENGTH, [127] * 32 + [-127] * 32
    yield "first_only", [-128] + [0] * 63, [1] * LENGTH
    yield "last_only", [127] * LENGTH, [0] * 63 + [-128]

    rng = random.Random(SEED)
    for i in range(RANDOM_CASES):
        a = [rng.randint(-128, 127) for _ in range(LENGTH)]
        b = [rng.randint(-128, 127) for _ in range(LENGTH)]
        yield f"random_{i:03d}", a, b


def write_vectors(path: Path) -> None:
    cases = list(vectors())
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="ascii", newline="\n") as output:
        print(len(cases), file=output)
        for name, a, b in cases:
            print(name, dot64(a, b), file=output)
            for x, y in zip(a, b):
                print(x, y, file=output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="output vector file")
    write_vectors(parser.parse_args().output)
