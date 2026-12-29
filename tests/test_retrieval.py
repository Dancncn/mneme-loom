import random
import unittest

from bench.simulate import TABLE, THRESHOLD, Setup, boot_image, memory_image, predict, select
from model.encoding import GUARD, Session, bucket_of, decode, plan_word, service_class
from model.engine import Device, Plan, run_query
from model.retrieval import BEAT, SHAPES, Query, Shape, corpus, exhaustive, search, top, trace
from model.scheduler import encode_table, load_cycles


class Retrieval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shapes = (Shape(16, 150, 8, 2, 5), Shape(256, 40, 4, 4, 5))
        cls.collections, cls.base = corpus(cls.shapes, 9)

    def test_ties_prefer_the_smaller_id(self):
        self.assertEqual(top([(3, 5), (1, 5), (2, 9)], 2), [(2, 9), (1, 5)])

    def test_probing_every_list_equals_exhaustive_search(self):
        queries, _ = trace(self.collections, 20, 1, self.base, mix=(0, 1))
        for q in queries:
            self.assertEqual(q.result, exhaustive(self.collections[1], q.raw))

    def test_every_vector_is_stored_once(self):
        for c in self.collections:
            self.assertEqual(sum(n for _, n, _ in c.lists), c.shape.vectors)
            self.assertEqual([first for _, _, first in c.lists],
                             [sum(n for _, n, _ in c.lists[:i]) for i in range(c.shape.lists)])

    def test_generation_is_reproducible(self):
        again, base = corpus(self.shapes, 9)
        self.assertEqual((again, base), (self.collections, self.base))

    def test_memory_image_round_trip(self):
        c = self.collections[0]
        lines = memory_image([c], [])
        self.assertTrue(all(len(x) == 2 * BEAT for x in lines if x[0] != "@"))
        first = bytes.fromhex(lines[1])[::-1][:16]
        self.assertEqual([x - 256 if x > 127 else x for x in first], c.centroids[0])

    def test_shapes_fit_the_descriptor_fields(self):
        self.assertLessEqual(sum(s.lists for s in SHAPES), 512)
        collections, _ = corpus(SHAPES[:1])
        self.assertEqual(boot_image(collections, Setup())[-1], 0)

    def test_default_policy_is_simple_threshold(self):
        setup = Setup()
        self.assertEqual(setup.policy, THRESHOLD)
        session = Session(0, [Query(0, [], 24, 1, 0)] * 8)
        with_pages = Setup(policy=THRESHOLD, pages=12, threshold=4)
        below = Setup(policy=THRESHOLD, pages=12, threshold=20)
        self.assertEqual(select(with_pages, session, None)[0][1], 12)
        self.assertEqual(select(below, session, None)[0][1], 0)


class BackgroundLoading(unittest.TestCase):
    def device(self, background, gap):
        collections, base = corpus((Shape(64, 2000, 8, 2, 5),), 3)
        first = collections[0].centroid_base // 16
        device = Device(collections, {0: list(range(first + 40, first + 60))},
                        background=background)
        device.command_end = 5000
        device.session(0, Plan(4, 16), 28, 30, 2, 0)
        queries, _ = trace(collections, 2, 1, base, mix=(1,), service=((30, 2),) * 2)
        opened = device.command_end
        bell, fire = device.query(queries[0], gap)[:2]
        return device, fire - bell, queries[1], opened

    def test_a_query_waits_for_at_most_two_pages(self):
        eager, eager_wait, _, _ = self.device(False, 100)
        lazy, wait, following, _ = self.device(True, 100)
        self.assertGreater(eager_wait, 400)
        self.assertLess(wait, 2 * (16 * 2 + 2) + 40)
        self.assertEqual(len(eager.tags), 20)
        self.assertTrue(lazy.pending)
        lazy.query(following, 5000)                  # Loading resumes in the next gap.
        self.assertFalse(lazy.pending)
        self.assertEqual(set(lazy.tags.values()), set(eager.tags.values()))

    def test_a_long_gap_hides_the_whole_load(self):
        for background in (False, True):
            device, wait, _, _ = self.device(background, 5000)
            self.assertEqual((wait, len(device.tags)), (16, 20))


class Formats(unittest.TestCase):
    def test_plan_word_round_trip(self):
        for plan in (Plan(1, 2), Plan(8, 8, 16, 1), Plan(4, 16, 32)):
            self.assertEqual(decode(plan_word(plan, 21, True, 999)), (plan, 21, True, 999))

    def test_unknown_latency_uses_the_baseline_row(self):
        self.assertEqual([service_class(x) for x in (None, 40, 41, 73, 113)], [3, 0, 1, 2, 3])
        self.assertEqual(GUARD[3], (0, 0))
        words = encode_table({(0, 0, 0): (4, Plan(8, 8))}, {(0, 0, 0): 77})
        self.assertEqual(decode(words[0]), (Plan(8, 8), 4, True, 77))
        self.assertEqual(decode(words[3 << 3]), (Plan(4, 16), 0, False, 0))

    def test_buckets(self):
        self.assertEqual([bucket_of(n) for n in (0, 1, 2, 3, 4, 127, 128, 255)],
                         [0, 0, 1, 1, 2, 6, 7, 7])

    def test_guard_fields_cannot_spill_into_adjacent_bits(self):
        for limit in ((256, 1), (40, 16), (-1, 0)):
            with self.assertRaises(ValueError):
                boot_image([], Setup(guard=(limit,) * 4))
        with self.assertRaises(ValueError):
            plan_word(Plan(8, 16))

    def test_unwritten_or_invalid_rows_use_uncertified_baseline(self):
        expected = (Plan(4, 16), 0, False, 0)
        for word in (0x8000, 0xc00, 0x360, 0x1f, 0x80):
            self.assertEqual(decode(word | 0x10002000), expected)
        session = Session(0, [Query(0, [], 24, 1, 0)])
        self.assertEqual(select(Setup(TABLE, table={}), session, None), (expected, 1))


class Engine(unittest.TestCase):
    def test_short_boot_waits_for_counter_sweep(self):
        collections, base = corpus((Shape(64, 8, 4, 1, 1),))
        queries, _ = trace(collections, 1, 5, base, mix=(1,))
        rows, _ = predict(collections, [Session(0, queries)], Setup(),
                          first={"bell": 1995, "pop": 2004})
        self.assertEqual(rows[0]["fire"], 4 + 2048)

    def test_residency_never_slows_a_query(self):
        rng = random.Random(2)
        collections, base = corpus((Shape(64, 300, 8, 3, 8),), 4)
        queries, _ = trace(collections, 60, 3, base, mix=(1,))
        for q in queries:
            empty = run_query(collections, q, Plan(4, 16), ())
            pages = set(rng.sample(sorted(set(empty.visits)), 4))
            self.assertLessEqual(run_query(collections, q, Plan(4, 16), pages).cycles,
                                 empty.cycles)

    def test_loading_nothing_is_free(self):
        self.assertEqual(load_cycles(0, 96, 4), 0)
        self.assertGreater(load_cycles(2, 24, 1), load_cycles(1, 24, 1))


if __name__ == "__main__":
    unittest.main()
