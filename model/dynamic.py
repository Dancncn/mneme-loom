"""Synthetic, policy-independent schedules for the CPU-driven memory experiment."""

import random
from pathlib import Path

from model.dot64 import LENGTH, dot64

SCENARIOS = ("phases", "jitter", "periodic")
COUNTS = (1, 2, 3, 4, 5, 6, 7, 8, 17, 31)
JOBS = 40
WINDOWS = 256
WINDOW = 32


def uses(job: int) -> int:
    return COUNTS[(job + 3 * (job // len(COUNTS))) % len(COUNTS)]


def schedule(scenario: int, job: int) -> list[int]:
    rng = random.Random(0xD000 + scenario * JOBS + job)
    words = []
    for window in range(WINDOWS):
        if scenario == 1:
            busy = job // 5 % 2
        elif scenario == 2:
            busy = rng.randrange(2)
        elif scenario == 3:
            busy = (window + job) % 8 < 4
        else:
            raise ValueError("Unknown memory scenario")
        delay = rng.randint(11, 15) if busy else rng.randint(1, 3)
        blocked = rng.randint(4, 7) if busy else rng.randint(0, 1)
        words.append((blocked << 5) | delay)
    return words


def generate(directory: Path) -> None:
    directory.mkdir(exist_ok=True, parents=True)
    with (directory / "dynamic.txt").open("w", encoding="ascii", newline="\n") as data, \
            (directory / "service.hex").open("w", encoding="ascii", newline="\n") as service:
        print(len(SCENARIOS) * JOBS, file=data)
        for scenario in range(1, len(SCENARIOS) + 1):
            # Identical operands and job order across environments. Rotate the
            # counts to avoid locking short jobs to the quiet phase.
            rng = random.Random(0x4D35)
            for job in range(JOBS):
                n = uses(job)
                print(n, scenario, file=data)
                a = [rng.randint(-128, 127) for _ in range(LENGTH)]
                print(*a, file=data)
                for _ in range(n):
                    b = [rng.randint(-128, 127) for _ in range(LENGTH)]
                    print(dot64(a, b), *b, file=data)
                print(*(f"{x:02x}" for x in schedule(scenario, job)), file=service)


if __name__ == "__main__":
    generate(Path("build"))
