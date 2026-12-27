import itertools
import random
import unittest
from unittest.mock import patch

from model import scan_bounds as bounds
from model.engine import Plan, run, run_query
from model.retrieval import PAGE, Collection, Query, Shape


def collection(counts, probes, k, dim=16, base=0):
    """Lay out just the descriptors, including zero-length lists and packed tails."""
    shape = Shape(dim, sum(counts), len(counts), probes, k)
    c = Collection(shape, centroid_base=base)
    base += shape.beats(shape.lists)
    first = 0
    for count in counts:
        c.lists.append((base, count, first))
        base += shape.beats(count)
        first += count
    return c


def exhaustive(c, plan, guard):
    lists = [(base, count) for base, count, _ in c.lists]
    return max(run(c.shape, addr, c.centroid_base, order, plan, (), *guard).cycles
               for order in itertools.permutations(lists, c.shape.nprobe)
               for addr in range(PAGE))


class ContractBounds(unittest.TestCase):
    def test_any_service_within_the_contract_stays_below_the_bound(self):
        """Random jitter, gaps, plans and resident pages, judged by its own lateness."""
        rng = random.Random(5)
        tight = 0
        for _ in range(3000):
            c = collection([rng.randint(0, 60) for _ in range(5)], rng.randint(1, 3), 10,
                           rng.choice((16, 64, 256)), rng.randrange(32))
            plan = rng.choice(bounds.PLAN_SPACE)
            order = rng.sample([(base, n) for base, n, _ in c.lists], c.shape.nprobe)
            pages = {base // PAGE for base, _ in order if rng.random() < 0.3}
            rate = rng.randint(1, 5)
            interval = rng.randint(1, rate)
            draws = [rng.randint(1, rng.choice((20, 200))) for _ in range(2000)]
            address = rng.randrange(PAGE)
            args = c.shape, address, c.centroid_base, order, plan
            cost = run(*args, pages, 0, interval, rng.randint(0, 6), draws, rate)
            worst = run(*args, (), cost.late + rate, rate, 0)
            self.assertLessEqual(cost.cycles, worst.cycles)
            full, _ = bounds.contract_bound(c, plan, (cost.late, rate), bounds.worst_cases(c))
            self.assertLessEqual(worst.cycles, full)
            tight += cost.cycles > 0.8 * worst.cycles
        self.assertGreater(tight, 100)

    def test_the_reference_memory_is_exactly_as_late_as_promised(self):
        c = collection((40, 30, 20, 50), 2, 10, 64)
        lists = [(base, n) for base, n, _ in c.lists[:2]]
        for lag, rate in ((0, 1), (37, 2), (300, 6)):
            cost = run(c.shape, 3, c.centroid_base, lists, Plan(4, 16), (), lag + rate, rate, 0,
                       rate=rate)
            self.assertEqual(cost.late, lag)


class ProbeBounds(unittest.TestCase):
    def test_equal_beat_counts_can_produce_different_numbers_of_results(self):
        c = collection((1, 1, 4, 4), 2, 10)
        plan, guard = Plan(8, 8), (40, 1)
        bound, witness = bounds.upper_bound(c, plan, guard, bounds.worst_cases(c))
        self.assertEqual(bound, 117)
        self.assertEqual(bound, exhaustive(c, plan, guard))
        self.assertEqual(sum(n for _, n in witness), 8)

    def test_empty_descriptors_can_delay_the_last_list(self):
        c = collection((4, 0, 0, 0), 4, 1)
        plan, guard = Plan(8, 8), (40, 1)
        bound, witness = bounds.upper_bound(c, plan, guard, bounds.worst_cases(c))
        self.assertEqual(bound, 109)
        self.assertEqual(bound, exhaustive(c, plan, guard))
        self.assertEqual([n for _, n in witness], [0, 0, 0, 4])

    def test_pruning_matches_every_order_and_query_alignment(self):
        rng = random.Random(7)
        for dim in (16, 32, 64, 128, 256, 768):
            counts = (0, 1, 2, rng.randrange(3, 10), rng.randrange(3, 10))
            c = collection(counts, 3, rng.randrange(2, 16), dim, rng.randrange(PAGE))
            cases = bounds.worst_cases(c)
            for plan in (Plan(1, 2), Plan(4, 16, 16), Plan(8, 8, 64, 1)):
                guard = (rng.randrange(1, 100), rng.randrange(1, 5))
                with self.subTest(dim=dim, plan=plan):
                    self.assertEqual(bounds.upper_bound(c, plan, guard, cases)[0],
                                     exhaustive(c, plan, guard))


class PlacementBounds(unittest.TestCase):
    def setUp(self):
        self.c = collection((0, 0, 1, 2), 2, 3, base=15)
        self.queries = [Query(0, [], 40, 1, 0, 30, probes)
                        for probes in ([0, 1], [1, 2], [2, 3])]

    def test_empty_probe_set_skips_the_second_scan(self):
        q = self.queries[0]
        actual = run_query([self.c], q, Plan(4, 16), {0, 1}).cycles
        self.assertEqual(actual, 59)
        self.assertLessEqual(bounds.placement_bound(self.c, [q], 40, 1), actual)

    def test_instance_bound_includes_partial_and_empty_output(self):
        for q in self.queries:
            lists = [self.c.lists[p][:2] for p in q.probes]
            for pages in ((), (0,), (1,), (0, 1)):
                best = min(run_query([self.c], q, plan, pages).cycles
                           for plan in bounds.PLAN_SPACE)
                low = bounds.lower_bound(self.c.shape, q.address, self.c.centroid_base,
                                         lists, pages, q.latency, q.interval)
                self.assertLessEqual(low, best)

    def test_dual_bound_against_all_page_sets_and_plans(self):
        for capacity in range(3):
            best = min(sum(run_query([self.c], q, plan, pages).cycles for q in self.queries)
                       for pages in itertools.combinations((0, 1), capacity)
                       for plan in bounds.PLAN_SPACE) / len(self.queries)
            lower = bounds.placement_bound(self.c, self.queries, 40, 1, capacity)
            self.assertLessEqual(lower, best + 1e-9)

    def test_timeout_keeps_the_best_complete_iteration(self):
        # Give each clock read the same cost, including setup and partial iterations.
        def timed(budget):
            with patch.object(bounds.time, "perf_counter_ns",
                              side_effect=itertools.count(0, 1_000_000)) as clock:
                value = bounds.placement_bound(self.c, self.queries, 40, 1, 0,
                                               steps=30, budget_ms=budget)
                self.assertLessEqual(clock.call_count, budget + 2)
                return value

        sequence = [timed(ms) for ms in (0, 1, 4, 10, 20, 50, 100, 500, 1000)]
        self.assertEqual(sequence, sorted(sequence))
        self.assertGreater(sequence[0], 0)
        self.assertLess(sequence[0], sequence[3])
        self.assertLess(sequence[3], sequence[-1])
        self.assertEqual(sequence[-1], bounds.placement_bound(
            self.c, self.queries, 40, 1, 0, steps=30))


if __name__ == "__main__":
    unittest.main()
