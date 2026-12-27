"""Experimental scan bounds. These records are deliberately outside verifier/v1."""

import json
from multiprocessing import Pool

from model import scan_bounds as B
from model import verifier as V
from model.encoding import GUARD
from model.engine import Plan
from model.scheduler import SHAPES

SCHEMA = "mneme.scan-experiment/v1"
SAMPLES = 100_000
_state = {}


def _prepare(collections):
    # In particular, never silently use the default synthetic corpus for a
    # caller-supplied layout. The workers need descriptors, not vector contents.
    _state["collections"] = collections
    _state["cases"] = {}


def _bound(job):
    task, level, plan = job
    collection = _state["collections"][task]
    if task not in _state["cases"]:
        _state["cases"][task] = B.worst_cases(collection)
    return job, B.upper_bound(collection, plan, GUARD[level], _state["cases"][task])[0]


def _search(job):
    task, level, plan, bound, samples, seed = job
    return (task, level, plan), B.counterexample(
        _state["collections"][task], plan, GUARD[level], bound, samples, seed)


def fields(task, collection, level, plan):
    s = collection.shape
    if (type(task) is not int or not 0 <= task < 8 or type(level) is not int
            or not 0 <= level < 3 or plan not in SHAPES or not 1 <= s.k <= 16
            or not 1 <= s.nprobe <= min(8, s.lists) or len(collection.lists) != s.lists
            or sum(n for _, n, _ in collection.lists) != s.vectors):
        raise V.Reject("E100", "unsupported scan configuration")
    info = {"class": "IVF_SCAN_TOPK", "collection": task, "M": s.dim, "N": s.vectors,
            "K": s.k, "nprobe": s.nprobe, "lists": s.lists, "dtype": "int8",
            "layout": V.digest([collection.centroid_base, collection.lists])}
    limits = {"first_beat_latency": {"min": 1, "max": GUARD[level][0]},
              "beat_interval": {"min": 1, "max": GUARD[level][1]}, "lanes": plan.lanes,
              "service_class": level, "burst_gap": 2, "request_stalls": 0, "result_stalls": 0}
    witness = {"method": "minimax", "expression": "min_plan max_probe_order,query_split cycles",
               "derivation": "docs/verifier.md"}
    return info, plan._asdict(), limits, witness


def _issue(collections, key, ub, lb, replay, broken=None):
    task, level, plan = key
    info, config, guard, witness = fields(task, collections[task], level, plan)
    return V.issue(SCHEMA, info, config, guard, ub, lb, witness, replay, broken)


def certify_all(collections, replays, samples=SAMPLES) -> dict:
    """Compute guard-wide costs from the actual descriptors for each candidate."""
    from model.retrieval import Collection
    descriptors = [Collection(c.shape, c.centroid_base, lists=c.lists) for c in collections]
    minimal = [p for p in B.PLAN_SPACE if p.lanes == 64 and not p.grouped]
    plans = list(dict.fromkeys([*minimal, *SHAPES]))
    keys = [(t, level) for t in range(len(collections)) for level in range(3)]
    if (samples < SAMPLES or set(replays) != {(*k, p) for k in keys for p in SHAPES}
            or any(not V.replay_ok(r) for r in replays.values())):
        raise V.Reject("E200", "incomplete search or replay mismatch, revoke the scan table")
    with Pool(initializer=_prepare, initargs=(descriptors,)) as pool:
        upper = dict(pool.imap_unordered(_bound, [(*k, p) for k in keys for p in plans]))
        pieces = 10
        jobs = [(*k, p, upper[(*k, p)], samples // pieces + int(piece < samples % pieces), piece)
                for k in keys for p in SHAPES for piece in range(pieces)]
        broken = {}
        for key, found in pool.imap_unordered(_search, jobs):
            broken[key] = broken.get(key) or found
    out = {}
    for task, level in keys:
        best = min(upper[task, level, p] for p in minimal)
        for plan in SHAPES:
            key = task, level, plan
            out[key] = _issue(collections, key, upper[key], best, replays[key], broken[key])
    return out


def write(certificates: dict, path) -> None:
    rows = [{"collection": t, "service_class": level, "certificate": c}
            for (t, level, _), c in certificates.items()]
    path.write_text(json.dumps(rows, indent=1) + "\n", encoding="ascii")


def load(path, collections, trusted, hardware):
    """Check the complete disk image against the current offline run before packing it.

    `trusted` is the in-memory output of this run's bound search and RTL replay.
    Do not silently fall back on a partial, stale or corrupt image.
    """
    approved = {}
    try:
        rows = json.loads(path.read_text(encoding="ascii"))
        for row in rows:
            if set(row) != {"collection", "service_class", "certificate"}:
                raise ValueError("invalid scan row")
            c = row["certificate"]
            V.validate(c, SCHEMA, hardware, realtime=False)
            t, level, p = row["collection"], row["service_class"], Plan(**c["plan"])
            key = t, level, p
            info = fields(t, collections[t], level, p)
            actual = tuple(c[k] for k in ("graph", "plan", "guard", "witness"))
            if (key in approved or key not in trusted or c != trusted[key]
                    or V.digest(actual) != V.digest(info) or c["bounds"]["ub_cycles"] > 65535):
                raise V.Reject("E200", "wrong layout, bound, guard or replay, revoke scan table")
            approved[key] = c
        if set(approved) != set(trusted):
            raise ValueError("incomplete scan table")
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise V.Reject("E300", f"malformed scan image: {exc}") from exc
    return {key: c for key, c in approved.items() if c["verdict"] in (V.OPTIMAL, V.WITHIN)}
