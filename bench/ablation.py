"""Measure the value of each input to the page-count decision.

Run these four TABLE configurations alongside the existing THRESHOLD baseline
on the same holdout sessions. Each has the same lookup cost, template contents
and scan plan. Only the number of pages to preload may change.
"""

from collections import Counter, defaultdict

from bench.simulate import TABLE, Setup
from model import scheduler as S
from model.encoding import bucket_of
from model.retrieval import SERVICE


def page_setups(averages, train, pages) -> dict[str, Setup]:
    """Fit a full page table and three tables that each ignore one input.

    Use the scheduler's cold-load cost and bucket midpoints. When an input is
    hidden, pool costs over its training frequencies, counting each session
    once. This covers even combinations absent from a small training set.
    The signature still identifies *which* pages to load in every experiment.
    Unknown service uses the same zero-page fallback in all four tables.
    """
    levels = {interval: i for i, (_, interval) in enumerate(SERVICE)}
    variants = (
        ("pages_full", None, None),
        ("pages_no_signature", 0, Counter(s.sig for s in train)),
        ("pages_no_service", 1, Counter(levels[s.queries[0].interval] for s in train)),
        ("pages_no_length", 2, Counter(bucket_of(s.uses or len(s.queries)) for s in train)),
    )
    costs = {}
    for sig in pages:
        for level, service in enumerate(SERVICE):
            for bucket, uses in enumerate(S.BUCKET_USES):
                costs[sig, level, bucket] = {
                    n: S.load_cycles(n, *service) + uses * averages[sig, level, n, S.DEFAULT]
                    for n in S.PAGES
                }

    setups = {}
    for name, hidden, frequencies in variants:
        pooled = defaultdict(Counter)
        groups = {}
        for key, row in costs.items():
            group = key if hidden is None else key[:hidden] + key[hidden + 1:]
            groups[key] = group
            weight = 1 if hidden is None else frequencies[key[hidden]]
            for n, cost in row.items():
                pooled[group][n] += weight * cost
        best = {group: min(S.PAGES, key=row.get) for group, row in pooled.items()}
        table = {key: (best[group], S.DEFAULT) for key, group in groups.items()}
        setups[name] = Setup(TABLE, table=S.encode_table(table), templates=pages)
    return setups
