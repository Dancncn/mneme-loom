import csv
import tempfile
import unittest
from itertools import product
from pathlib import Path

from model.holdout import CASES
from model.plans import LATENCIES, Plans, fit


class PlansTest(unittest.TestCase):
    def setUp(self):
        # Independent synthetic timings. Both modes start with equal cost.
        self.rows = {
            (latency, n, mode): (100 * n, 100)
            for latency, n, mode in product((4, 8, 12), [*range(1, 17), 32, 64], (0, 1))
        }

    def train(self, duplicate=False):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "training.csv"
            with path.open("w", encoding="ascii", newline="") as output:
                writer = csv.writer(output)
                writer.writerow(["latency", "uses", "resident", "cycles", "first_cycles"])
                for key, costs in self.rows.items():
                    writer.writerow((*key, *costs))
                if duplicate:
                    writer.writerow((4, 1, 0, 100, 100))
            return fit(path)

    def test_objectives_and_bit_positions(self):
        self.rows[4, 2, 1] = (190, 105)     # Batch wins, first loses.
        self.rows[8, 16, 1] = (1600, 95)   # Batch tie, first wins.
        self.rows[12, 3, 1] = (310, 94)    # Batch loses, first wins.
        plans = self.train()
        batch = (1 << 1) | (1 << 31)
        first = (1 << 31) | (1 << 34)
        self.assertEqual(plans.bits, batch | (first << 64))
        # At N>=2 the batch savings cancel, so first-result time breaks the tie.
        self.assertEqual((plans.rule_batch, plans.rule_first), (2, 3))

    def test_large_batches_train_only_the_rule(self):
        self.rows[4, 32, 1] = (3190, 100)
        self.rows[8, 64, 1] = (6400, 99)
        self.assertEqual(self.train(), Plans(32, 32, 0))

    def test_exact_ties_and_svh_format(self):
        self.assertEqual(
            self.train().as_svh(),
            "localparam logic [7:0] RULE_BATCH = 8'd0;\n"
            "localparam logic [7:0] RULE_FIRST = 8'd0;\n"
            "localparam logic [127:0] PLAN_BITS = 128'h00000000000000000000000000000000;\n",
        )

    def test_missing_and_duplicate_measurements(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.train(duplicate=True)
        del self.rows[12, 64, 1]
        with self.assertRaisesRegex(ValueError, "missing"):
            self.train()

    def test_holdout_uses_unseen_latencies(self):
        self.assertEqual(len(CASES), len(set(CASES)))
        self.assertTrue(set(LATENCIES).isdisjoint(latency for _, latency in CASES))
