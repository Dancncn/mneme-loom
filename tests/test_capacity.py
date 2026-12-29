"""Invariants for the residency capacity experiment.

The bound must never exceed a measured query, or it is not a bound. The hit
fraction must rise with the page budget. Neither property depends on the
workload, so a small corpus is enough here; the reported numbers come from
`make capacity`.
"""

import unittest

from bench import capacity as C
from model import retrieval as R
from model import scheduler as S
from model.engine import run_query
from model.scheduler import DEFAULT


class CapacityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shapes = tuple(R.Shape(dim, 192, 8, 2, 10)
                       for dim in (16, 32, 64, 128, 256, 768))
        cls.collections, base = R.corpus(shapes)
        cls.hold, base = S.sessions(cls.collections, 12, 2, base)
        cls.rows = []
        cls.sets = {}
        for session in cls.hold:
            sets = []
            for query in session.queries:
                sp = C.spans(cls.collections[query.task], query)
                cls.rows.append((session.sig, query, sp))
                sets.append(sp)
            cls.sets[id(session)] = sets
        cls.session_of = {id(q): id(s) for s in cls.hold for q in s.queries}

    def test_bound_never_exceeds_a_measured_query(self):
        for _, query, sp in self.rows:
            collection = self.collections[query.task]
            measured = run_query(self.collections, query, DEFAULT, set()).cycles
            bound = C.bound_of(query, C.workload(collection, query), len(sp),
                               sum(b for _, b in sp))
            self.assertLessEqual(bound, measured)

    def test_hit_fraction_grows_with_the_budget(self):
        fractions = []
        for budget in (2, 8, 32):
            pick = lambda sig, query, b=budget: C.frequency(
                self.sets[self.session_of[id(query)]], b)
            fractions.append(C.measure(self.collections, self.rows, pick)["hit_fraction"])
        self.assertGreaterEqual(fractions[1], fractions[0])
        self.assertGreaterEqual(fractions[2], fractions[1])

    def test_no_resident_pages_means_no_hits(self):
        row = C.measure(self.collections, self.rows, lambda sig, query: set())
        self.assertEqual(row["hit_fraction"], 0.0)

    def test_every_page_is_one_chunk_of_at_most_a_page(self):
        for _, query, sp in self.rows:
            collection = self.collections[query.task]
            total = sum(collection.shape.query_beats
                        + sum(collection.shape.beats(collection.lists[p][1])
                              for p in query.probes) for _ in (0,))
            self.assertEqual(sum(b for _, b in sp), total)
            self.assertTrue(all(0 < b <= R.PAGE for _, b in sp))


if __name__ == "__main__":
    unittest.main()