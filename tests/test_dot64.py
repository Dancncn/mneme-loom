import unittest

from model.dot64 import dot64, vectors


class Dot64Test(unittest.TestCase):
    def test_directed_sums(self):
        expected = {
            "zero": 0,
            "mixed": 656,
            "min_min": 1_048_576,
            "min_max": -1_040_384,
            "max_max": 1_032_256,
            "cancel": 0,
            "first_only": -128,
            "last_only": -16_256,
        }
        actual = {name: dot64(a, b) for name, a, b in vectors() if name in expected}
        self.assertEqual(actual, expected)

    def test_invalid_inputs(self):
        valid = [0] * 64
        for bad in ([0] * 63, [0] * 65, [-129] * 64, [128] * 64):
            with self.assertRaises(ValueError):
                dot64(bad, valid)
            with self.assertRaises(ValueError):
                dot64(valid, bad)
        for value in (True, 1.5):
            with self.assertRaises(TypeError):
                dot64([value] * 64, valid)
