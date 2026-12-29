"""Pin the channel model to the numbers quoted in docs/channels-v2.md."""

import unittest

from bench import channels as C


class Latency(unittest.TestCase):
    def test_documented_single_user_points(self):
        # Section 5.1: 290 entries, W = 8.
        for n, cycles in ((8, 294), (16, 150), (32, 79)):
            self.assertEqual(C.latency_cycles(290 * 64, n, 8), cycles)

    def test_documented_4k_points(self):
        # Section 5.2: 4,096 entries.
        for n, cycles in ((8, 4100), (32, 1030), (128, 264)):
            self.assertEqual(C.latency_cycles(4096 * 64, n, 8), cycles)

    def test_documented_large_points(self):
        # Section 5.3: 123,158 entries.
        self.assertEqual(C.latency_cycles(123158 * 64, 8, 8), 123162)
        self.assertEqual(C.latency_cycles(123158 * 64, 32, 32), 7704)

    def test_equal_aggregate_bandwidth_gives_equal_latency(self):
        # N*W is what sets the streaming term, up to the merge stages.
        a = C.latency_cycles(4096 * 64, 32, 8)
        b = C.latency_cycles(4096 * 64, 8, 32)
        self.assertLessEqual(abs(a - b), 3)


class Cost(unittest.TestCase):
    def test_documented_energy(self):
        energy_uj = C.energy_joules(4096 * 64, 32, 8) * 1e6
        self.assertAlmostEqual(energy_uj, 0.58, delta=0.02)

    def test_pins_and_pin_bytes(self):
        self.assertEqual(C.pins(32, 8), 2048)
        self.assertEqual(C.pins(8, 8), 512)
        self.assertEqual(C.pin_bytes(32), 1280)
        self.assertEqual(C.pin_bytes(8), 320)

    def test_pin_traffic_is_far_below_corpus(self):
        size = 4096 * 64
        self.assertGreaterEqual(size / C.pin_bytes(32), 100)


class Verdict(unittest.TestCase):
    def test_exists_window_matches_the_document(self):
        table = list(C.rows())
        small = [r for r in table if r["entries"] == 290 and r["exists"]]
        mid = [r for r in table if r["entries"] == 4096 and r["exists"]]
        self.assertTrue(small, "290 entries should have a viable configuration")
        self.assertTrue(mid, "4,096 entries should have a viable configuration")

    def test_large_libraries_fail_on_residency(self):
        # 7.9 MB needs ~246 channels of 32 KiB, far outside the sweep.
        table = [r for r in C.rows() if r["entries"] == 123158]
        self.assertTrue(all(r["resident"] == 0 for r in table))
        self.assertFalse(any(r["exists"] for r in table))

    def test_residency_threshold(self):
        self.assertTrue(C.resident(32 * 1024 * 8, 8))
        self.assertFalse(C.resident(32 * 1024 * 8 + 1, 8))
        self.assertFalse(C.resident(123158 * 64, 128))

    def test_macro_and_flip_flop_area_match_the_document(self):
        # 256 KB resident over 8 channels, as in section 7 of the document.
        per = 32 * 1024
        ff = C.area_mm2(8, 8, per, C.A_BIT)
        macro = C.area_mm2(8, 8, per, C.A_BIT_MACRO)
        self.assertAlmostEqual(ff, 62.9, delta=1.0)
        self.assertAlmostEqual(macro, 4.2, delta=0.3)
        self.assertGreater(ff / macro, 10)


if __name__ == "__main__":
    unittest.main()
