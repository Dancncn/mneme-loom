"""Timing bounds for the experimental indexed scanner, outside the v1 whitelist."""

import itertools
import random
import time

from model.engine import PIPE, QUERY_II, QUERY_WRITE, Plan, run
from model.retrieval import PAGE

LAUNCH = 3             # START to the first cycle in which a request can issue.
RELOAD = 3             # First merged centroid to the first step on its list.


def _pages(base: int, beats: int):
    while beats:
        size = min(PAGE - base % PAGE, beats)
        yield base // PAGE, size
        base += size
        beats -= size


def lower_bound(shape, query_address, centroid_base, lists, resident, latency, interval,
                gap=2) -> int:
    """Cycles no plan can beat for this query, memory service and resident set.

    Every term counts one resource: the fixed pipeline, the encoder, 64 multipliers
    or the data bus. Bursts never cross a page, so each missing page costs one gap.
    """
    raw = shape.query_beats
    bursts = -(-(query_address % PAGE + raw) // PAGE)
    first = LAUNCH + latency
    encoded = first + 1 + (raw - 1) * max(QUERY_II, interval) + QUERY_II - 1 + QUERY_WRITE

    def scan(start, segments, bus):
        """Last operand read when scanning may start at `start`."""
        beats = sum(size for _, size in segments)
        missing = [size for page, size in segments if page not in resident]
        done = start + beats - 1
        if missing:
            done = max(done, bus + (sum(missing) - 1) * interval + gap * (len(missing) - 1) + 1)
        return done

    segments = list(_pages(centroid_base, shape.beats(shape.lists)))
    drain = PIPE + scan(encoded, segments, first + raw * interval + gap * bursts)
    results = min(shape.k, sum(count for _, count in lists))
    segments = [s for base, count in lists for s in _pages(base, shape.beats(count))]
    if not segments:
        return drain + len(lists) + 2
    return (PIPE + scan(drain + RELOAD, segments, drain + RELOAD + latency)
            + results + (results < shape.k))


# Every plan the hardware can express: the burst buffer holds 64 beats.
PLAN_SPACE = tuple(Plan(depth, burst, lanes, grouped)
                   for depth in (1, 2, 4, 8) for burst in (2, 4, 8, 16) if depth * burst <= 64
                   for lanes in (64, 32, 16) for grouped in (0, 1))


def _embeds(small, large) -> bool:
    """True if burst sizes `small` map in order onto bursts of `large` at least as big."""
    i = 0
    for size in large:
        if i < len(small) and small[i] <= size:
            i += 1
    return i == len(small)


def worst_cases(collection) -> list:
    """Probe sequences that decide the worst case over all real probe sets.

    A replacement must cover the original page segments AND supply at least
    as many results up to K. Empty lists still consume descriptor cycles.
    A sequence is maximal only if every stronger list is already in use.
    """
    shape = collection.shape
    groups = {}
    for base, count, _ in collection.lists:
        sizes = tuple(size for _, size in _pages(base, shape.beats(count)))
        groups.setdefault((sizes, min(count, shape.k)), []).append((base, count))
    stronger = {}
    for key in groups:
        sizes, results = key
        above = [other for other in groups if other != key and other[1] >= results
                 and _embeds(sizes, other[0])]
        # Otherwise at least one stronger replacement is always available.
        if sum(len(groups[k]) for k in above) < shape.nprobe:
            stronger[key] = above
    cases = []

    def extend(prefix, used):
        if len(prefix) == shape.nprobe:
            if all(used.get(k, 0) == len(groups[k]) for key in used for k in stronger[key]):
                cases.append(tuple(prefix))
            return
        for key in stronger:
            n = used.get(key, 0)
            if n < len(groups[key]):
                extend(prefix + [groups[key][n]], {**used, key: n + 1})

    extend([], {})
    return cases


def upper_bound(collection, plan: Plan, guard, cases, gap=2) -> tuple[int, tuple]:
    """Largest cost inside the guard, and the probe list that causes it.

    Latency and beat spacing sit at their limits and nothing is resident. Later
    arrivals or extra bursts can only delay a max-plus recurrence, so these
    corners dominate every other case with the same lists.
    """
    latency, interval = guard
    # How a raw query straddles page boundaries matters, and no single position is
    # always the worst, so every distinct split is tried.
    splits = {}
    for address in range(PAGE):
        splits.setdefault(tuple(s for _, s in _pages(address, collection.shape.query_beats)), address)
    return max((run(collection.shape, address, collection.centroid_base, case, plan, (),
                    latency, interval, gap).cycles, case)
               for address in splits.values() for case in cases)


def guarantee_bound(collection, guard, cases, gap=2) -> int:
    """No plan this hardware can express guarantees fewer cycles inside the guard.

    Fewer lanes or grouping only delay steps when nothing is resident, so the
    64-lane plans in probe order decide the minimum.
    """
    return min(upper_bound(collection, plan, guard, cases, gap)[0]
               for plan in PLAN_SPACE if plan.lanes == 64 and not plan.grouped)


def contract_bound(collection, plan: Plan, contract, cases) -> tuple[int, tuple]:
    """Largest cost while the memory keeps its service contract (lag, rate).

    Beat n requested at a(n) arrives no later than F(n) + lag, where
    F(n) = max(a(n), F(n-1)) + rate. A memory with first-beat latency lag + rate,
    beat spacing `rate` and no gap between bursts delivers at exactly these times.
    Everything downstream is a max-plus recurrence, so earlier data never costs time.
    """
    lag, rate = contract
    return upper_bound(collection, plan, (lag + rate, rate), cases, gap=0)


def counterexample(collection, plan: Plan, guard, bound: int, samples: int, seed: int, gap=2):
    """Try to exceed `bound` inside the guard. Returns the offending case or None.

    Corners are drawn as often as interior points. Every burst gets its own latency.
    """
    rng = random.Random(seed)
    shape, (top_latency, top_interval) = collection.shape, guard
    real = [(base, count) for base, count, _ in collection.lists]
    heavy = sorted(real, key=lambda x: -x[1])[:max(shape.nprobe, len(real) // 4)]
    pages = sorted({p for base, count in real for p, _ in _pages(base, shape.beats(count))}
                   | {p for p, _ in _pages(collection.centroid_base, shape.beats(shape.lists))})
    worst = 0
    for _ in range(samples):
        lists = rng.sample(heavy if rng.random() < 0.6 else real, shape.nprobe)
        kind = rng.random()
        interval = top_interval if kind < 0.7 else rng.randint(1, top_interval)
        resident = () if rng.random() < 0.5 else set(rng.sample(pages, min(28, len(pages))))
        if kind < 0.4:
            latencies = itertools.repeat(top_latency)
        else:
            low = rng.randint(1, top_latency)
            latencies = iter(lambda: rng.randint(low, top_latency), None)
        cost = run(shape, rng.randrange(PAGE), collection.centroid_base, lists, plan, resident,
                   top_latency, interval, gap, latencies)
        worst = max(worst, cost.cycles)
        if cost.cycles > bound:
            return {"lists": lists, "cycles": cost.cycles, "bound": bound}
    return None


# ---- Dual bound for residency placement ----------------------------------------

def placement_bound(collection, queries, latency, interval, capacity=28, gap=2,
                    steps=300, budget_ms=1000) -> float:
    """Lower bound on mean query cycles over every choice of `capacity` pages.

    One query costs at least max(compute, bus) in each phase. Mixing both terms with
    weights in [0, 1] keeps a valid bound that is linear in the pages, so the best
    placement is a knapsack with unit weights. The time budget includes setup.
    Return the strongest completed bound, starting with the compulsory first scan.
    """
    if not queries or budget_ms < 0 or steps < 0 or capacity < 0:
        raise ValueError("expected queries and nonnegative budget, steps and capacity")
    deadline = time.perf_counter_ns() + int(budget_ms * 1_000_000)
    shape = collection.shape
    raw = shape.query_beats
    encoded = (LAUNCH + latency + 1 + (raw - 1) * max(QUERY_II, interval) + QUERY_II - 1
               + QUERY_WRITE)
    compute = encoded + shape.beats(shape.lists) - 1
    floor = float(compute + PIPE)
    if not budget_ms or not steps:
        return floor
    centroids = [(page, size * interval + gap)
                 for page, size in _pages(collection.centroid_base, shape.beats(shape.lists))]
    phases, constant = [], 0.0
    for q in queries:
        if time.perf_counter_ns() >= deadline:
            return floor
        bursts = -(-(q.address % PAGE + raw) // PAGE)
        bus = LAUNCH + latency + raw * interval + gap * bursts
        phases.append((compute, bus - interval - gap + 1, centroids))
        lists = [collection.lists[p] for p in q.probes]
        segments = [s for base, count, _ in lists for s in _pages(base, shape.beats(count))]
        if not segments:
            # The centroid drain is followed only by descriptors and exhaustion.
            constant += PIPE + len(lists) + 2
            continue
        beats = sum(s for _, s in segments)
        # The latency of the first miss is charged in proportion to the missing beats.
        phases.append((beats - 1, 1 - interval - gap,
                       [(page, size * (interval + latency / beats) + gap)
                        for page, size in segments]))
        results = min(shape.k, sum(count for _, count, _ in lists))
        constant += PIPE + RELOAD + PIPE + results + (results < shape.k)
    weight = [0.5] * len(phases)
    compute_total = sum(p[0] for p in phases)
    best = constant + compute_total  # The all-compute weights are feasible as well.
    scale = max(1.0, compute_total / len(phases))
    for step in range(steps):
        gain = {}
        value = constant
        for (compute, bus, items), w in zip(phases, weight):
            if time.perf_counter_ns() >= deadline:
                return best / len(queries)
            value += (1 - w) * compute + w * (bus + sum(c for _, c in items))
            for page, c in items:
                gain[page] = gain.get(page, 0.0) + w * c
        chosen = set(sorted(gain, key=gain.get, reverse=True)[:capacity])
        value -= sum(gain[p] for p in chosen)
        best = max(best, value)
        rate = 1.0 / (scale * (1 + step / 10))
        for i, (compute, bus, items) in enumerate(phases):
            if time.perf_counter_ns() >= deadline:
                return best / len(queries)
            slope = bus + sum(c for page, c in items if page not in chosen) - compute
            weight[i] = min(1.0, max(0.0, weight[i] + rate * slope))
    return best / len(queries)
