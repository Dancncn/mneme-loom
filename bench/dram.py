"""Execution plans on an LPDDR5-6400 channel. Run with `make dram`.

    python3 -m bench.dram test 40               # Random cases, results only.
    python3 -m bench.dram synthetic
    python3 -m bench.dram real WORKLOAD_DIR     # Output of data/longmemeval.py.
    python3 -m bench.dram lead WORKLOAD_DIR     # Opening sessions before the query.
    python3 -m bench.dram contract              # Deadlines under a service contract.
    python3 -m bench.dram bounds                # Fixed-latency bounds against LPDDR5.

Ramulator supplies the timing, so the cycle model in model/engine.py no longer
applies. Results are still compared with the reference, query by query. Tables and
thresholds are fitted to training sessions simulated on the same DRAM. A second
table fitted to the fixed-latency model shows what that simplification costs.
"""

import copy
import csv
import json
import os
import pickle
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bench.retrieval import percentile, saving
from bench.simulate import FIXED, TABLE, THRESHOLD, Setup, check, memory_image, simulate, write_inputs
from model import scan_bounds as B
from model import scheduler as S
from model.encoding import GUARD, plan_word, service_class, table_index
from model.engine import LATE_LIMIT, Plan, probe_range
from model.retrieval import corpus

ROOT = Path("build/dram")
CONFIG = Path("build/scan/lpddr5.yaml")
RATIOS = {"100MHz": 8, "400MHz": 2}    # DRAM clocks per engine clock.
SEEDS = (1, 2, 3)                      # Holdout runs repeat with different traffic.
LOAD = {1: 0, 2: 30, 4: 60}            # Synthetic congestion phases become traffic.
WORKERS = min(20, os.cpu_count() or 1)


def loaded(workload):
    workload = copy.deepcopy(workload)
    for s in workload:
        for q in s.queries:
            q.latency, q.interval = LOAD[q.interval], 1
    return workload


def image_file(path: Path, collections, workload) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    path.write_text("\n".join(memory_image(
        collections, [q for s in workload for q in s.queries])) + "\n")
    return path


def execute(name, collections, workload, setup, image, ratio, seed=1) -> list:
    """One record per query. The first query of a session pays for opening it."""
    directory = ROOT / name
    # memory.hex links to one shared image, so drop an old link before writing.
    (directory / "memory.hex").unlink(missing_ok=True)
    write_inputs(directory, collections, workload, setup, ["@0"])
    (directory / "memory.hex").unlink()
    os.link(image, directory / "memory.hex")
    events, results = simulate(directory, f"+dram={CONFIG}", f"+ratio={ratio}",
                               f"+seed={seed}")
    check(collections, workload, events, results)
    text = (directory / "dram.yaml").read_text()
    counter = {k: int(re.search(rf"^{k}: (\d+)", text, re.M).group(1))
               for k in ("engine_bytes", "other_bytes")}
    # A background load may have two pages in flight when the run ends.
    flying = counter["engine_bytes"] - 64 * events[-1]["total_beats"]
    # A refused last query may leave a two-beat probe.
    limit = 2 * 16 * 64 * setup.background + 2 * 64 * (events[-1]["status"] >> 31)
    if not 0 <= flying <= limit:
        raise ValueError(f"{name}: DRAM served {counter['engine_bytes']} bytes, "
                         f"engine received {events[-1]['total_beats']} beats")
    records, opened, before, seen, chosen = [], None, 0, None, 3
    stream = iter(events)
    for number, s in enumerate(workload):
        event = next(stream)
        opened, chosen = event["bell"], service_class(seen)
        for i, q in enumerate(s.queries):
            event = next(stream)
            # The first query arrives `idle` cycles after its session was opened.
            bell = opened + q.idle if i == 0 else event["bell"]
            seen = event["status"] >> 12 & 255 or None
            records.append({"session": number, "sig": s.sig, "uses": len(s.queries),
                            "load": q.latency, "class": chosen, "first_beat": seen or 0,
                            "cycles": event["last"] - bell,
                            "engine_cycles": event["last"] - event["fire"],
                            "wait": event["fire"] - bell if i == 0 else 0,
                            "beats": event["total_beats"] - before, "status": event["status"],
                            "bound": event["bound"], "level": event["level"],
                            "late": event["late"]})
            before = event["total_beats"]
    return records


