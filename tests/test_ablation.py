import unittest
from collections import defaultdict
from itertools import product

from bench.ablation import page_setups
from bench.simulate import TABLE
from model import scheduler as S
from model.encoding import Session, decode, table_index
from model.retrieval import SERVICE, Query


class PageAblation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Two pages save 50 or 2 cycles per query, depending on the signature.
        # Longer sessions or cheaper memory can pay for the initial load.
        cls.pages = {0: [5, 6], 1: [7, 8]}
        cls.averages = {
            (sig, level, n, S.DEFAULT): 100 - (saving if n else 0)
            for sig, saving in enumerate((50, 2))
            for level in range(len(SERVICE)) for n in S.PAGES
        }
        train = []
        for sig, length, level in ((0, 128, 0), (1, 1, 0), (1, 2, 1), (1, 3, 2)):
            q = Query(0, [], *SERVICE[level], idle=0)
            train.append(Session(sig, [q] * length))
        cls.setups = page_setups(cls.averages, train, cls.pages)

    def test_full_table_matches_single_plan_scheduler(self):
        allowed = {(0, level): [S.DEFAULT] for level in range(len(SERVICE))}
        expected = S.encode_table(S.fit_table(self.averages, allowed))
        self.assertEqual(self.setups["pages_full"].table, expected)

    def test_equal_lookup_and_only_page_count_can_vary(self):
        for setup in self.setups.values():
            self.assertEqual(setup.policy, TABLE)
            self.assertEqual(setup.templates, self.pages)
            self.assertFalse(setup.learn)
            self.assertEqual(len(setup.table), 512)
            for index, word in setup.table.items():
                plan, pages, certified, bound = decode(word)
                self.assertEqual((plan, certified, bound), (S.DEFAULT, False, 0))
                if ((index >> 3) & 3) == 3:
                    self.assertEqual(pages, 0)

    def test_hiding_one_input_keeps_the_other_two(self):
        for name, hidden in (("pages_no_signature", 0), ("pages_no_service", 1),
                             ("pages_no_length", 2)):
            table = self.setups[name].table
            for axis in range(3):
                groups = defaultdict(set)
                for key in product(self.pages, range(len(SERVICE)), range(len(S.BUCKET_USES))):
                    group = key[:axis] + key[axis + 1:]
                    groups[group].add(table[table_index(*key)])
                with self.subTest(variant=name, axis=axis):
                    self.assertEqual(any(len(g) > 1 for g in groups.values()), axis != hidden)

    def test_training_weights_count_sessions_once(self):
        # Bucket 1 models 2.5 queries. Two pages cost 62 cycles. Their savings
        # are 125 and 5 cycles, or 35 on average with the 1:3 session mix.
        index = table_index(0, 0, 1)
        self.assertEqual(decode(self.setups["pages_full"].table[index])[1], 2)
        self.assertEqual(decode(self.setups["pages_no_signature"].table[index])[1], 0)
