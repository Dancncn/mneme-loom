import csv
import tempfile
import unittest
from itertools import product
from pathlib import Path

from bench.activity import query_cycles
from bench.policy import (KNEE_CANDIDATES, compare, decide_best_path, decide_table,
                          decide_threshold, fit_table, fit_threshold, monotone)
from bench.report import expected_counts
from bench.selection import expected_path
from model.holdout import CASES
from model.plans import LATENCIES, USES, fit


class PolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Generate the same ROM as make plans, without depending on build outputs.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "measurements.csv"
            with path.open("w", encoding="ascii", newline="") as output:
                writer = csv.writer(output)
                writer.writerow(["latency", "uses", "resident", "cycles", "first_cycles"])
                for latency, n, mode in product(LATENCIES, USES, (0, 1)):
                    counts = expected_counts(latency, n, mode)
                    writer.writerow([latency, n, mode, counts["cycles"], counts["first_cycles"]])
            cls.plans = fit(path)
        cls.batch, cls.first = (compare(cls.plans, objective) for objective in (0, 1))

    def test_monotone_does_not_imply_one_global_threshold(self):
        self.assertTrue(monotone())
        self.assertEqual(fit_table(0), {4: 5, 8: 2, 12: 2})
        choose = decide_best_path(0)
        self.assertFalse(choose(2, 5))
        self.assertTrue(choose(3, 5))
        self.assertTrue(choose(2, 6))

    def test_threshold_representation_matches_rom(self):
        for objective in (0, 1):
            table = decide_table(fit_table(objective), LATENCIES)
            threshold = decide_threshold(fit_threshold(objective))
            for n, latency in [*product(USES, LATENCIES), *CASES]:
                for policy, decide in ((2, threshold), (3, table)):
                    self.assertEqual(decide(n, latency),
                                     expected_path(self.plans, policy, objective, n, latency))

    def test_first_result_tie_uses_batch_cycles(self):
        # At L=12, N=1 ties on both metrics. N=2 ties only on the first.
        table = decide_table(fit_table(1), LATENCIES)
        self.assertFalse(table(1, 12))
        self.assertTrue(table(2, 12))
        self.assertTrue(table(2, 11))
        self.assertFalse(decide_best_path(1)(2, 11))
        self.assertEqual(sum(table(n, latency) for n, latency in CASES), 36)
        self.assertEqual(self.first["oracle_primary"], 13920)
        row = self.first["fits"]["table"]
        self.assertEqual((row["primary"], row["lookup_cycles"], row["primary_with_lookup"]),
                         (13947, 120, 14067))

    def test_rule_knee_sits_between_training_points(self):
        knee, high, low = self.batch["knee_rule"]
        self.assertIn(knee, KNEE_CANDIDATES)
        self.assertLess(knee, LATENCIES[-1])
        self.assertGreater(high, 0)
        self.assertGreater(low, 0)

    def test_holdout_overhead_of_the_shipped_table(self):
        rows = self.batch["fits"]
        self.assertEqual(self.batch["oracle_primary"], 83814)
        self.assertEqual(rows["threshold"]["primary_with_lookup"], 83874)
        self.assertEqual(rows["rule"]["primary_with_lookup"], 83853)
        self.assertEqual(rows["table"]["primary"], 83925)
        self.assertEqual(rows["table"]["primary_with_lookup"], 84045)
        self.assertEqual(rows["table"]["gap_with_lookup"], 231)


class ActivityTest(unittest.TestCase):
    def test_session_setup_is_charged_once(self):
        events = [{"kind": "s", "bell": 100},
                  {"kind": "q", "bell": 120, "last": 160},
                  {"kind": "q", "bell": 170, "last": 200},
                  {"kind": "s", "bell": 220},
                  {"kind": "q", "bell": 240, "last": 300}]
        self.assertEqual(query_cycles(events), 60 + 30 + 80)


if __name__ == "__main__":
    unittest.main()
