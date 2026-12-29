"""Fit the global rules and packed lookup table from M2 cold-batch timings.

Deprecated: the plan table is a measured negative result (net -0.056% with a
full table, +0.190% with non-default rows only, no p99 change). It is no longer
part of the main flow and is kept as evidence for docs/channels-v2.md.
"""

import argparse
import csv
from itertools import product
from pathlib import Path
from typing import NamedTuple

LATENCIES = (4, 8, 12)
USES = (*range(1, 17), 32, 64)
Costs = dict[tuple[int, int, int], tuple[int, int]]


class Plans(NamedTuple):
    rule_batch: int
    rule_first: int
    bits: int

    def as_svh(self) -> str:
        return (
            f"localparam logic [7:0] RULE_BATCH = 8'd{self.rule_batch};\n"
            f"localparam logic [7:0] RULE_FIRST = 8'd{self.rule_first};\n"
            f"localparam logic [127:0] PLAN_BITS = 128'h{self.bits:032x};\n"
        )


def _read_costs(path: Path) -> Costs:
    costs = {}
    fields = ("latency", "uses", "resident", "cycles", "first_cycles")
    with path.open(encoding="ascii", newline="") as source:
        rows = csv.DictReader(source)
        if not set(fields).issubset(rows.fieldnames or ()):
            raise ValueError("Missing M2 timing columns")
        for row in rows:
            latency, uses, mode, cycles, first = (int(row[k] or "") for k in fields)
            key = latency, uses, mode
            if key in costs:
                raise ValueError(f"Duplicate measurement {key}")
            if not 0 < first <= cycles:
                raise ValueError(f"Invalid timing for {key}")
            costs[key] = cycles, first

    required = set(product(LATENCIES, USES, (0, 1)))
    if costs.keys() != required:
        raise ValueError(f"Unexpected or missing cases: {costs.keys() ^ required}")
    return costs


def _threshold(costs: Costs) -> int:
    def score(threshold: int) -> tuple[int, int, int]:
        primary = secondary = 0
        for latency, uses in product(LATENCIES, USES):
            p, s = costs[latency, uses, int(uses >= threshold)]
            primary += p
            secondary += s
        return primary, secondary, -threshold

    # One past the largest training batch denotes "never resident".
    never = max(USES) + 1
    best = min(range(1, never + 1), key=score)
    return 0 if best == never else best


def fit(path: Path) -> Plans:
    batch = _read_costs(path)
    first = {key: (initial, total) for key, (total, initial) in batch.items()}
    bits = 0
    for objective, costs in enumerate((batch, first)):
        for group, latency in enumerate(LATENCIES):
            for slot in range(16):
                # Strict comparison leaves exact ties on the blocked path.
                if costs[latency, slot + 1, 1] < costs[latency, slot + 1, 0]:
                    bits |= 1 << ((objective << 6) | (group << 4) | slot)
    return Plans(_threshold(batch), _threshold(first), bits)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurements", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    text = fit(args.measurements).as_svh()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(text.encode("ascii"))
