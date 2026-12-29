"""Boundary cases for real-time admission and refused-query measurement."""

import unittest

from model.engine import Device, Plan, probe_range
from model.retrieval import Collection, Query, Shape


class ScanGuard(unittest.TestCase):
    def accepted(self, *, measured=(40, 1), guard=(40, 1), deadline=500, **options):
        collection = Collection(Shape(64, 8, 4, 1, 1))
        device = Device([collection], guard=(guard,) * 4)
        device.command_end = -1
        device.measured = measured
        params = dict(sig=1, plan=Plan(4, 16), pages=0, latency=24, interval=1,
                      idle=0, lookup=1, certified=True, bound=500, level=0)
        device.session(**{**params, **options})
        q = Query(0, [0] * 64, 24, 1, 0, 12)
        return device.query(q, idle=0, deadline=deadline)[-1] is not None

    def test_only_a_matching_table_plan_can_authorize_real_time(self):
        self.assertTrue(self.accepted())
        for invalid in (dict(sig=2), dict(sig=16), dict(lookup=0), dict(certified=False),
                        dict(bound=0), dict(bound=501), dict(deadline=65536), dict(level=4),
                        dict(pages=29), dict(plan=Plan(8, 16)), dict(plan=Plan(4, 16, 8))):
            with self.subTest(invalid=invalid):
                self.assertFalse(self.accepted(**invalid))
        self.assertTrue(self.accepted(deadline=None, sig=2, lookup=0))

    def test_both_measurements_and_limits_must_be_representable(self):
        maximum = 255, 15
        self.assertTrue(self.accepted(measured=maximum, guard=maximum))
        for measured in ((None, 1), (24, None), (0, 1), (24, 0), (256, 1), (24, 16)):
            with self.subTest(measured=measured):
                self.assertFalse(self.accepted(measured=measured, guard=maximum))
        for guard in ((0, 1), (40, 0), (256, 1), (40, 16), (39, 1)):
            with self.subTest(guard=guard):
                self.assertFalse(self.accepted(guard=guard))

    def test_probes_stay_inside_the_centroids_or_query_and_one_page(self):
        for dim, lists, centroid, address, expected in (
                (16, 8, 4, 30, (4, 2)),      # Short query, two centroid beats.
                (16, 12, 15, 40, (16, 2)),   # Skip a page's last beat.
                (64, 2, 15, 32, (32, 2)),    # Only the query contains a pair.
                (64, 2, 15, 47, (47, 1)),    # Neither range contains a pair.
                (16, 4, 7, 31, (31, 1))):
            c = Collection(Shape(dim, 16, lists, 1, 1), centroid)
            q = Query(0, [0] * dim, 20, 1, 0, address)
            self.assertEqual(probe_range(q, c), expected)

    def test_invalid_task_or_address_does_not_trigger_a_probe(self):
        for deadline in (None, 1000):      # Ordinary queries obey query_ok too.
            for task, address in ((1, 0), (0, (1 << 20) - 1), (9, 0)):
                device = Device([Collection(Shape(64, 8, 4, 1, 1))])
                device.command_end = -1
                q = Query(task, [0] * 64, 24, 1, 0, address)
                _, fire, _, _, cost = device.query(q, idle=0, deadline=deadline)
                self.assertIsNone(cost)
                self.assertEqual(device.idle_from, fire + 1)
                self.assertEqual(device.measured, (None, None))
