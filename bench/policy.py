"""Compare plan-decision forms on the holdout grid: fixed, threshold, table, rule.

The selector currently stores a 96-bit lookup table keyed by objective, latency
class and N. This script asks a narrower question than bench/selection.py: for
the same two memory paths, what is the best decision each *form* can express,
and how much of the remaining gap is reachable at all?

Four forms are fitted on the training grid only and then evaluated on the
holdout grid:

  fixed       always one path.
  threshold   one `resident if N >= T` rule for every latency.
  table       one threshold per training latency, looked up by nearest training
              latency, which is what PLAN_BITS encodes.
  rule        `resident if N >= (latency <= knee ? high : low)`.

The last form matters because the cost difference between the two paths is
monotone in N at every latency: whichever path is cheaper for N is cheaper for
every larger N as well. Any decision set is therefore a suffix threshold, a
table is that threshold disaggregated per latency, and the table cannot contain
information a threshold lacks. What differs between forms is how well the
threshold is fitted and how cheaply it is stored.

Costs for evaluation come from the timing model in bench/report.py, which the
training grid is checked against row by row.

Run `make policy` or `python3 -m bench.policy build/measurements.csv`.
"""

import csv
import json
import sys
from itertools import product
from pathlib import Path

from bench.report import expected_counts
from model.holdout import CASES
from model.plans import LATENCIES, USES

OBJECTIVES = ("cycles", "first_cycles")  # 0 batch-priority, 1 first-result-priority
MAX_THRESHOLD = max(USES) + 1  # One past the training grid means "never resident".
# The knee may only sit between two training latencies, so the split is
# supported by data instead of being chosen next to an unmeasured region.
KNEE_CANDIDATES = tuple([(a + b + 1) // 2 for a, b in zip(LATENCIES, LATENCIES[1:])]
                        + [LATENCIES[-1]])


def load_costs(path: Path) -> None:
    """Validate the training grid against the timing model used for evaluation."""
    seen = set()
    with path.open(encoding="ascii", newline="") as source:
        for row in csv.DictReader(source):
            key = int(row["latency"]), int(row["uses"]), int(row["resident"])
            counts = expected_counts(*key)
            if (counts["cycles"], counts["first_cycles"]) != (
                    int(row["cycles"]), int(row["first_cycles"])):
                raise ValueError(f"Timing model disagrees with measured {key}")
            if key in seen:
                raise ValueError(f"Duplicate measurement {key}")
            seen.add(key)
    required = set(product(LATENCIES, USES, (0, 1)))
    if seen != required:
        raise ValueError(f"Unexpected or missing cases: {seen ^ required}")


def total(grid, decide, objective: int) -> int:
    return sum(expected_counts(latency, n, int(decide(n, latency)))[OBJECTIVES[objective]]
               for n, latency in grid)


def decide_threshold(threshold: int):
    return lambda n, latency: 0 < threshold <= n


def decide_table(rules: dict, latencies):
    """The shipped table: nearest training latency and an N=16 slot for N>16.

    The RTL sets a bit only when residency is strictly cheaper, so exact ties go
    to the blocked path; every fit below breaks ties the same way.
    """
    def decide(n: int, latency: int) -> bool:
        nearest = min(latencies, key=lambda value: abs(latency - value))
        return 0 < rules[nearest] <= min(n, 16)
    return decide


def decide_rule(knee: int, high: int, low: int):
    return lambda n, latency: 0 < (high if latency <= knee else low) <= n


def decide_best_path(objective: int):
    def decide(n: int, latency: int) -> bool:
        mode = OBJECTIVES[objective]
        return expected_counts(latency, n, 1)[mode] < expected_counts(latency, n, 0)[mode]
    return decide


def fit_threshold(objective: int) -> int:
    grid = tuple(product(USES, LATENCIES))
    return min(range(1, MAX_THRESHOLD + 1),
               key=lambda t: (total(grid, decide_threshold(t), objective), -t))


def fit_table(objective: int) -> dict:
    return {latency: min(range(1, MAX_THRESHOLD + 1),
                         key=lambda t: (total(((n, latency) for n in USES),
                                              decide_threshold(t), objective), -t))
            for latency in LATENCIES}


def fit_rule(objective: int) -> tuple[int, int, int]:
    grid = tuple(product(USES, LATENCIES))
    best = None
    for knee in KNEE_CANDIDATES:
        for high in range(1, MAX_THRESHOLD + 1):
            for low in range(1, MAX_THRESHOLD + 1):
                score = total(grid, decide_rule(knee, high, low), objective)
                # Prefer the smallest knee, then the earliest thresholds, so a
                # tie does not move the split into an unmeasured region.
                key = (score, knee, high, low)
                if best is None or key < best:
                    best = key
    assert best is not None
    return best[1], best[2], best[3]


def monotone() -> bool:
    """True when one path stays cheaper over a suffix of N at every latency."""
    for objective in OBJECTIVES:
        for latency in LATENCIES:
            signs = [expected_counts(latency, n, 1)[objective]
                     < expected_counts(latency, n, 0)[objective] for n in USES]
            if signs != sorted(signs):
                return False
    return True


def main(argv: list[str]) -> int:
    load_costs(Path(argv[1]))
    grid = tuple(CASES)
    report = {"monotone_in_uses": monotone(), "objectives": {}}
    print("Objective   Form       Bits   Mean first   Mean batch   Primary total   Gap")
    for objective, name in enumerate(OBJECTIVES):
        oracle = total(grid, decide_best_path(objective), objective)
        forms = {
            "fixed blocked": (0, lambda n, latency: 0),
            "fixed resident": (0, lambda n, latency: 1),
            "threshold": (8, decide_threshold(fit_threshold(objective))),
            "table": (2 * 3 * 16, decide_table(fit_table(objective), LATENCIES)),
            "rule": (20, decide_rule(*fit_rule(objective))),
        }
        entry = {"oracle_primary": oracle, "fits": {}}
        for form, (bits, decide) in forms.items():
            first = total(grid, decide, 1)
            batch = total(grid, decide, 0)
            primary = (batch, first)[objective]
            entry["fits"][form] = {"storage_bits": bits, "mean_first": first / len(grid),
                                   "mean_batch": batch / len(grid), "primary": primary,
                                   "gap": primary - oracle}
            print(f"{name:11} {form:14} {bits:4} {first/len(grid):12.3f}"
                  f" {batch/len(grid):12.3f} {primary:13} {primary - oracle:5}")
        report["objectives"][name] = entry
    report["note"] = ("with two monotone paths every decision set is a suffix "
                      "threshold in N, so a table cannot beat a threshold and pays storage")
    print(f"Monotone in N: {report['monotone_in_uses']}")
    print(report["note"])
    if len(argv) > 2:
        out = Path(argv[2])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="ascii")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))