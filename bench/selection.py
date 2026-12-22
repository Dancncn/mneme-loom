"""Verify M3 decisions against the frozen M2 plans and summarize timed runs."""

import csv
import sys
from itertools import product
from pathlib import Path

from bench.report import expected_counts
from model.holdout import CASES
from model.plans import LATENCIES, Plans, fit

POLICIES = ("blocked", "resident", "threshold", "template")
OBJECTIVES = ("cycles", "first_cycles")


def expected_path(plans: Plans, policy: int, first: int, n: int, latency: int) -> int:
    if policy < 2:
        return policy
    if policy == 2 or not latency:
        threshold = plans.rule_first if first else plans.rule_batch
        return int(0 < threshold <= n)
    # Nearest training latency, ties go to the lower latency.
    group = min(range(len(LATENCIES)), key=lambda i: abs(latency - LATENCIES[i]))
    index = first * 64 + group * 16 + min(n, 16) - 1
    return (plans.bits >> index) & 1


def read_runs(path: Path, plans: Plans) -> dict:
    runs = {}
    required = set(product(range(len(CASES)), range(2), range(4)))
    with path.open(encoding="ascii", newline="") as source:
        for fields in csv.DictReader(source):
            row = {name: int(value) for name, value in fields.items()}
            case, first, policy = row["case_id"], row["first"], row["policy"]
            key = case, first, policy
            if key not in required or key in runs:
                raise ValueError(f"Unexpected or duplicate run {key}")
            n, latency = CASES[case]
            resident = expected_path(plans, policy, first, n, latency)
            cost = int(policy == 3 and latency != 0)
            engine = expected_counts(latency, n, resident)
            expected = {
                "uses": n, "latency": latency, "resident": resident,
                "select_cycles": cost,
                "first_cycles": engine["first_cycles"] + cost,
                "cycles": engine["cycles"] + cost,
            }
            for name, value in expected.items():
                if row[name] != value:
                    raise ValueError(f"Expected {name}={value}, measured {row}")
            runs[key] = row
    if runs.keys() != required:
        raise ValueError(f"Missing runs: {required - runs.keys()}")
    return runs


def report(runs: dict) -> None:
    count = len(CASES)
    print("Objective     Policy       SRAM   Select   Mean first   Mean batch   Total batch   Gap")
    for first, metric in enumerate(OBJECTIVES):
        # A hindsight lower bound for the primary metric. Only used after RTL runs.
        best = sum(min(runs[i, first, p][metric] for p in (0, 1)) for i in range(count))
        for policy, name in enumerate(POLICIES):
            rows = [runs[i, first, policy] for i in range(count)]
            sram = sum(r["resident"] for r in rows)
            cost = sum(r["select_cycles"] for r in rows)
            initial = sum(r["first_cycles"] for r in rows)
            batch = sum(r["cycles"] for r in rows)
            gap = sum(r[metric] for r in rows) - best
            print(f"{metric:13} {name:10} {sram:6} {cost:8} {initial/count:12.3f}"
                  f" {batch/count:12.3f} {batch:13} {gap:5}")
    print(f"Each row: {count} cold batches. Gap = extra cycles vs. best fixed path per case.")
    for first, metric in enumerate(OBJECTIVES):
        def delta(field: str) -> int:
            return sum(runs[i, first, 3][field] - runs[i, first, 2][field] for i in range(count))

        total, lookup = delta(metric), delta("select_cycles")
        print(f"Template minus threshold ({metric}): path {total-lookup:+d}, "
              f"selection {lookup:+d}, net {total:+d}")


if __name__ == "__main__":
    report(read_runs(Path(sys.argv[2]), fit(Path(sys.argv[1]))))
