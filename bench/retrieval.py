"""End-to-end retrieval experiment. Run with `make retrieval`.

Plans, templates and thresholds come from training sessions only. All reported
cycles come from RTL simulation, where every query is also compared with the
Python reference and every timestamp with the cycle model.
"""

import copy
import csv
import json
import os
import argparse
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bench import certify
from bench.ablation import page_setups
from bench.baseline import software_cycles, vector_bound
from bench.simulate import (FIXED, ROOT, TABLE, THRESHOLD, Setup, check, memory_image, predict,
                            simulate, write_inputs)
from model import scheduler as S
from model import scan_bounds as B
from model import verifier as V
from model.encoding import GUARD, Session, bucket_of, plan_word
from model.engine import Plan, run_query
from model.retrieval import corpus, exhaustive

BASELINE_STRIDE = 5            # Software runs every fifth holdout query.


def percentile(values, q: float):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def saving(workload):
    """The host asks for a template update after sessions of at least SAVE_USES."""
    workload = copy.deepcopy(workload)
    for s in workload:
        s.save = len(s.queries) >= S.SAVE_USES
    return workload


def collect(name, collections, workload, setup, memory):
    directory = ROOT / name
    write_inputs(directory, collections, workload, setup, memory)
    events, results = simulate(directory)
    rows, device = predict(collections, workload, setup, 2, events[0])
    check(collections, workload, events, results, rows)
    queries = [q for s in workload for q in s.queries]
    records, modelled, opened, previous_beats = [], [], None, 0
    for row, event in zip(rows, events):
        if event["kind"] == "s":
            opened = event["bell"]
            continue
        q = queries[len(records)]
        # The first query of a session pays for choosing the plan and loading pages.
        bell = event["bell"] if opened is None else opened
        opened = None
        cost = row["cost"]
        records.append({
            "query": len(records), "dim": collections[q.task].shape.dim, "latency": q.latency,
            "interval": q.interval, "cycles": event["last"] - bell,
            "engine_cycles": event["last"] - event["fire"],
            "beats": event["total_beats"] - previous_beats,
            "level": event["level"], "bound": event["bound"],
            "bursts": event["bursts"], "scanned": cost.scanned if cost else 0,
            "rejected": event["status"] >> 31})
        previous_beats = event["total_beats"]
        modelled.append(row["last"] - row["fire"])
    return {"records": records, "modelled": modelled, "fills": device.fills,
            "boot": events[0]["bell"] - workload[0].idle, "span": events[-1]["done"]}


def summary(name, run, reference=None) -> dict:
    cycles = [r["cycles"] for r in run["records"]]
    total = sum(cycles)
    row = {"run": name, "queries": len(cycles), "total": total, "boot": run["boot"],
           "with_boot": total + run["boot"], "elapsed": run["span"],
           "mean": round(total / len(cycles), 1), "p50": percentile(cycles, 0.5),
           "p95": percentile(cycles, 0.95), "p99": percentile(cycles, 0.99),
           "max": max(cycles), "beats": sum(r["beats"] for r in run["records"]),
           "learned_pages": run["fills"],
           "change_percent": "" if reference is None else round(100 * (total / reference - 1), 2)}
    print(f"{name:26} total {total:9}  mean {row['mean']:7}  p50 {row['p50']:5}  "
          f"p95 {row['p95']:5}  p99 {row['p99']:5}  beats {row['beats']:8}  "
          f"{row['change_percent'] or '':>7}{'%' if row['change_percent'] != '' else ''}", flush=True)
    return row


def deadlines(collections, workload, certificates, table, seed_factor=(0.6, 0.8, 1.0, 1.25, 1.6)):
    """Give each query a deadline relative to the bound of its real service class."""
    workload = copy.deepcopy(workload)
    i = 0
    for s in workload:
        for q in s.queries:
            level = {1: 0, 2: 1, 4: 2}[q.interval]
            plan = table[s.sig, level, bucket_of(len(s.queries))][1]
            bound = certificates[q.task, level, plan]["bounds"]["ub_cycles"]
            q.deadline = min(65535, int(bound * seed_factor[i % len(seed_factor)]))
            i += 1
    return workload


