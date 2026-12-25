"""Verify causal hints and independent burst timing, then report measured cycles."""

import csv
from itertools import product
from pathlib import Path
from statistics import mean

from bench.selection import expected_path
from model.dynamic import JOBS, SCENARIOS, WINDOW, schedule, uses
from model.plans import fit

POLICIES = {0: "blocked", 1: "resident", 2: "threshold", 4: "history"}


def replay(start, n, mode, service):
    """Event-level oracle. Fetch and compute can overlap across two slots."""
    blocked = q = 0

    def burst(t):
        nonlocal blocked, q
        word = service[(t - 1) // WINDOW]
        stall = max(0, (word >> 5) - (t - 1) % WINDOW)
        blocked += stall
        sample = stall + (word & 31)
        q = 4 * sample if not q else (3 * q + 4 * sample + 2) // 4
        return t + sample + 4

    t = start + 1
    if mode:
        for _ in range(4):
            t = burst(t)
    for dot in range(n):
        free = [t, t]
        compute = t
        for tile in range(4):
            t = max(t, free[tile % 2])
            t = burst(t) if mode else burst(burst(t))
            compute = max(t, compute) + 16
            free[tile % 2] = compute
        t = compute
        if dot == 0:
            initial = t - 1
    return dict(first_hw=initial, last_hw=t - 1, estimate=(q + 2) // 4,
                blocked_cycles=blocked, read_bytes=64 * (n + 1 if mode else 2 * n))


def verify():
    plans = fit(Path("build/measurements.csv"))
    rows = {}
    with open("build/dynamic.csv", encoding="ascii", newline="") as src:
        for raw in csv.DictReader(src):
            row = {k: int(v) for k, v in raw.items()}
            key = row["case_id"], row["first"], row["variant"]
            if key in rows:
                raise ValueError(f"Duplicate {key}")
            rows[key] = row
    cases = range(len(SCENARIOS) * JOBS)
    if set(rows) != set(product(cases, range(2), POLICIES)):
        raise ValueError("Missing or unexpected runs")
    for case, first, variant in product(cases, range(2), POLICIES):
        row = rows[case, first, variant]
        scenario, job = divmod(case, JOBS)
        n = uses(job)
        hint = rows[case - 1, first, variant]["estimate"] if job and variant == 4 else 0
        mode = expected_path(plans, min(variant, 3), first, n, hint)
        expected = replay(row["start_cycle"], n, mode, schedule(scenario + 1, job))
        expected.update(scenario=scenario + 1, uses=n, latency=hint, resident=mode,
                        prepared=int(hint != 0), dispatch_cycle=row["start_cycle"])
        # The chosen fixed path must have exactly the same CPU-visible timing.
        baseline = rows[case, first, mode]
        for field in ("cfg_cycle", "start_cycle", "first_read", "last_read",
                      "first_publish", "last_publish", "done_cycle"):
            expected[field] = baseline[field]
        for field, value in expected.items():
            if row[field] != value:
                raise ValueError(f"Expected {field}={value}, got {row}")
    return rows


def report(rows):
    print("Environment  Goal   Policy      Mean first   Mean done   External bytes")
    for scenario, name in enumerate((*SCENARIOS, "all")):
        for first, goal in enumerate(("batch", "first")):
            for v, label in POLICIES.items():
                group = [r for (case, f, p), r in rows.items()
                         if f == first and p == v and (name == "all" or case // JOBS == scenario)]
                initial = mean(r["first_publish"] for r in group)
                total = mean(r["done_cycle"] for r in group)
                traffic = sum(r["read_bytes"] for r in group)
                print(f"{name:12} {goal:6} {label:10} {initial:11.3f} {total:11.3f} {traffic:16}")


def check_trace(job):
    """Check the teaching trace against the actual accepted pairs and CPU events."""
    with open("build/trace.csv", encoding="ascii", newline="") as src:
        trace = [{k: int(v) for k, v in r.items()} for r in csv.DictReader(src)]
    if len(trace) != job["done_cycle"]:
        raise ValueError("Incomplete trace")
    total = pairs = 0
    for cycle, row in enumerate(trace, 1):
        if row["mac_fire"]:
            total += row["a"] * row["b"]
            pairs += 1
        if row["cycle"] != cycle or row["acc"] != (total if pairs < 64 else 0):
            raise ValueError(f"Accumulator mismatch at cycle {cycle}")
        if row["out_sum"] != (total if pairs == 64 else 0):
            raise ValueError(f"Output mismatch at cycle {cycle}")
    if pairs != 64:
        raise ValueError(f"Expected 64 transfers, got {pairs}")
    for event, timestamp in (("cfg", "cfg_cycle"), ("start", "start_cycle"),
                             ("dispatch", "dispatch_cycle"), ("out_valid", "first_hw"),
                             ("result_read", "first_read"), ("publish", "first_publish"),
                             ("done", "done_cycle")):
        if [r["cycle"] for r in trace if r[event]] != [job[timestamp]]:
            raise ValueError(f"Invalid trace event {event}")
    print(f"PASS: {len(trace)} cycles, {pairs} MACs, sum={total}")


if __name__ == "__main__":
    results = verify()
    check_trace(results[0, 0, 2])
    report(results)
