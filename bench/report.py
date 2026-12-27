"""Check the M2 timing model and compare measured cold batches."""

import csv
import sys
from pathlib import Path


def expected_counts(latency: int, n: int, resident: int) -> dict[str, int]:
    # One request and four beats occupy L+4 clocks. While a tile computes,
    # the next tile can fill the other slot. No prefetch across dots.
    burst = latency + 4
    preload = 4 * burst if resident else 0
    fetch = burst if resident else 2 * burst
    dot = fetch + 3 * max(16, fetch) + 16
    return {
        "preload_cycles": preload,
        "first_cycles": 1 + preload + dot,
        "cycles": 1 + preload + n * dot,
        "read_bytes": 64 * (n + 1) if resident else 128 * n,
        "mac_cycles": 64 * n,
        "wait_cycles": preload + n * (dot - 64),
    }


def check_sample(row: dict[str, int]) -> None:
    counts = expected_counts(row["latency"], row["uses"], row["resident"])
    for key, value in counts.items():
        if row[key] != value:
            raise ValueError(f"Expected {key}={value}, measured {row}")


def read_samples(path: Path) -> dict:
    samples = {}
    with path.open(encoding="ascii", newline="") as file:
        for fields in csv.DictReader(file):
            row = {name: int(value) for name, value in fields.items()}
            key = row["latency"], row["uses"], row["resident"]
            if key in samples:
                raise ValueError(f"Duplicate measurement {key}")
            check_sample(row)
            samples[key] = row

    uses = [*range(1, 17), 32, 64]
    latencies = (4, 8, 12)
    required = {(lat, n, mode) for lat in latencies for n in uses for mode in (0, 1)}
    if samples.keys() != required:
        raise ValueError(f"Unexpected or missing cases: {samples.keys() ^ required}")
    return samples


def report(path: Path) -> None:
    samples = read_samples(path)
    uses = sorted({n for _, n, _ in samples})
    latencies = sorted({lat for lat, _, _ in samples})
    print(" L   N |  Blocked total    avg   MAC% | Resident total    avg   MAC%")
    for latency in latencies:
        ties = []
        first_win = None
        for n in uses:
            blocked, resident = (samples[latency, n, mode] for mode in (0, 1))
            if resident["cycles"] == blocked["cycles"]:
                ties.append(n)
            if first_win is None and resident["cycles"] < blocked["cycles"]:
                first_win = n
            line = f"{latency:2} {n:3}"
            for sample in (blocked, resident):
                total = sample["cycles"]
                util = 100 * sample["mac_cycles"] / total
                line += f" | {total:13} {total/n:6.2f} {util:6.2f}"
            print(line)
        tied = ", ".join(map(str, ties)) or "none"
        print(f"L={latency}  Ties (N): {tied}  First SRAM win (N): {first_win}")


if __name__ == "__main__":
    report(Path(sys.argv[1]))
