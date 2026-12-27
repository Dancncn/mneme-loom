import copy
import itertools
import random
import tempfile
from pathlib import Path
import unittest

from bench import certify, verify
from model import scan_bounds as B
from bench.report import expected_counts
from model import verifier as V
from model.engine import Plan, run, run_query
from model.retrieval import Shape, corpus, trace

SMALL = (Shape(16, 200, 8, 3, 5), Shape(128, 90, 8, 2, 4), Shape(256, 60, 6, 2, 16))
GUARD = (40, 2)
HARDWARE = V.digest("test RTL")
REPLAY = V.replay_evidence([105], [105], HARDWARE)
GRAPH = [{"op": "dot", "m": 64, "n": 100, "broadcast": True}, {"op": "top", "n": 100, "k": 10}]


def issue(replay=REPLAY, broken=None):
    return V.certify(4, 1, 1, expected_counts, copy.deepcopy(replay), broken)


class Bounds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.collections, base = corpus(SMALL, 5)
        cls.queries, _ = trace(cls.collections, 40, 6, base, mix=(1, 1, 1))

    def test_v1_v0_engine_bound_is_tight(self):
        # make bench checks the same formula against RTL at all 108 points.
        points = list(itertools.product((4, 8, 12), (*range(1, 17), 32, 64), (0, 1)))
        self.assertEqual(len(points), 108)
        for latency, uses, resident in points:
            self.assertEqual(V.v0_bound(latency, uses, resident),
                             expected_counts(latency, uses, resident)["cycles"])

    def test_v2_lower_bound_never_exceeds_the_best_plan(self):
        rng = random.Random(1)
        for q in self.queries:
            c = self.collections[q.task]
            lists = [c.lists[p][:2] for p in q.probes]
            pages = sorted({p for base, n in lists for p, _ in B._pages(base, c.shape.beats(n))})
            resident = set(rng.sample(pages, rng.randint(0, len(pages))))
            latency, interval, gap = rng.randint(1, 130), rng.randint(1, 5), rng.randint(0, 4)
            args = (c.shape, q.address, c.centroid_base, lists)
            best = min(run(*args, plan, resident, latency, interval, gap).cycles
                       for plan in B.PLAN_SPACE)
            self.assertLessEqual(
                B.lower_bound(*args, resident, latency, interval, gap), best)

    def test_upper_bound_matches_brute_force(self):
        for c in self.collections:
            real = [(base, n) for base, n, _ in c.lists if n]
            for plan in (Plan(4, 16), Plan(8, 8, 64, 1), Plan(2, 4), Plan(8, 8, 16)):
                brute = max(run(c.shape, address, c.centroid_base, lists, plan, (), *GUARD).cycles
                            for lists in itertools.permutations(real, c.shape.nprobe)
                            for address in range(16))
                self.assertEqual(B.upper_bound(c, plan, GUARD, B.worst_cases(c))[0], brute)

    def test_v5_search_finds_a_bound_that_is_one_cycle_too_small(self):
        c, plan = self.collections[1], Plan(4, 16)
        bound = B.upper_bound(c, plan, GUARD, B.worst_cases(c))[0]
        self.assertIsNone(B.counterexample(c, plan, GUARD, bound, 3000, 1))
        self.assertIsNotNone(B.counterexample(c, plan, GUARD, bound - 1, 3000, 1))

    def test_placement_bound_holds_for_random_placements(self):
        rng = random.Random(3)
        for task, c in enumerate(self.collections):
            queries = [copy.copy(q) for q in self.queries if q.task == task]
            for q in queries:
                q.latency, q.interval = 50, 3
            pages = sorted({p for q in queries for p in run_query(
                self.collections, q, Plan(4, 16), ()).visits})
            for capacity in (0, 2, 6):
                low = B.placement_bound(c, queries, 50, 3, capacity)
                for _ in range(20):
                    chosen = set(rng.sample(pages, min(capacity, len(pages))))
                    cost = sum(run_query(self.collections, q, Plan(4, 16), chosen).cycles
                               for q in queries) / len(queries)
                    self.assertLessEqual(low, cost + 1e-6)

