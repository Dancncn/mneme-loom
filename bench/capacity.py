"""Measure what limits residency: the page budget or the choice of pages.

The directory holds 28 corpus pages (frames 4..31 of the 32-page data RAM), so
28 KiB is the largest resident set the current RTL can address. Three questions
are separated here, all on the same holdout sessions and the same cost model:

  budget     What would 56, 112, 224 or 448 pages buy? The selector is hindsight
             byte frequency inside the session, so this curve is an upper bound
             for any online policy at that budget, not a claim about a policy.
  selector   At the shipped budget of 28 pages, how much of that upper bound does
             the train-time template reach, and does picking pages by *this*
             session's frequency do better? It does not: within a session most
             pages appear once or twice, so ranking by session frequency mostly
             breaks ties, while cross-session popularity ranks pages that many
             queries touch.
  bound      A lower bound from resources alone (external bytes at the measured
             beat interval, multiply-adds at the array width, one cycle per page
             chunk). It assumes nothing about the pipeline, so ub/lb measures what
             the plan and the schedule leave on the table.

Cost model: model.engine.run_query, the same one the simulator is checked
against. Page loading is not included; docs/capacity.md reports it separately.

Run `make capacity` or `python3 -m bench.capacity`.
"""

import csv
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

from model import retrieval as R
from model import scheduler as S
from model.engine import run_query
from model.scheduler import DEFAULT

PAGE = R.PAGE
BUDGETS = (56, 112, 224, 448)
SHIPPED = 28


def spans(collection, query) -> list[tuple[int, int]]:
    """(page, beats) for the query vector and each probed list, in order."""
    out, base, left = [], query.address, collection.shape.query_beats
    while left:
        page = base // PAGE
        here = min(PAGE - base % PAGE, left)
        out.append((page, here))
        base += here
        left -= here
    for probe in query.probes:
        base, count, _ = collection.lists[probe]
        left = collection.shape.beats(count)
        while left:
            page = base // PAGE
            here = min(PAGE - base % PAGE, left)
            out.append((page, here))
            base += here
            left -= here
    return out


def workload(collection, query) -> int:
    """Multiply-adds one query must perform."""
    vectors = sum(collection.lists[p][1] for p in query.probes)
    return vectors * collection.shape.dim


def bound_of(query, macs: int, chunks: int, missed: int) -> int:
    """Resource lower bound: stream, multiply-adds, and page-chunk delivery."""
    stream = query.latency + missed * query.interval if missed else 0
    return max(stream, max(1, (macs + 63) // 64)) + chunks


def measure(collections, rows, resident_of) -> dict:
    """Hit bytes, cycles and the bound ratio for one selector over all queries."""
    hit = total = cycles = 0
    ratios = []
    for sig, query, sp in rows:
        resident = resident_of(sig, query)
        collection = collections[query.task]
        sampled = run_query(collections, query, DEFAULT, resident).cycles
        missed = sum(b for page, b in sp if page not in resident)
        bound = bound_of(query, workload(collection, query), len(sp), missed)
        hit += sum(b for page, b in sp if page in resident)
        total += sum(b for _, b in sp)
        cycles += sampled
        ratios.append(sampled / bound)
    ratios.sort()
    return {
        "hit_fraction": hit / total,
        "bytes": total,
        "cycles": cycles,
        "ratio_median": statistics.median(ratios),
        "ratio_p10": ratios[len(ratios) // 10],
        "ratio_p90": ratios[9 * len(ratios) // 10],
        "ratio_max": ratios[-1],
        "violations": sum(1 for r in ratios if r < 1.0),
        "over_150": sum(1 for r in ratios if r > 1.5),
        "queries": len(ratios),
    }


def frequency(sets, budget: int) -> set:
    """Hindsight: the heaviest pages of one session, in bytes."""
    counts = Counter()
    for sp in sets:
        for page, beats in sp:
            counts[page] += beats
    return set(page for page, _ in counts.most_common(budget))


def main(directory: Path) -> None:
    collections, base = R.corpus()
    train, base = S.sessions(collections, 300, 1, base)
    hold, base = S.sessions(collections, 200, 2, base)
    template = S.templates(S.visit_counts(collections, train))

    session_of = {}
    sets_of = {}
    rows = []
    for session in hold:
        sets = []
        for query in session.queries:
            sp = spans(collections[query.task], query)
            session_of[id(query)] = id(session)
            rows.append((session.sig, query, sp))
            sets.append(sp)
        sets_of[id(session)] = sets

    pool = Counter()
    for sets in sets_of.values():
        for sp in sets:
            for page, beats in sp:
                pool[page] += beats
    popular = set(page for page, _ in pool.most_common(SHIPPED))

    def trained(sig, query):
        return set(template.get(sig, []))

    def hindsight(budget):
        return lambda sig, query: frequency(sets_of[session_of[id(query)]], budget)

    configs = [("cold", 0, lambda sig, query: set()),
               ("template", SHIPPED, trained),
               ("global_popular", SHIPPED, lambda sig, query: popular)]
    configs += [(f"hindsight_{b}", b, hindsight(b)) for b in (SHIPPED,) + BUDGETS]

    results = {}
    print(f"{'selector':<16}{'pages':>7}{'hit bytes':>11}{'cycles':>13}"
          f"{'vs cold':>9}{'vs template':>13}")
    for name, pages, pick in configs:
        results[name] = measure(collections, rows, pick)
    cold = results["cold"]["cycles"]
    shipped = results["template"]["cycles"]
    for name, pages, _ in configs:
        row = results[name]
        print(f"{name:<16}{pages:>7}{100 * row['hit_fraction']:>10.1f}%"
              f"{row['cycles']:>13,}{100 * (1 - row['cycles'] / cold):>8.1f}%"
              f"{100 * row['cycles'] / shipped:>12.1f}%")

    shipped = results["template"]
    print(f"\nresource bound under the shipped template: median {shipped['ratio_median']:.2f}, "
          f"p10 {shipped['ratio_p10']:.2f}, p90 {shipped['ratio_p90']:.2f}, "
          f"max {shipped['ratio_max']:.2f}, "
          f"violations {shipped['violations']}/{shipped['queries']}, "
          f"above 1.5x {shipped['over_150']}")

    table = [
        {"selector": name, "pages": pages,
         "hit_fraction": round(results[name]["hit_fraction"], 4),
         "cycles": results[name]["cycles"],
         "vs_cold": round(1 - results[name]["cycles"] / results["cold"]["cycles"], 4),
         "vs_template": round(results[name]["cycles"] / results["template"]["cycles"], 4)}
        for name, pages, _ in configs
    ]
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "capacity.csv").open("w", encoding="ascii", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(table[0]))
        writer.writeheader()
        writer.writerows(table)
    (directory / "capacity.json").write_text(
        json.dumps({"table": table, "bound": shipped}, indent=2) + "\n", encoding="ascii")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("build/scan"))
