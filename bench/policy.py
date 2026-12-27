"""Compare plan-decision forms on the holdout grid: fixed, threshold, table, rule.

At a fixed latency, the measured resident path wins on a suffix of the N
values. The boundary can vary with latency. Compare four decision forms on
the same held-out grid:

  fixed       always one path.
  threshold   one `resident if N >= T` rule for every latency.
  table       the packed PLAN_BITS used by the standalone RTL selector.
  rule        `resident if N >= (latency <= knee ? high : low)`.

Report path costs separately from the one-cycle non-overlapped ROM lookup.
The rule is a model-only comparison with no added decision cycles.

Run `make policy` or `python3 -m bench.policy build/measurements.csv`.
"""

import json
import sys
from itertools import product
from pathlib import Path

from bench.report import expected_counts, read_samples
from bench.selection import OBJECTIVES, expected_path
from model.holdout import CASES
from model.plans import LATENCIES, USES, Plans, fit

MAX_THRESHOLD = max(USES) + 1  # One past the training grid means "never resident".
# Place the knee between measured latencies so both sides see training data.
KNEE_CANDIDATES = tuple((a + b) // 2 for a, b in zip(LATENCIES, LATENCIES[1:]))


def total(grid, decide, objective: int) -> int:
    return sum(expected_counts(latency, n, int(decide(n, latency)))[OBJECTIVES[objective]]
               for n, latency in grid)


def decide_threshold(threshold: int):
    return lambda n, latency: 0 < threshold <= n


def decide_table(rules: dict, latencies):
    """Compact equivalent for known latencies, checked against PLAN_BITS in tests."""
    def decide(n: int, latency: int) -> bool:
        nearest = min(latencies, key=lambda value: abs(latency - value))
        return 0 < rules[nearest] <= min(n, 16)
    return decide


def decide_rule(knee: int, high: int, low: int):
    return lambda n, latency: 0 < (high if latency <= knee else low) <= n


def decide_best_path(objective: int):
    def decide(n: int, latency: int) -> bool:
        def score(resident):
            counts = expected_counts(latency, n, resident)
            return counts[OBJECTIVES[objective]], counts[OBJECTIVES[1 - objective]]
        return score(1) < score(0)
    return decide


def fit_threshold(objective: int, latencies=LATENCIES) -> int:
    """Use the other metric to break primary ties, as in model.plans.fit."""
    grid = tuple(product(USES, latencies))

    def score(t):
        decide = decide_threshold(t)
        return total(grid, decide, objective), total(grid, decide, 1 - objective), -t

    return min(range(1, MAX_THRESHOLD + 1), key=score)


def fit_table(objective: int) -> dict:
    return {latency: fit_threshold(objective, (latency,)) for latency in LATENCIES}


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
    """Each measured latency can have a different resident suffix."""
    for objective in range(len(OBJECTIVES)):
        decide = decide_best_path(objective)
        for latency in LATENCIES:
            signs = [decide(n, latency) for n in USES]
            if signs != sorted(signs):
                return False
    return True


def compare(plans: Plans, objective: int) -> dict:
    """Decode the actual ROM, including tie-breaks, N saturation and fallback."""
    oracle = total(CASES, decide_best_path(objective), objective)
    knee = fit_rule(objective)
    forms = {
        "fixed blocked": (0, lambda n, latency: 0),
        "fixed resident": (0, lambda n, latency: 1),
        "threshold": (8, lambda n, latency: expected_path(plans, 2, objective, n, latency)),
        "table": (2 * 3 * 16, lambda n, latency: expected_path(plans, 3, objective, n, latency)),
        "rule": (20, decide_rule(*knee)),
    }
    fits = {}
    for form, (bits, decide) in forms.items():
        first = total(CASES, decide, 1)
        batch = total(CASES, decide, 0)
        primary = (batch, first)[objective]
        lookup = sum(latency != 0 for _, latency in CASES) if form == "table" else 0
        fits[form] = {
            "storage_bits": bits, "mean_first": first / len(CASES), "mean_batch": batch / len(CASES),
            "primary": primary, "gap": primary - oracle, "lookup_cycles": lookup,
            "primary_with_lookup": primary + lookup, "gap_with_lookup": primary + lookup - oracle,
        }
    return {"oracle_primary": oracle, "fits": fits, "knee_rule": knee}


def main(argv: list[str]) -> int:
    path = Path(argv[1])
    read_samples(path)  # Check the evaluation model against all measured training rows.
    plans = fit(path)
    report = {"monotone_in_uses": monotone(), "objectives": {}}
    print("Objective     Form           Bits  Path first  Path batch  Path total  Lookup  With lookup  Gap")
    for objective, name in enumerate(OBJECTIVES):
        entry = compare(plans, objective)
        for form, row in entry["fits"].items():
            print(f"{name:13} {form:14} {row['storage_bits']:4} {row['mean_first']:11.3f}"
                  f" {row['mean_batch']:11.3f} {row['primary']:11} {row['lookup_cycles']:7}"
                  f" {row['primary_with_lookup']:12} {row['gap_with_lookup']:4}")
        report["objectives"][name] = entry
    report["note"] = ("A resident suffix at each latency allows different thresholds across "
                      "latencies. The table pays one cycle per known latency without overlap.")
    print(f"Monotone in N: {report['monotone_in_uses']}")
    print(report["note"])
    if len(argv) > 2:
        out = Path(argv[2])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="ascii")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
