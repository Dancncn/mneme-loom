import unittest

from bench.policy import (KNEE_CANDIDATES, decide_rule, decide_table, decide_threshold,
                          fit_rule, fit_table, fit_threshold, monotone, total)
from model.holdout import CASES
from model.plans import LATENCIES, USES


class PolicyTest(unittest.TestCase):
    def test_training_grid_is_monotone(self):
        # With two monotone paths every decision set is a suffix threshold in N,
        # so a table cannot encode anything a threshold lacks.
        self.assertTrue(monotone())

    def test_rule_knee_sits_between_training_points(self):
        knee, high, low = fit_rule(0)
        self.assertIn(knee, KNEE_CANDIDATES)
        self.assertLess(knee, LATENCIES[-1])
        self.assertGreater(high, 0)
        self.assertGreater(low, 0)

    def test_thresholds_are_within_the_training_range(self):
        self.assertLessEqual(max(USES) + 1, max(fit_threshold(0), fit_threshold(1)))
        for threshold in fit_table(0).values():
            self.assertGreaterEqual(threshold, 1)

    def test_holdout_overhead_of_the_shipped_table(self):
        # The table pays storage and still loses to an eight-bit threshold on the
        # holdout grid; the rule is the cheapest form that reaches the threshold.
        grid = tuple(CASES)
        threshold = total(grid, decide_threshold(fit_threshold(0)), 0)
        table = total(grid, decide_table(fit_table(0), LATENCIES), 0)
        rule = total(grid, decide_rule(*fit_rule(0)), 0)
        self.assertGreater(table, threshold)
        self.assertLessEqual(rule, threshold)


if __name__ == "__main__":
    unittest.main()