def judge_deadlines(name, workload, run, guards=GUARD):
    """Use the actual row latched by RTL at session open, even after refused queries."""
    queries = [q for s in workload for q in s.queries]
    out = {"run": name, "queries": len(queries), "admitted": 0, "met": 0, "missed": 0,
           "outside_guard": 0, "bound_exceeded": 0, "missed_with_guard_true": 0,
           "bound_exceeded_with_guard_true": 0}
    for q, r in zip(queries, run["records"]):
        latency, interval = guards[r["level"]]
        held = 1 <= q.latency <= latency and 1 <= q.interval <= interval
        if not r["rejected"]:
            if not 0 < r["bound"] <= q.deadline:
                raise ValueError(f"RTL admitted a row with invalid UB: {r}")
            missed = r["engine_cycles"] > q.deadline
            exceeded = r["engine_cycles"] > r["bound"]
            out["admitted"] += 1
            out["missed"] += missed
            out["met"] += not missed
            out["missed_with_guard_true"] += missed and held
            out["outside_guard"] += not held
            out["bound_exceeded"] += exceeded
            out["bound_exceeded_with_guard_true"] += held and exceeded
    if name in ("deadline/certified", "deadline/worst_case") and out["bound_exceeded_with_guard_true"]:
        raise V.Reject("E200", f"revoke all scan bounds: {out}")
    if name == "deadline/worst_case" and (out["missed"] or not out["admitted"]):
        raise V.Reject("E200", f"invalid conservative admission: {out}")
    print(out, flush=True)
    return out


def replay_plans(collections, train):
    """Replay every candidate on every layout at each guard corner before search."""
    workload, keys = [], []
    for task in range(len(collections)):
        source = [q for s in train for q in s.queries if q.task == task][:16]
        for level, (latency, interval) in enumerate(GUARD[:3]):
            queries = [copy.copy(q) for q in source]
            for q in queries:
                q.latency, q.interval = latency, interval
            workload.append(Session(S.signature(task, 0), queries))
            keys.append((task, level))
    hardware = V.hardware_hash(scan=True)
    evidence = {}
    for i, plan in enumerate(S.SHAPES):
        run = collect(f"replay/plan{i}", collections, workload, Setup(FIXED, plan), None)
        start = 0
        for k, session in zip(keys, workload):
            end = start + len(session.queries)
            evidence[k[0], k[1], plan] = V.replay_evidence(
                run["modelled"][start:end],
                [r["engine_cycles"] for r in run["records"][start:end]], hardware)
            start = end
    return evidence


