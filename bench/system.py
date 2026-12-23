"""Check CPU-to-accelerator transactions and summarize firmware-visible timings."""

import csv
import sys
from itertools import product
from pathlib import Path
from statistics import mean

from bench.report import expected_counts
from bench.selection import expected_path
from model.holdout import CASES
from model.plans import Plans, fit

VARIANTS = ("blocked", "resident", "threshold", "serial", "overlap")


def check_run(row: dict[str, int], plans: Plans) -> None:
    n, latency = CASES[row["case_id"]]
    variant = row["variant"]
    mode = expected_path(plans, min(variant, 3), row["first"], n, latency)
    engine = expected_counts(latency, n, mode)
    start = row["start_cycle"]
    dispatch = start + int(variant == 3)
    expected = {
        "latency": latency, "uses": n, "resident": mode,
        "prepared": int(variant == 4), "dispatch_cycle": dispatch,
        "first_hw": dispatch + engine["first_cycles"] - 1,
        "last_hw": dispatch + engine["cycles"] - 1,
        "read_bytes": engine["read_bytes"],
    }
    for field, value in expected.items():
        if row[field] != value:
            raise ValueError(f"Expected {field}={value}, measured {row}")
    if not 0 < row["cfg_cycle"] < start:
        raise ValueError(f"Invalid command preparation: {row}")
    for event in ("first", "last"):
        if not (row[event + "_hw"] < row[event + "_read"]
                < row[event + "_publish"] < row["done_cycle"]):
            raise ValueError(f"Invalid {event} result sequence: {row}")
    if (row["first_publish"] == row["last_publish"]) != (n == 1):
        raise ValueError(f"Inconsistent result count: {row}")


def read_runs(path: Path, plans: Plans) -> dict:
    required = set(product(range(len(CASES)), range(2), range(len(VARIANTS))))
    runs = {}
    with path.open(encoding="ascii", newline="") as source:
        for fields in csv.DictReader(source):
            row = {key: int(value) for key, value in fields.items()}
            key = row["case_id"], row["first"], row["variant"]
            if key not in required or key in runs:
                raise ValueError(f"Unexpected or duplicate run {key}")
            check_run(row, plans)
            runs[key] = row
    if runs.keys() != required:
        raise ValueError(f"Missing system runs: {required - runs.keys()}")
    for i, first in product(range(len(CASES)), range(2)):
        # Same firmware and descriptor preparation for every policy.
        setup = {(runs[i, first, v]["cfg_cycle"], runs[i, first, v]["start_cycle"])
                 for v in range(len(VARIANTS))}
        if len(setup) != 1:
            raise ValueError(f"Inconsistent CPU setup for case {i}, first={first}")
    return runs


def report(runs: dict) -> None:
    print("Mean cycles from reset release, including CPU, MMIO and data transfers")
    print("Goal   Strategy     Config   Start   Dispatch    HW first   Published     HW last   Last store      Done")
    for first, goal in enumerate(("batch", "first")):
        for variant, name in enumerate(VARIANTS):
            rows = [runs[i, first, variant] for i in range(len(CASES))]
            fields = ("cfg_cycle", "start_cycle", "dispatch_cycle", "first_hw",
                      "first_publish", "last_hw", "last_publish", "done_cycle")
            values = [mean(r[k] for r in rows) for k in fields]
            print(f"{goal:6} {name:10} {values[0]:8.1f}{values[1]:8.1f}{values[2]:11.1f}"
                  + "".join(f"{v:12.3f}" for v in values[3:]))
        for other in (2, 3):
            deltas = [sum(runs[i, first, 4][field] - runs[i, first, other][field]
                          for i in range(len(CASES))) for field in ("first_publish", "done_cycle")]
            print(f"  overlap minus {VARIANTS[other]} over {len(CASES)} batches:"
                  f" first {deltas[0]:+d}, done {deltas[1]:+d}")


if __name__ == "__main__":
    report(read_runs(Path(sys.argv[2]), fit(Path(sys.argv[1]))))