def measure(tag, collections, train, pages, image, ratio, pool) -> dict:
    """Simulate training sessions for every page count and plan."""
    jobs = {(n, plan): pool.submit(execute, f"{tag}/train/{n}_{i}", collections, train,
                                   Setup(FIXED, plan, n, templates=pages), image, ratio)
            for n in S.PAGES for i, plan in enumerate(S.SHAPES)}
    return {key: job.result() for key, job in jobs.items()}


class Costs:
    """Mean load and query cycles. Sparse cells fall back to coarser groups."""

    def __init__(self, runs):
        self.query, self.load = {}, {}
        for key, records in runs.items():
            query, load = defaultdict(list), defaultdict(list)
            for r in records:
                for group in ((r["sig"], r["class"]), (r["sig"], None), (None, None)):
                    query[group].append(r["engine_cycles"])
                if r["wait"]:
                    load[r["class"]].append(r["wait"])
                    load[None].append(r["wait"])
            self.query[key], self.load[key] = query, load

    def of(self, key, sig, level):
        query, load = self.query[key], self.load[key]
        cell = next(query[g] for g in ((sig, level), (sig, None), (None, None))
                    if len(query.get(g, ())) >= (20 if g[1] is not None else 1))
        wait = load[level] if len(load.get(level, ())) >= 5 else load[None]
        return sum(wait) / len(wait), sum(cell) / len(cell)

    def total(self, key, sig, level, uses):
        load, query = self.of(key, sig, level)
        return load + uses * query


def fit(costs, signatures, train):
    table = {(sig, level, b): min(((n, p) for n in S.PAGES for p in S.SHAPES),
                                  key=lambda c: costs.total(c, sig, level, uses))
             for sig in signatures for level in range(4) for b, uses in enumerate(S.BUCKET_USES)}

    def expected(threshold):
        return sum(costs.total((S.CAPACITY if len(s.queries) >= threshold else 0, S.DEFAULT),
                               s.sig, None, len(s.queries)) for s in train)

    return table, min(range(1, 130), key=expected)


def summarise(records) -> dict:
    cycles = [r["cycles"] for r in records]
    return {"queries": len(cycles), "total": sum(cycles), "mean": round(sum(cycles) / len(cycles), 1),
            "p50": percentile(cycles, 0.5), "p95": percentile(cycles, 0.95),
            "p99": percentile(cycles, 0.99), "max": max(cycles),
            "beats": sum(r["beats"] for r in records)}


def compare(tag, collections, train, tests, pool, ratio, fixed_words=None) -> tuple:
    """Fit on `train`, then run every strategy on each workload in `tests`."""
    image = image_file(ROOT / tag / "train.hex", collections, train)
    counts = S.visit_counts(collections, train)
    pages = S.templates(counts)
    costs = Costs(measure(tag, collections, train, pages, image, ratio, pool))
    table, threshold = fit(costs, sorted(pages), train)
    # Class 3 means a first beat slower than 112 cycles, or no measurement yet. The
    # original table leaves it empty, which selects a plan without resident pages.
    words = S.encode_table({k: v for k, v in table.items() if k[1] < 3})
    setups = {
        "double_buffer": Setup(FIXED, Plan(2, 4)),
        "deep_prefetch": Setup(FIXED, S.DEFAULT),
        "lanes_32": Setup(FIXED, Plan(4, 16, 32)),
        "always_load": Setup(FIXED, S.DEFAULT, 28, templates=pages),
        "threshold": Setup(THRESHOLD, S.DEFAULT, 28, threshold, templates=pages),
        "table": Setup(TABLE, table=words, templates=pages),
        "table_four_classes": Setup(TABLE, table=S.encode_table(table), templates=pages),
        "table_learning": Setup(TABLE, table=words, templates=pages, learn=True),
    }
    if fixed_words:
        setups["table_from_fixed_model"] = Setup(TABLE, table=fixed_words, templates=pages)
    jobs = {}
    for test, workload in tests.items():
        image = image_file(ROOT / tag / f"{test}.hex", collections, workload)
        for name, setup in setups.items():
            for seed in SEEDS:
                jobs[test, name, seed] = pool.submit(
                    execute, f"{tag}/{test}/{name}_{seed}", collections,
                    saving(workload) if name == "table_learning" else workload, setup, image,
                    ratio, seed)
    return {k: j.result() for k, j in jobs.items()}, threshold