class Graphs(unittest.TestCase):
    def test_whitelist(self):
        self.assertEqual(V.classify([{"op": "reduce", "m": 64}])["class"], "C1")
        self.assertEqual(V.classify(GRAPH[:1])["class"], "C2")
        self.assertEqual(V.classify([{"op": "top", "n": 9, "k": 1}])["class"], "C3")
        self.assertEqual(V.closed_form_lb([{"op": "reduce", "m": 64}], fetch=8), 72)
        self.assertEqual(V.closed_form_lb([{"op": "top", "n": 2, "k": 1}], ports=4), 1)
        with self.assertRaises(V.Reject):
            V.comparisons_bound(4, 0)

    def test_v4_everything_else_is_rejected(self):
        for graph in ([], GRAPH, None, [None], [{}], [{"op": "dot", "broadcast": True}],
                      [{"op": "reduce", "m": True}], [{"op": "top", "k": 1}],
                      [{"op": "reduce", "m": 3, "extra": True}], [{"op": "conv", "m": 3}], [{"op": "top", "n": 9, "k": 2}],
                      [{"op": "dot", "m": 64, "n": 9}], GRAPH + GRAPH, GRAPH[::-1],
                      [{"op": "reduce", "m": 0}], [{"op": "reduce"}],
                      [GRAPH[0], {"op": "top", "n": 99, "k": 10}],
                      [GRAPH[0], {"op": "top", "n": 100, "k": 17}]):
            with self.assertRaises(V.Reject) as caught:
                V.classify(graph)
            self.assertEqual(caught.exception.code, "E100")

    def test_c3_bound_against_exhaustive_tournaments(self):
        def best(n, p):
            return 0 if n == 1 else 1 + min(best(n - k, p) for k in range(1, min(p, n // 2) + 1))
        for n, p in itertools.product(range(1, 14), range(1, 6)):
            self.assertEqual(V.comparisons_bound(n, p), best(n, p))


class Certificates(unittest.TestCase):
    def rejected(self, certificate, code, **options):
        args = {"latency": 4, "uses": 1, "deadline": 105, "hardware": HARDWARE}
        with self.assertRaises(V.Reject) as caught:
            V.admit(certificate, **{**args, **options})
        self.assertEqual(caught.exception.code, code)

    def test_runtime_uses_guard_and_only_upper_bound_for_deadline(self):
        self.assertEqual(V.admit(issue(), HARDWARE, latency=1, uses=1, deadline=105), 1)
        for change in ({"latency": 5}, {"latency": 0}, {"uses": 2}, {"lanes": 2},
                       {"clock_mhz": 400}, {"request_stalls": 1}, {"response_gaps": 1},
                       {"deadline": 104}):
            self.rejected(issue(), "E200", **change)
        self.rejected(issue(broken={"cycles": 106}), "E200", realtime=False)
        self.assertEqual(verify.search(4, 1, 1, 104)["cycles"], 105)

    def test_v6_hardware_change_revokes_every_certificate(self):
        self.rejected(issue(), "E200", hardware=V.digest("changed"))
        replay = {**REPLAY, "rtl_hash": V.digest([106])}
        self.assertEqual(issue(replay)["verdict"], V.UNSAFE)
        self.rejected(issue(replay), "E200")
        self.rejected(issue({**REPLAY, "match": False}), "E200")
        with self.assertRaisesRegex(V.Reject, "E200"):
            verify.check_set([issue()], {(4, 1, 1): {"cycles": 105}}, replay)

    def test_missing_or_altered_fields_are_refused(self):
        original = issue()
        for field in V.FIELDS:
            certificate = issue()
            del certificate[field]
            self.rejected(certificate, "E300")
        for field in ("witness", "bounds", "plan", "graph", "guard", "replay"):
            for key in original[field]:
                certificate = issue()
                del certificate[field][key]
                self.rejected(certificate, "E300")
        for path, value in ((("bounds", "ub_cycles"), 900), (("guard", "lanes"), 32),
                            (("plan", "depth"), 8), (("verdict",), V.WITHIN),
                            (("issued_at",), ""), (("verifier_version",), "0.1.0")):
            certificate = issue()
            target = certificate
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            self.rejected(certificate, "E300")
        c = issue()
        c["bounds"].update(ub_cycles=1, lb_cycles=1)
        c["evidence_hash"] = V.digest({k: v for k, v in c.items() if k != "evidence_hash"})
        self.rejected(c, "E300")

    def test_scan_experiments_are_separate_and_bound_to_layout(self):
        collections, _ = corpus(SMALL[:1], 5)
        key = 0, 0, Plan(4, 16)
        def scan(lb):
            return certify._issue(collections, key, 1000, lb, REPLAY)
        for bound, verdict in ((1000, V.OPTIMAL), (980, V.WITHIN), (979, V.UNPROVEN)):
            c = scan(bound)
            self.assertEqual(c["verdict"], verdict)
            self.rejected(c, "E300")
        V.validate(c, certify.SCHEMA, HARDWARE, realtime=False)
        with self.assertRaisesRegex(V.Reject, "E200"):
            V.validate(c, certify.SCHEMA, HARDWARE)
        with self.assertRaisesRegex(V.Reject, "E200"):
            scan(1001)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scan.json"
            records = {key: scan(1000)}
            certify.write(records, path)
            self.assertEqual(certify.load(path, collections, records, HARDWARE), records)
            altered = copy.deepcopy(collections)
            altered[0].lists.reverse()
            with self.assertRaisesRegex(V.Reject, "E200"):
                certify.load(path, altered, records, HARDWARE)
            with self.assertRaisesRegex(V.Reject, "E200"):
                certify.load(path, collections, records, V.digest("changed"))
            certify.write({key: scan(980)}, path)
            with self.assertRaisesRegex(V.Reject, "E200"):
                certify.load(path, collections, records, HARDWARE)


if __name__ == "__main__":
    unittest.main()
