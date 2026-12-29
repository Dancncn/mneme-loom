"""Random collections, plans, sessions and idle times: model against RTL.

Every case checks all results and predicts the clock cycle of every START, last
result and completion. Stall cases randomise memory handshakes, per-burst
latency and result back-pressure, where only the results are checked.
"""

import os
import random
import sys
from dataclasses import replace

from bench.simulate import (FIXED, ROOT, TABLE, THRESHOLD, Setup, check, memory_image, predict,
                            simulate, write_inputs)
from model.encoding import Session, plan_word
from model.engine import Plan, probe_range
from model.retrieval import SERVICE, Query, Shape, corpus, search, trace

PLANS = [Plan(d, b, lanes, g) for d in (1, 2, 4, 8) for b in (2, 4, 8, 16)
         for lanes in (16, 32, 64) for g in (0, 1) if d * b <= 64]


def random_case(seed: int):
    rng = random.Random(seed)
    shapes = []
    for _ in range(rng.randint(1, 6)):
        dim = rng.choice((16, 32, 64, 128, 256, 512, 768))
        lists = rng.choice((4, 8, 16, 32))
        shapes.append(Shape(dim, rng.randint(lists, 120 if dim > 128 else 600), lists,
                            rng.randint(1, min(8, lists)), rng.randint(1, 16)))
    collections, base = corpus(shapes, seed)
    service = [(rng.randint(2, 130), rng.randint(1, 5)) for _ in range(3)] \
        if rng.random() < 0.5 else SERVICE
    queries, base = trace(collections, 60, seed, base, service=service, mix=[1] * len(shapes),
                          idle=rng.choice(((0, 0), (0, 60), (0, 600), (0, 4000))))
    if rng.random() < 0.4:
        for q in queries:
            if rng.random() < 0.5:
                q.deadline = rng.choice((0, 500, 1000, 65535))
    sessions = []
    while queries:
        n = min(len(queries), rng.randint(1, 20))
        # Exercise both topic profiles. Later queries may deliberately target
        # a different collection from the session's first query.
        sig = queries[0].task * 2 + rng.randrange(2)
        sessions.append(Session(sig, queries[:n], rng.randint(0, 255),
                                rng.random() < 0.5, rng.choice((0, 0, 100, 2500))))
        queries = queries[n:]

    def word():
        return plan_word(rng.choice(PLANS), rng.randint(0, 28), rng.random() < 0.7,
                         rng.randint(0, 1500))

    pages = [page for c in collections for page in range(c.centroid_base // 16, base // 16)]
    signatures = 2 * len(collections)
    templates = {sig: rng.sample(sorted(set(pages)), min(len(set(pages)), rng.randint(1, 28)))
                 for sig in range(signatures) if rng.random() < 0.7}
    extra = random.Random(f"extra/{seed}")          # Leaves older cases unchanged.
    setup = Setup(rng.choice((FIXED, THRESHOLD, TABLE)), rng.choice(PLANS), rng.randint(0, 28),
                  rng.randint(0, 40), rng.random() < 0.7,
                  {i: word() for i in range(signatures * 32)}, templates,
                  tuple((rng.choice((60, 112)), rng.randint(1, 5)) for _ in range(4)),
                  background=extra.random() < 0.5,
                  contract=(extra.choice((0, 30, 60, 120, 400)), extra.randint(1, 6))
                  if extra.random() < 0.5 else None)
    return collections, sessions, setup, rng.randint(0, 4)


def check_guard():
    """Directed admission decisions, independent of the model's expected status."""
    collections, base = corpus((Shape(64, 16, 4, 1, 2), Shape(16, 32, 8, 1, 2),
                                Shape(16, 16, 4, 1, 2)), seed=47)
    expected = []

    def query(task=0, *, accept, deadline=1000, latency=4, interval=1):
        nonlocal base
        c = collections[task]
        q = Query(task, [0] * c.shape.dim, latency, interval, 0, base)
        base += c.shape.query_beats
        q.probes, q.result = search(c, q.raw)
        q.deadline = deadline
        expected.append(accept)
        return q

    sessions = [
        Session(1, [
            query(accept=False),                          # No measurement yet.
            query(accept=True),                           # Same collection, profile 1.
            query(1, accept=False),                       # Wrong collection.
            query(1, accept=True, deadline=None),          # Ordinary query is unaffected.
            query(accept=False, deadline=999),
            query(accept=False, deadline=65536 + 1000),   # Would wrap to a valid deadline.
            query(accept=True, deadline=None, latency=256),
            query(accept=False),                          # Latency overflow.
            query(accept=True, deadline=None, interval=16),
            query(accept=False),                          # Spacing overflow.
            query(accept=True, deadline=None, latency=255, interval=15),
            query(accept=True),                           # Exact maxima are representable.
            query(2, accept=False),                       # No pair in either region.
            query(accept=False),                          # Cannot reuse the old spacing.
            query(accept=True),
        ]),
        Session(0, [query(accept=False)]),                # Certified bit with UB = 0.
        Session(2, [query(1, accept=False, deadline=0),    # One-beat query, two centroids.
                    query(1, accept=True)]),
    ]
    word = plan_word(Plan(4, 16), certified=True, bound=1000)
    setup = Setup(TABLE, guard=((255, 15),) * 4,
                  table={i: word if i >= 32 else word & 0xffff for i in range(96)})
    directory = ROOT / "guard"
    write_inputs(directory, collections, sessions, setup)
    events, results = simulate(directory)
    rows, _ = predict(collections, sessions, setup, first=events[0])
    check(collections, sessions, events, results, rows)
    completed = [e for e in events if e["kind"] == "q"]
    actual = [not e["status"] >> 31 for e in completed]
    if actual != expected:
        raise ValueError(f"Guard decisions {actual}, expected {expected}")
    # No preload or learning here, and all probes finish before STATUS.
    for q, e in zip((q for s in sessions for q in s.queries), completed):
        if e["status"] >> 31 and (e["bursts"], e["beats"]) != (1, probe_range(q, collections[q.task])[1]):
            raise ValueError(f"Refused query probed beyond its operands: {e}")
    print(f"PASS: {len(expected)} directed guard decisions")


def check_malformed():
    """Malformed non-realtime and real-time STARTs against the cycle model on SoC.

    Ordinary queries must obey query_ok as strictly as real-time ones, never wrap
    the 20-bit beat address, never probe or fetch when query_ok fails, and leave
    the engine able to run the following well-formed query.
    """
    from dataclasses import replace

    shapes = (Shape(64, 64, 4, 2, 4), Shape(64, 64, 4, 2, 0))  # Task 1 has k=0.
    collections, base = corpus(shapes, seed=53)
    rng = random.Random(53)
    configs = ((THRESHOLD, Setup(THRESHOLD, threshold=4)),
               (FIXED, Setup(FIXED)), (TABLE, Setup(TABLE, table={})))
    directory = ROOT / "malformed"
    for policy, setup in configs:
        queries = []
        qaddr = base
        for i in range(36):
            kind = i % 6
            task, address, deadline = 0, qaddr, None
            if kind == 1:
                address = (1 << 20) - 1          # Wraps once 2 query beats are added.
            elif kind == 2:
                task = 5                          # Never configured task slot.
            elif kind == 3:
                task = 1                          # Configured with k = 0.
            elif kind == 4:
                task = 8                          # Sets reserved START bit 23.
            elif kind == 5 and policy == FIXED:
                deadline = 1000                   # Well-formed real-time without TABLE UB.
            q = Query(task, [rng.randrange(-100, 100) for _ in range(64)], 24, 1, 2, address)
            q.deadline = deadline
            if (kind == 0 or (kind == 5 and deadline is None)):
                q.probes, q.result = search(collections[0], q.raw)
            queries.append(q)
            qaddr += 2
        run_sessions = [Session(0, queries, 12, False, 4)]
        # Keep raw query payloads inside the testbench memory array. A malformed
        # query is never fetched, so park its payload at a safe scratch address
        # instead of emitting an out-of-range @fffff section that would abort
        # $readmemh and leave later query vectors uninitialized (X).
        mem_queries = []
        scratch = base + 0x4000
        for q in queries:
            if q.address + collections[0].shape.query_beats > (1 << 20):
                q = replace(q, address=scratch)
                scratch += collections[0].shape.query_beats
            mem_queries.append(q)
        memory = memory_image(collections, mem_queries)
        write_inputs(directory, collections, run_sessions, setup, memory=memory)
        events, results = simulate(directory, "+gap=2")
        rows, _ = predict(collections, run_sessions, setup, 2, events[0])
        check(collections, run_sessions, events, results, rows)
        done_q = [e for e in events if e["kind"] == "q"]
        rejected = [e for e in done_q if e["status"] >> 31]
        accepted = len(done_q) - len(rejected)
        zero_io = sum(1 for e in rejected if e["bursts"] == 0 and e["beats"] == 0)
        probed = sum(1 for e in rejected if e["bursts"] > 0)
        want_accepted = 6 if policy == FIXED else 12
        want_probed = 6 if policy == FIXED else 0
        if (accepted, zero_io, probed) != (want_accepted, 24, want_probed):
            raise ValueError(f"Policy {policy}: accepted/zero-IO/probed counts "
                             f"{accepted}/{zero_io}/{probed}, expected "
                             f"{want_accepted}/24/{want_probed}")
    print("PASS: non-realtime query_ok refusals match the cycle model with zero memory traffic")


def main(cases: int) -> None:
    check_guard()
    check_malformed()
    queries = fills = rejected = stalls = background = 0
    for seed in range(cases):
        collections, sessions, setup, gap = random_case(seed)
        directory = ROOT / "fuzz"
        write_inputs(directory, collections, sessions, setup)
        stall = seed % 4 == 3
        events, results = simulate(directory, f"+gap={gap}", *(["+stall"] if stall else []))
        try:
            if stall:
                check(collections, sessions, events, results)
                stalls += 1
            else:
                rows, device = predict(collections, sessions, setup, gap, events[0])
                check(collections, sessions, events, results, rows)
                fills += device.fills
        except ValueError as error:
            raise SystemExit(f"FAIL: seed {seed}, {setup.policy=} {setup.learn=} {gap=} "
                             f"{setup.plan}: {error}")
        queries += sum(e["kind"] == "q" for e in events)
        background += setup.background
        rejected += sum(e["status"] >> 31 for e in events)
    print(f"PASS: {cases} random cases, {queries} queries, {rejected} rejected, "
          f"{fills} learned pages, {background} cases with background loading, "
          f"{stalls} cases under random stalls")


def crosscheck(cases: int, simulators: list) -> None:
    """Every simulator must produce the same events and results, byte for byte."""
    for simulator in simulators:
        os.environ["SCAN_SIM"] = simulator
        check_guard()
    for seed in range(cases):
        collections, sessions, setup, gap = random_case(seed)
        directory = ROOT / "crosscheck"
        write_inputs(directory, collections, sessions, setup)
        logs = []
        for simulator in simulators:
            os.environ["SCAN_SIM"] = simulator
            simulate(directory, f"+gap={gap}")
            logs.append([(directory / name).read_bytes() for name in ("events.csv", "results.csv")])
        if any(log != logs[0] for log in logs):
            raise SystemExit(f"FAIL: simulators disagree on seed {seed}")
    print(f"PASS: {len(simulators)} simulators agree byte for byte on {cases} random cases")


if __name__ == "__main__":
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    if len(sys.argv) > 2:
        crosscheck(count, sys.argv[2:])
    else:
        main(count)