def write_rows(path, rows):
    with path.open("w", newline="", encoding="ascii") as f:
        writer = csv.DictWriter(f, rows[0])
        writer.writeheader()
        writer.writerows(rows)


def table_of(group, clock, runs) -> list:
    """Totals are means over seeds. The range compares runs with equal seeds."""
    rows = []
    for test, name in dict.fromkeys(k[:2] for k in runs):
        total = [sum(r["cycles"] for r in runs[test, name, seed]) for seed in SEEDS]
        base = [sum(r["cycles"] for r in runs[test, "deep_prefetch", seed]) for seed in SEEDS]
        change = [100 * (t / b - 1) for t, b in zip(total, base)]
        merged = summarise([r for seed in SEEDS for r in runs[test, name, seed]])
        row = {"workload": f"{group}/{test}", "clock": clock, "strategy": name,
               "queries": merged["queries"] // len(SEEDS), "total": round(sum(total) / len(SEEDS)),
               "change_percent": round(100 * (sum(total) / sum(base) - 1), 2),
               "change_low": round(min(change), 2), "change_high": round(max(change), 2),
               **{k: merged[k] for k in ("mean", "p50", "p95", "p99", "max")},
               "beats": merged["beats"] // len(SEEDS)}
        rows.append(row)
        print(f"{row['workload']:20} {clock} {name:22} total {row['total']:10} "
              f"{row['change_percent']:7}% [{row['change_low']}, {row['change_high']}]  "
              f"p50 {row['p50']:6} p99 {row['p99']:6} beats {row['beats']}", flush=True)
    return rows


def classes(records) -> dict:
    """How well the measured first-beat latency separates the actual loads."""
    out = {}
    for load in sorted({r["load"] for r in records}):
        some = [r for r in records if r["load"] == load]
        out[load] = {"first_beat_p50": percentile([r["first_beat"] for r in some], 0.5),
                     "first_beat_p99": percentile([r["first_beat"] for r in some], 0.99),
                     "class_share": [round(sum(service_class(r["first_beat"] or None) == c
                                               for r in some) / len(some), 3) for c in range(4)]}
    return out


def synthetic(pool) -> None:
    collections, base = corpus()
    train, base = S.sessions(collections, 300, 1, base)
    holdout, base = S.sessions(collections, 200, 2, base)
    drift, base = S.sessions(collections, 200, 3, base, shift=1)
    pages = S.templates(S.visit_counts(collections, train))
    fixed = S.encode_table(S.fit_table(S.average_cycles(collections, train, pages)))
    rows, notes = [], {}
    for clock, ratio in RATIOS.items():
        runs, threshold = compare(f"synthetic/{clock}", collections, loaded(train),
                                     {"holdout": loaded(holdout), "drift": loaded(drift)},
                                     pool, ratio, fixed)
        rows += table_of("synthetic", clock, runs)
        notes[clock] = {"threshold": threshold,
                        "classes": classes(runs["holdout", "deep_prefetch", 1])}
        print(json.dumps(notes[clock]), flush=True)
    write_rows(ROOT / "synthetic.csv", rows)
    (ROOT / "synthetic.json").write_text(json.dumps(notes, indent=1) + "\n")


def random_checks(cases: int) -> None:
    """Random collections, plans, traffic and stalls. Every result must be exact."""
    from bench.fuzz import random_case
    queries = beats = stalled = 0
    for seed in range(cases):
        collections, workload, setup, _ = random_case(seed)
        for i, q in enumerate(q for s in workload for q in s.queries):
            q.latency, q.interval = (0, 30, 60, 95)[(seed + i // 5) % 4], 1
        directory = ROOT / "test"
        write_inputs(directory, collections, workload, setup)
        stall = seed % 4 == 3
        events, results = simulate(directory, f"+dram={CONFIG}", f"+ratio={(2, 4, 8)[seed % 3]}",
                                   f"+seed={seed}", *(["+stall"] if stall else []))
        check(collections, workload, events, results)
        text = (directory / "dram.yaml").read_text()
        served = int(re.search(r"^engine_bytes: (\d+)", text, re.M).group(1))
        # A refused last query leaves its latency probe in flight when the run ends.
        last = workload[-1].queries[-1]
        flying = probe_range(last, collections[last.task])[1] if events[-1]["status"] >> 31 else 0
        flying += 2 * 16 * setup.background
        extra = served / 64 - events[-1]["total_beats"]     # Half beats may be under way.
        if not 0 <= extra <= flying:
            raise SystemExit(f"FAIL: seed {seed}, DRAM served {extra} unexplained beats")
        queries += sum(e["kind"] == "q" for e in events)
        beats += events[-1]["total_beats"]
        stalled += stall
    print(f"PASS: {cases} random cases on LPDDR5, {queries} queries, {beats} beats, "
          f"{stalled} cases under random stalls")


def bounds() -> None:
    """Compare DRAM timings with the bounds issued for the slowest fixed-latency class.

    Reads build/scan/certificates.json (`make retrieval`) and the event log of the
    synthetic holdout run without resident pages.
    """
    limit = {row["collection"]: row["certificate"] for row in
             json.loads(Path("build/scan/certificates.json").read_text())
             if row["service_class"] == 2
             and row["certificate"]["plan"] == S.DEFAULT._asdict()}
    collections, base = corpus()
    _, base = S.sessions(collections, 300, 1, base)
    workload = loaded(S.sessions(collections, 200, 2, base)[0])
    queries = [q for s in workload for q in s.queries]
    rows = []
    for clock in RATIOS:
        with (ROOT / f"synthetic/{clock}/holdout/deep_prefetch_1/events.csv").open() as source:
            events = [e for e in csv.DictReader(source) if e["kind"] == "q"]
        for load in sorted(set(LOAD.values())):
            row = {"clock": clock, "load": load, "queries": 0, "guard_held": 0, "over_bound": 0,
                   "over_bound_unnoticed": 0, "largest_ratio": 0.0}
            for q, e in zip(queries, events, strict=True):
                if q.latency != load:
                    continue
                status, bound = int(e["status"]), limit[q.task]["bounds"]["ub_cycles"]
                cycles = int(e["last"]) - int(e["fire"])
                latency, spacing = status >> 12 & 255, status >> 20 & 15
                row["queries"] += 1
                # What the hardware itself measured, against the slowest guard.
                held = 0 < latency <= GUARD[2][0] and 0 < spacing <= GUARD[2][1]
                row["guard_held"] += held
                row["over_bound"] += cycles > bound
                row["over_bound_unnoticed"] += cycles > bound and held
                row["largest_ratio"] = max(row["largest_ratio"], round(cycles / bound, 3))
            rows.append(row)
            print(row, flush=True)
    write_rows(ROOT / "bounds.csv", rows)


FACTORS = (1.5, 2, 3, 4, 6)            # Deadlines in multiples of the training mean.


def contract(pool) -> None:
    """Admission by per-class guards against admission by a service contract.

    The contract (lag, rate) is calibrated on training sessions: for every rate the
    lag is the largest lateness seen, and the pair with the smallest mean bound
    wins. Deadlines come from measured training times, so neither side sets them.
    The controller does not promise anything here. The holdout runs count how often
    the calibrated contract is broken.
    """
    collections, base = corpus()
    train, base = S.sessions(collections, 300, 1, base)
    holdout, base = S.sessions(collections, 200, 2, base)
    pages = S.templates(S.visit_counts(collections, train))
    train, holdout = loaded(train), loaded(holdout)
    tasks = [q.task for s in train for q in s.queries]
    cases = [B.worst_cases(c) for c in collections]
    signatures = range(2 * len(collections))
    rows, notes = [], {}
    for clock, ratio in RATIOS.items():
        tag = f"contract/{clock}"
        image = image_file(ROOT / tag / "train.hex", collections, train)
        jobs = {rate: pool.submit(execute, f"{tag}/train/{rate}", collections, train,
                                  Setup(FIXED, S.DEFAULT, contract=(0, rate)), image, ratio)
                for rate in range(1, 16)}
        options = {}
        for rate, job in jobs.items():
            records = job.result()
            lag = max(r["late"] for r in records)
            if lag < LATE_LIMIT:
                bound = [B.contract_bound(c, S.DEFAULT, (lag, rate), w)[0]
                         for c, w in zip(collections, cases)]
                options[rate] = sum(bound[t] for t in tasks) / len(tasks), lag, bound
        rate = min(options, key=options.get)
        _, lag, bound = options[rate]
        spent = defaultdict(list)
        for t, r in zip(tasks, jobs[rate].result(), strict=True):
            spent[t].append(r["engine_cycles"])
        mean = {t: sum(v) / len(v) for t, v in spent.items()}
        timed = copy.deepcopy(holdout)
        for i, q in enumerate(q for s in timed for q in s.queries):
            q.deadline = min(65535, int(mean[q.task] * FACTORS[i % len(FACTORS)]))

        def table(bounds):
            """Sessions of eight or more queries load their template."""
            return {table_index(sig, level, b): plan_word(
                        S.DEFAULT, S.CAPACITY if b >= 3 else 0, value is not None, value or 0)
                    for sig in signatures for level in range(4) for b in range(8)
                    for value in [bounds(sig // S.PROFILES, level)]}

        guarded = {(t, level): B.upper_bound(c, S.DEFAULT, GUARD[level], cases[t])[0]
                   for t, c in enumerate(collections) for level in range(3)}
        setups = {
            "class_guards": Setup(TABLE, templates=pages, background=True,
                                  table=table(lambda t, level: guarded.get((t, level)))),
            "contract": Setup(TABLE, templates=pages, background=True, contract=(lag, rate),
                              table=table(lambda t, level: bound[t])),
        }
        image = image_file(ROOT / tag / "holdout.hex", collections, timed)
        runs = {(name, seed): pool.submit(execute, f"{tag}/holdout/{name}_{seed}", collections,
                                          timed, setup, image, ratio, seed)
                for name, setup in setups.items() for seed in SEEDS}
        queries = [q for s in timed for q in s.queries]
        for name in setups:
            for load in (*sorted(set(LOAD.values())), "all"):
                row = {"clock": clock, "admission": name, "load": load, "queries": 0,
                       "admitted": 0, "missed": 0, "bound_exceeded": 0, "contract_broken": 0,
                       "exceeded_in_contract": 0}
                for seed in SEEDS:
                    for q, r in zip(queries, runs[name, seed].result(), strict=True):
                        if load not in ("all", q.latency):
                            continue
                        row["queries"] += 1
                        if r["status"] >> 31:
                            continue
                        over = r["engine_cycles"] > r["bound"]
                        broken = name == "contract" and r["late"] > lag
                        row["admitted"] += 1
                        row["missed"] += r["engine_cycles"] > q.deadline
                        row["bound_exceeded"] += over
                        row["contract_broken"] += broken
                        row["exceeded_in_contract"] += name == "contract" and over and not broken
                rows.append(row)
                print(row, flush=True)
                if row["exceeded_in_contract"]:
                    raise ValueError("A query broke its bound although the contract held")
        notes[clock] = {"rate": rate, "lag": lag, "bounds": bound, "training_mean": mean,
                        "guard_bounds": [[guarded[t, level] for level in range(3)]
                                         for t in range(len(collections))],
                        "options": {r: {"mean_bound": round(o[0]), "lag": o[1]}
                                    for r, o in options.items()}}
        print(json.dumps(notes[clock]), flush=True)
    write_rows(ROOT / "contract.csv", rows)
    (ROOT / "contract.json").write_text(json.dumps(notes, indent=1) + "\n")


LEADS = (0, 100, 300, 1000, 3000)      # Cycles between opening a session and its query.


def lead(pool, source: Path) -> None:
    """Hide page loading behind the gap before the first query.

    Thresholds come from real.json, so nothing is fitted here.
    """
    known = json.loads((ROOT / "real.json").read_text())
    rows = []
    for group, names in (("personal", [f"personal{i}" for i in range(10)]), ("shared8", ["shared8"])):
        for clock, ratio in RATIOS.items():
            merged = defaultdict(list)
            for name, threshold in zip(names, known[f"{group}/{clock}"]["thresholds"], strict=True):
                with (source / f"{name}.pickle").open("rb") as f:
                    data = pickle.load(f)
                collections = data["collections"]
                pages = S.templates(S.visit_counts(collections, data["train"]))
                image = image_file(ROOT / name / clock / "lead.hex", collections, data["holdout"])
                setups = {"deep_prefetch": Setup(FIXED, S.DEFAULT)}
                for mode in (False, True):
                    setups["threshold" + "_background" * mode] = Setup(
                        THRESHOLD, S.DEFAULT, 28, threshold, templates=pages, background=mode)
                    setups["always_load" + "_background" * mode] = Setup(
                        FIXED, S.DEFAULT, 28, templates=pages, background=mode)
                jobs = {}
                for gap in LEADS:
                    workload = copy.deepcopy(data["holdout"])
                    for s in workload:
                        s.queries[0].idle = gap
                    for strategy, setup in setups.items():
                        for seed in SEEDS:
                            jobs[gap, strategy, seed] = pool.submit(
                                execute, f"{name}/{clock}/lead/{strategy}_{gap}_{seed}",
                                collections, workload, setup, image, ratio, seed)
                for key, job in jobs.items():
                    merged[key] += job.result()
            for gap in LEADS:
                base = sum(r["cycles"] for x in SEEDS for r in merged[gap, "deep_prefetch", x])
                for strategy in setups:
                    records = [r for x in SEEDS for r in merged[gap, strategy, x]]
                    first = [r["cycles"] for i, r in enumerate(records)
                             if i == 0 or records[i - 1]["session"] != r["session"]]
                    out = summarise(records)
                    row = {"workload": group, "clock": clock, "lead": gap, "strategy": strategy,
                           "queries": out["queries"] // len(SEEDS),
                           "change_percent": round(100 * (out["total"] / base - 1), 2),
                           **{k: out[k] for k in ("mean", "p50", "p95", "p99", "max")},
                           "first_mean": round(sum(first) / len(first), 1),
                           "first_p99": percentile(first, 0.99),
                           "beats": out["beats"] // len(SEEDS)}
                    rows.append(row)
                    print(row, flush=True)
    write_rows(ROOT / "lead.csv", rows)


def real(pool, source: Path) -> None:
    rows, notes = [], {}
    names = sorted(p.stem for p in source.glob("*.pickle"))
    groups = {"personal": [n for n in names if n.startswith("personal")],
              **{n: [n] for n in names if not n.startswith("personal")}}
    for group, members in groups.items():
        for clock, ratio in RATIOS.items():
            merged, thresholds = defaultdict(list), []
            for name in members:
                with (source / f"{name}.pickle").open("rb") as f:
                    data = pickle.load(f)
                if name == "shared500":        # About 2 MB per query. A quarter is enough.
                    data["train"], data["holdout"] = data["train"][::4], data["holdout"][::4]
                runs, threshold = compare(f"{name}/{clock}", data["collections"], data["train"],
                                             {"holdout": data["holdout"]}, pool, ratio)
                thresholds.append(threshold)
                for key, records in runs.items():
                    merged[key] += records
            rows += table_of(group, clock, merged)
            notes[f"{group}/{clock}"] = {
                "thresholds": thresholds, "classes": classes(merged["holdout", "deep_prefetch", 1])}
            print(json.dumps(notes[f"{group}/{clock}"]), flush=True)
    write_rows(ROOT / "real.csv", rows)
    (ROOT / "real.json").write_text(json.dumps(notes, indent=1) + "\n")


if __name__ == "__main__":
    os.environ.setdefault("SCAN_SIM", "build/scan/Vtb_scan_dram")
    started = time.time()
    if sys.argv[1] == "test":
        random_checks(int(sys.argv[2]))
        raise SystemExit
    if sys.argv[1] == "bounds":
        bounds()
        raise SystemExit
    with ThreadPoolExecutor(WORKERS) as executor:
        if sys.argv[1] == "synthetic":
            synthetic(executor)
        elif sys.argv[1] == "contract":
            contract(executor)
        elif sys.argv[1] == "lead":
            lead(executor, Path(sys.argv[2]))
        else:
            real(executor, Path(sys.argv[2]))
    print(f"Finished in {time.time() - started:.0f} s")