def main(directory: Path, channels: int = 1, width: int = 64) -> None:
    started = time.time()
    collections, base = corpus()
    train, base = S.sessions(collections, 300, 1, base)
    holdout, base = S.sessions(collections, 200, 2, base)
    drift, base = S.sessions(collections, 200, 3, base, shift=1)
    held = [q for s in holdout for q in s.queries]
    recall = sum(len({i for i, _ in q.result} & {i for i, _ in exhaustive(collections[q.task], q.raw)})
                 / collections[q.task].shape.k for q in held[::10]) / len(held[::10])
    print(f"Corpus {sum(c.shape.vectors for c in collections)} vectors, "
          f"train {sum(len(s.queries) for s in train)}, holdout {len(held)}, "
          f"drift {sum(len(s.queries) for s in drift)} queries, recall@10 {recall:.3f}")

    counts = S.visit_counts(collections, train)
    pages = S.templates(counts)
    averages = S.average_cycles(collections, train, pages)
    threshold = S.fit_threshold(averages, train)

    replays = replay_plans(collections, train)
    clock = time.time()
    certificates = certify.certify_all(collections, replays)
    image = directory / "certificates.json"
    certify.write(certificates, image)
    verdicts = {}
    for c in certificates.values():
        verdicts[c["verdict"]] = verdicts.get(c["verdict"], 0) + 1
    print(f"Experimental scan bounds {verdicts}, {certify.SAMPLES} counterexample samples each, "
          f"{time.time() - clock:.0f} s")
    admitted = {}
    certificates = certify.load(image, collections, certificates, V.hardware_hash(scan=True))
    for task, level, plan in certificates:
        admitted.setdefault((task, level), []).append(plan)
    table = S.fit_table(averages, admitted)
    bounds = {(sig, level, b): certificates[sig // S.PROFILES, level, plan]["bounds"]["ub_cycles"]
              for (sig, level, b), (_, plan) in table.items()}
    words = S.encode_table(table, bounds)
    print(f"Threshold N >= {threshold}. Table uses "
          f"{len(set(table.values()))} different plans in {len(table)} rows")

    everywhere = {sig: S.global_template(counts) for sig in range(16)}
    hindsight = S.templates(S.visit_counts(collections, drift))
    tabled = Setup(TABLE, table=words, templates=pages)
    compact = {i: w for i, w in words.items() if w != plan_word(S.DEFAULT)}
    learned = Setup(TABLE, table=words, templates=pages, learn=True)
    ruled = Setup(THRESHOLD, S.DEFAULT, 28, threshold, templates=pages)
    timed = deadlines(collections, holdout, certificates, table)
    # Negative controls for the benchmark only. A one-cycle check accepts any
    # positive deadline. No fabricated bounds enter the validated image above.
    open_words = {i: w & 0xffff | 1 << 16 for i, w in words.items()}
    # Use the slowest envelope even if the last query observed a faster service.
    # Unknown latency still selects an uncertified row.
    worst_words = {i: words[(i & ~24) | 16] if (i & 24) != 24 else w for i, w in words.items()}
    conservative = Setup(TABLE, table=worst_words, templates=pages, guard=(GUARD[2],) * 3 + GUARD[3:])
    average_words = dict(words)
    for (sig, level, b), (n, plan) in table.items():
        index = sig << 5 | level << 3 | b
        average_words[index] = words[index] & 0xffff | int(averages[sig, level, n, plan]) << 16
    runs = {
        "holdout/double_buffer": (holdout, Setup(FIXED, Plan(2, 4))),
        "holdout/deep_prefetch": (holdout, Setup(FIXED, S.DEFAULT)),
        "holdout/lanes_32": (holdout, Setup(FIXED, Plan(4, 16, 32))),
        "holdout/lanes_16": (holdout, Setup(FIXED, Plan(4, 16, 16))),
        "holdout/static_pages": (holdout, Setup(FIXED, S.DEFAULT, 28, templates=everywhere)),
        "holdout/always_load": (holdout, Setup(FIXED, S.DEFAULT, 28, templates=pages)),
        "holdout/threshold": (holdout, ruled),
        "holdout/table": (holdout, tabled),
        "holdout/compact_table": (holdout, Setup(TABLE, table=compact, templates=pages)),
        "holdout/table_learning": (saving(holdout), learned),
        "drift/deep_prefetch": (drift, Setup(FIXED, S.DEFAULT)),
        "drift/threshold": (drift, ruled),
        "drift/table": (drift, tabled),
        "drift/table_learning": (saving(drift), learned),
        "drift/hindsight": (drift, Setup(TABLE, table=words, templates=hindsight)),
        "deadline/guard_only": (timed, Setup(TABLE, table=open_words, templates=pages)),
        "deadline/training_mean": (timed, Setup(TABLE, table=average_words, templates=pages)),
        "deadline/certified": (timed, tabled),
        "deadline/worst_case": (timed, conservative),
    }
    runs.update({f"holdout/{name}": (holdout, setup)
                 for name, setup in page_setups(averages, train, pages).items()})
    images = {"holdout": memory_image(collections, held),
              "drift": memory_image(collections, [q for s in drift for q in s.queries])}
    images["deadline"] = images["holdout"]
    with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        futures = {name: pool.submit(collect, name, collections, workload, setup,
                                     images[name.split("/")[0]])
                   for name, (workload, setup) in runs.items()}
        done = {name: f.result() for name, f in futures.items()}
    if done["holdout/compact_table"]["records"] != done["holdout/table"]["records"]:
        raise ValueError("Skipping reset-value plan writes changed query behaviour")
    print("Every query matched the reference and every timestamp matched the model")

    rows = []
    for name in runs:
        group = name.split("/")[0]
        if group == "deadline":
            continue
        reference = sum(r["cycles"] for r in done[f"{group}/deep_prefetch"]["records"])
        rows.append(summary(name, done[name], reference))
    # What limits a scan: share of cycles saved by the last doubling of the array.
    for interval in (1, 2, 4):
        total = {lanes: sum(r["cycles"] for r in done[f"holdout/{name}"]["records"]
                            if r["interval"] == interval)
                 for lanes, name in ((16, "lanes_16"), (32, "lanes_32"), (64, "deep_prefetch"))}
        print(f"Beat every {interval} cycles: 16/32/64 lanes need "
              f"{total[16] / total[64]:.3f}/{total[32] / total[64]:.3f}/1 of the time")
    gain = sum(r["cycles"] for r in done["holdout/threshold"]["records"]) \
        - sum(r["cycles"] for r in done["holdout/table"]["records"])
    boot_delta = done["holdout/table"]["boot"] - done["holdout/threshold"]["boot"]
    compact_delta = done["holdout/compact_table"]["boot"] - done["holdout/threshold"]["boot"]
    print(f"Plan table vs threshold: {gain} cycles saved across {len(holdout)} lookups, "
          f"{gain - boot_delta} saved with full boot, {gain - compact_delta} saved "
          f"writing only {len(compact)} non-default rows")
    judged = [judge_deadlines(name, timed, done[name], setup.guard)
              for name, (_, setup) in runs.items() if name.startswith("deadline")]

    sample = held[::BASELINE_STRIDE]
    software = software_cycles(collections, sample, directory / "software",
                               Path("build/scan/baseline.hex"))
    vector = [vector_bound(collections, q) for q in sample]
    ours = [r["cycles"] for r in done["holdout/table"]["records"][::BASELINE_STRIDE]]
    compare = {"queries": len(sample)}
    for name, values in (("software", software), ("vector_model", vector), ("engine", ours)):
        compare[name] = {"mean": round(sum(values) / len(values), 1),
                         **{f"p{int(100 * p)}": percentile(values, p) for p in (0.5, 0.95, 0.99)}}
    compare["p99_speedup"] = {name: round(compare[name]["p99"] / compare["engine"]["p99"], 2)
                              for name in ("software", "vector_model")}
    print(json.dumps(compare))

    # C4: the same corpus beats spread across channels. scan_bound is the closed
    # form the RTL in rtl/scan_channels.sv matches exactly, so this is a
    # projection of measured traffic, not a second performance model.
    if channels > 1:
        beats = [r["scanned"] for r in done["holdout/table"]["records"] if r["scanned"]]
        projected = [V.scan_bound(b * 64, 1, channels, width) for b in beats]
        engine_p99 = percentile(ours, 0.99)
        print(f"C4 projection, {channels} channels x {width} B over the same "
              f"{sum(beats)} corpus beats: mean {sum(projected) / len(projected):.1f} cycles, "
              f"p99 {percentile(projected, 0.99)} cycles, "
              f"{engine_p99 / percentile(projected, 0.99):.2f}x shorter than engine p99")

    # Dual bound: how far a trained template can be from the best page placement.
    placement, clock = [], []
    for sig in sorted(pages):
        queries = [q for s in train if s.sig == sig for q in s.queries][:60]
        for level, (latency, interval) in enumerate(((28, 1), (52, 2), (100, 4))):
            moved = [copy.copy(q) for q in queries]
            for q in moved:
                q.latency, q.interval = latency, interval
            tick = time.perf_counter()
            low = B.placement_bound(collections[sig // S.PROFILES], moved, latency, interval)
            clock.append(time.perf_counter() - tick)
            cost = sum(run_query(collections, q, S.DEFAULT, set(pages[sig])).cycles
                       for q in moved) / len(moved)
            if low > cost:
                raise ValueError(f"Dual bound {low} exceeds a feasible cost {cost}")
            placement.append((cost - low) / cost)
    print(f"Placement gap against the dual bound: median {percentile(placement, 0.5):.3f}, "
          f"largest {max(placement):.3f}, slowest bound {max(clock):.2f} s")

    with (directory / "summary.csv").open("w", newline="", encoding="ascii") as output:
        writer = csv.DictWriter(output, rows[0])
        writer.writeheader()
        writer.writerows(rows)
    for name in ("holdout/deep_prefetch", "holdout/table", "deadline/certified", "deadline/worst_case"):
        with (directory / (name.replace("/", "_") + ".csv")).open("w", newline="") as output:
            writer = csv.DictWriter(output, done[name]["records"][0])
            writer.writeheader()
            writer.writerows(done[name]["records"])
    report = {"recall": recall, "recall_queries": len(held[::10]),
              "table_gain_after_lookup": gain, "extra_boot": boot_delta, "net_gain": gain - boot_delta,
              "compact_rows": len(compact), "compact_net_gain": gain - compact_delta,
              "threshold": threshold, "verdicts": verdicts, "schema": certify.SCHEMA,
              "comparison": compare, "deadlines": judged,
              "placement_gap": {"median": percentile(placement, 0.5), "max": max(placement),
                                "p99_seconds": percentile(clock, 0.99), "slowest_seconds": max(clock)}}
    (directory / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    print(f"Finished in {time.time() - started:.0f} s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=ROOT)
    parser.add_argument("--channels", type=int, default=1,
                        help="C4 channel count; 1 keeps the v1 output unchanged")
    parser.add_argument("--width", type=int, default=64,
                        help="bytes per cycle per channel for the C4 projection")
    arguments = parser.parse_args()
    main(arguments.directory, arguments.channels, arguments.width)
