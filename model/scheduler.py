"""Offline scheduler: session workloads, residency templates and the plan table.

It proposes plans from training sessions. model/verifier.py judges them. A plan
is (pages to load, burst depth, burst length, lanes, list order).
"""

import copy
import random
from collections import Counter, defaultdict

from model.encoding import Session, plan_word, table_index
from model.engine import FIRST, FRAMES, Plan, run_query
from model.retrieval import MIX, SERVICE, Query, clamp, search

CAPACITY = FRAMES - FIRST
PROFILES = 2                                  # Topic profiles per collection.
PAGES = (0, 2, 4, 6, 8, 12, 16, 20, 24, 28)
DEFAULT = Plan(4, 16)
SAVE_USES = 16                                # Shorter sessions never rewrite a template.
SHAPES = (Plan(4, 16), Plan(8, 8), Plan(4, 16, 64, 1), Plan(8, 8, 64, 1))
# A bucket holds every session length with the same floor(log2 N).
BUCKET_USES = tuple(((1 << b) + (2 << b) - 1) / 2 for b in range(7)) + (128.0,)


def signature(task: int, profile: int) -> int:
    return task * PROFILES + profile


def sessions(collections, count: int, seed: int, base: int, *, skew=1.1, shift=0,
             idle=(0, 2000), longest=7, save=False) -> tuple[list, int]:
    """Sessions of 1..128 similar queries. `shift` replaces every topic profile.

    Memory congestion changes every two to eight sessions, independently of them.
    The hardware only learns about a change from the first query that suffers it.
    The first query follows its session at once, so loading is never hidden.
    """
    rng = random.Random(seed)
    order = {}
    for t, c in enumerate(collections):
        for p in range(PROFILES):
            topics = [i for i, (_, size, _) in enumerate(c.lists) if size]
            random.Random(f"{t}/{p}/{shift}").shuffle(topics)
            order[t, p] = topics
    out, left, level = [], 0, None
    for _ in range(count):
        if not left:
            level = rng.choice([s for s in SERVICE if s != level])
            left = rng.randint(2, 8)
        left -= 1
        latency, interval = level
        t = rng.choices(range(len(collections)), MIX)[0]
        p = rng.randrange(PROFILES)
        c, topics = collections[t], order[t, p]
        weights = [1 / (r + 1) ** skew for r in range(len(topics))]
        queries = []
        for _ in range(max(1, min(128, round(2 ** rng.uniform(0, longest))))):
            _, size, first = c.lists[topics[rng.choices(range(len(topics)), weights)[0]]]
            seedling = c.vectors[first + rng.randrange(size)]
            raw = [clamp(round((x + rng.gauss(0, 14)) * 90), -32768, 32767) for x in seedling]
            q = Query(t, raw, latency + rng.randint(0, 8), interval, rng.randint(*idle), base)
            q.probes, q.result = search(c, raw)
            base += c.shape.query_beats
            queries.append(q)
        queries[0].idle = 0
        out.append(Session(signature(t, p), queries, save=save, idle=rng.randint(*idle)))
    return out, base


def visit_counts(collections, workload) -> dict:
    """Page visits per signature, independent of the plan."""
    counts = defaultdict(Counter)
    for s in workload:
        for q in s.queries:
            counts[s.sig].update(run_query(collections, q, DEFAULT, ()).visits)
    return counts


def templates(counts) -> dict:
    return {sig: [page for page, _ in c.most_common(CAPACITY)] for sig, c in counts.items()}


def global_template(counts) -> list:
    return [page for page, _ in sum(counts.values(), Counter()).most_common(CAPACITY)]


def load_cycles(pages: int, latency: int, interval: int, gap=2) -> int:
    """Cycles a cold session load adds before its first query can start."""
    if not pages:
        return 0
    spacing = 16 * interval + gap
    # Eight page bursts may be outstanding, enough to keep the bus busy here.
    return pages + latency + (pages - 1) * spacing + 15 * interval + 3


def average_cycles(collections, workload, pages, sample=150) -> dict:
    """Mean query cycles for every (signature, service class, pages, plan)."""
    grouped = defaultdict(list)
    for s in workload:
        grouped[s.sig] += s.queries
    out = {}
    for sig, queries in grouped.items():
        queries = queries[::max(1, len(queries) // sample)][:sample]
        for level, (latency, interval) in enumerate(SERVICE):
            moved = []
            for q in queries:
                q = copy.copy(q)
                q.latency, q.interval = latency + 4, interval
                moved.append(q)
            for n in PAGES:
                resident = set(pages[sig][:n])
                for plan in SHAPES:
                    out[sig, level, n, plan] = sum(
                        run_query(collections, q, plan, resident).cycles
                        for q in moved) / len(moved)
    return out


def fit_table(averages, admitted=None) -> dict:
    """Cheapest (pages, plan) for every signature, service class and length bucket.

    `admitted` maps (collection, service class) to the plans the verifier accepts.
    """
    signatures = sorted({key[0] for key in averages})
    table = {}
    for sig in signatures:
        for level, service in enumerate(SERVICE):
            for bucket, uses in enumerate(BUCKET_USES):
                allowed = SHAPES if admitted is None else admitted[sig // PROFILES, level]
                table[sig, level, bucket] = min(
                    ((n, plan) for n in PAGES for plan in allowed),
                    key=lambda c: load_cycles(c[0], *service) + uses * averages[sig, level, c[0], c[1]])
    return table


def fit_threshold(averages, workload) -> int:
    """Best single rule: load the whole template when at least T queries follow."""
    level = {interval: i for i, (_, interval) in enumerate(SERVICE)}

    def total(threshold):
        cycles = 0
        for s in workload:
            n = CAPACITY if len(s.queries) >= threshold else 0
            i = level[s.queries[0].interval]
            cycles += load_cycles(n, *SERVICE[i]) + len(s.queries) * averages[s.sig, i, n, DEFAULT]
        return cycles

    return min(range(1, 130), key=total)


def encode_table(table, certificates=None) -> dict:
    """Plan RAM image. Rows without a plan keep the uncertified baseline."""
    words = {i: plan_word(DEFAULT) for i in range(512)}
    for (sig, level, bucket), (pages, plan) in table.items():
        certificate = (certificates or {}).get((sig, level, bucket))
        words[table_index(sig, level, bucket)] = plan_word(
            plan, pages, certificate is not None, certificate or 0)
    return words
