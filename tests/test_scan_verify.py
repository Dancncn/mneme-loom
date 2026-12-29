"""The v2 channel engine must be certifiable, not only measurable."""

import unittest

from model import verifier as V

HW = "sha256:" + "b" * 64
SIM = "sha256:" + "a" * 64
REPLAY = {"match": True, "sim_hash": SIM, "rtl_hash": SIM, "hardware": HW}

LANES = 64


def replay(**over):
    return {**REPLAY, **over}


class Bound(unittest.TestCase):
    def test_bound_matches_the_rtl_latency(self):
        # tb/tb_scan_channels.sv measures 10 cycles for N=2 and 12 for N=8,
        # with 8 vectors per channel and 64 lanes.
        vecs = 8
        for channels, expected in ((2, 10), (8, 12)):
            self.assertEqual(
                V.scan_bound(LANES, channels * vecs, channels, LANES), expected)

    def test_bound_scales_with_channels(self):
        n = 4096
        self.assertLess(V.scan_bound(LANES, n, 32, LANES),
                        V.scan_bound(LANES, n, 8, LANES))


class Shape(unittest.TestCase):
    def test_scan_is_in_the_whitelist(self):
        info = V.classify([{"op": "scan", "m": 64, "n": 512,
                            "channels": 8, "width": 64}])
        self.assertEqual(info["class"], "C4")
        self.assertEqual(info["C"], 8)

    def test_malformed_scans_are_rejected(self):
        for graph in (
            [{"op": "scan", "m": 64, "n": 512, "channels": 8}],
            [{"op": "scan", "m": 64, "n": 512, "channels": 0, "width": 64}],
            [{"op": "scan", "m": 0, "n": 512, "channels": 8, "width": 64}],
            [{"op": "scan", "m": 64, "n": 512, "channels": 8, "width": 64},
             {"op": "reduce", "m": 4}],
        ):
            with self.assertRaises(V.Reject) as caught:
                V.classify(graph)
            self.assertEqual(caught.exception.code, "E100")


class Certificate(unittest.TestCase):
    def record(self, **over):
        args = {"m": 64, "n": 512, "channels": 8, "width": 64}
        args.update(over)
        return V.certify_scan(args["m"], args["n"], args["channels"],
                              args["width"], replay())

    def test_roundtrip_admits_a_sufficient_deadline(self):
        record = self.record()
        self.assertEqual(record["verdict"], V.OPTIMAL)
        self.assertTrue(V.admit_scan(record, HW, m=64, n=512, channels=8,
                                     width=64, deadline=record["bounds"]["ub_cycles"]))

    def test_short_deadline_is_refused(self):
        record = self.record()
        with self.assertRaises(V.Reject) as caught:
            V.admit_scan(record, HW, m=64, n=512, channels=8, width=64,
                         deadline=record["bounds"]["ub_cycles"] - 1)
        self.assertEqual(caught.exception.code, "E200")

    def test_a_different_shape_is_refused(self):
        record = self.record()
        with self.assertRaises(V.Reject) as caught:
            V.admit_scan(record, HW, m=64, n=512, channels=16, width=64,
                         deadline=10_000)
        self.assertEqual(caught.exception.code, "E300")

    def test_a_broken_witness_is_unsafe(self):
        record = self.record()
        broken = V.issue(V.SCHEMA, record["graph"], record["plan"],
                         record["guard"], record["bounds"]["ub_cycles"],
                         record["bounds"]["lb_cycles"], record["witness"],
                         replay(), {"method": "exhaustive", "upper": 1})
        self.assertEqual(broken["verdict"], V.UNSAFE)
        with self.assertRaises(V.Reject) as caught:
            V.validate(broken, V.SCHEMA, HW, True)
        self.assertEqual(caught.exception.code, "E200")

    def test_channel_count_changes_the_fingerprint(self):
        self.assertNotEqual(V.digest(self.record()),
                            V.digest(self.record(channels=16)))


if __name__ == "__main__":
    unittest.main()
