import unittest

from bench.dram import Costs, fit
from model import scheduler as S
from model.encoding import Session, table_index
from model.retrieval import Query


def record(sig, level, cycles, wait):
    return {"sig": sig, "class": level, "engine_cycles": cycles, "wait": wait}


class DramFitTest(unittest.TestCase):
    def runs(self, cells):
        """Every candidate costs 1000 cycles, except those listed in `cells`."""
        out = {}
        for n in S.PAGES:
            for plan in S.SHAPES:
                cost = cells.get((n, plan), {})
                out[n, plan] = [record(0, level, cost.get(level, 1000), 500 if n else 10)
                                for level in range(4) for _ in range(25)]
        return out

    def test_every_service_class_gets_its_own_row(self):
        slow = {(28, S.DEFAULT): {3: 100}}
        table, _ = fit(Costs(self.runs(slow)), [0], [Session(0, [Query(0, [], 0, 1, 0)] * 8)])
        self.assertEqual({k[1] for k in table}, {0, 1, 2, 3})
        self.assertEqual(table[0, 3, 6], (28, S.DEFAULT))
        self.assertEqual(table[0, 0, 6][0], 0)
        # Rows of class 3 reach the plan RAM, without a certified bound.
        word = S.encode_table(table)[table_index(0, 3, 6)]
        self.assertEqual((word & 31, word >> 13 & 1, word >> 16), (28, 0, 0))

    def test_sparse_cells_use_the_signature_mean(self):
        runs = {(0, S.DEFAULT): [record(0, 0, 100, 10)] * 30 + [record(0, 2, 900, 10)] * 2}
        wait, query = Costs(runs).of((0, S.DEFAULT), 0, 2)
        self.assertEqual(wait, 10)
        self.assertAlmostEqual(query, (30 * 100 + 2 * 900) / 32)

    def test_loading_cost_decides_the_threshold(self):
        better = {(28, S.DEFAULT): dict.fromkeys(range(4), 900)}
        sessions = [Session(0, [Query(0, [], 0, 1, 0)] * n) for n in (1, 2, 4, 5, 8, 16)]
        _, threshold = fit(Costs(self.runs(better)), [0], sessions)
        self.assertEqual(threshold, 5)       # Loading costs 490 more, a query saves 100.


if __name__ == "__main__":
    unittest.main()
