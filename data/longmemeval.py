"""Turn LongMemEval into engine workloads. Needs numpy and the output of data/embed.py.

    python data/longmemeval.py CACHE_DIR

One benchmark history is treated as one user. Sessions are sorted by date. The first
60% become the stored memory, the next 20% supply training queries and the last 20%
supply holdout queries, so a query never looks up its own or a later session. Every
user turn is one query. Benchmark questions only measure retrieval quality, over the
complete history. Pickles stay in CACHE_DIR/workloads and hold numbers, not text.
"""

import json
import pickle
import random
import sys
from array import array
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from model.encoding import Session
from model.retrieval import Collection, Query, Shape, search

DIM, K = 256, 10
USERS, GROUPS = 8, 10                  # The engine holds eight collections.
LOADS = (0, 30, 60)                    # Other masters, percent of peak bandwidth.
PROBES = (2, 4, 8)
TARGET = 0.95                          # recall@10 against a full scan, on training queries.


def shorten(v, dim=DIM):
    v = v[:, :dim].astype(np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def to_int8(v):
    return np.clip(np.rint(v * v.shape[1] ** 0.5 * 40), -128, 127).astype(np.int8)


def to_raw(v):
    return np.clip(np.rint(v * v.shape[1] ** 0.5 * 40 * 90), -32768, 32767).astype(np.int32)


def encode(raw):
    return np.clip((raw * 181 + 8192) >> 14, -128, 127)


def best(scores, k):
    """Row-wise top k, ties to the smaller index, like the hardware sorter."""
    return np.argsort(-scores, axis=1, kind="stable")[:, :k]


def cluster(codes, lists, seed, rounds=15):
    """Spherical k-means. Final lists use the INT8 centroids the engine compares."""
    rng = np.random.default_rng(seed)
    x = codes.astype(np.float32)
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    centres = x[rng.choice(len(x), lists, replace=False)]
    for _ in range(rounds):
        owner = np.argmax(x @ centres.T, axis=1)
        for i in range(lists):
            members = x[owner == i]
            centre = members.sum(0) if len(members) else x[rng.integers(len(x))]
            centres[i] = centre / np.linalg.norm(centre)
    centres = to_int8(centres)
    return centres, np.argmax(codes.astype(np.int32) @ centres.T.astype(np.int32), axis=1)


class Index:
    def __init__(self, codes, lists, seed):
        self.centres, owner = cluster(codes, lists, seed)
        self.order = np.argsort(owner, kind="stable")      # Vector id to source row.
        self.codes = codes[self.order].astype(np.int32)
        self.counts = np.bincount(owner, minlength=lists)
        self.first = np.concatenate(([0], np.cumsum(self.counts)[:-1]))

    def search(self, raw, nprobe, k=K):
        q = encode(raw)
        probes = best(q @ self.centres.T.astype(np.int32), nprobe)
        out = []
        for one, chosen in zip(q, probes):
            ids = np.concatenate([np.arange(self.first[p], self.first[p] + self.counts[p])
                                  for p in chosen])
            scores = self.codes[ids] @ one
            rank = np.lexsort((ids, -scores))[:k]
            out.append(list(zip(ids[rank].tolist(), scores[rank].tolist())))
        return probes, out

    def recall(self, raw, nprobe, k=K):
        full = best(encode(raw) @ self.codes.T, k)
        found = self.search(raw, nprobe, k)[1]
        return [len({i for i, _ in f} & set(t.tolist())) / len(t) for f, t in zip(found, full)]

    def collection(self, nprobe, base):
        shape = Shape(DIM, len(self.codes), len(self.counts), nprobe, K)
        c = Collection(shape, base, [array("b", v.tobytes()) for v in self.centres])
        c.vectors = [array("b", v.tobytes()) for v in self.codes.astype(np.int8)]
        base += shape.beats(shape.lists)
        for count, first in zip(self.counts.tolist(), self.first.tolist()):
            c.lists.append((base, count, first))
            base += shape.beats(count)
        return c, base


def load(cache):
    data = json.loads((cache / "longmemeval/longmemeval_s_cleaned.json").read_text("utf-8"))
    documents, queries, users = {}, {}, []
    for item in data:                  # Same numbering as data/embed.py.
        question = queries.setdefault(item["question"], len(queries))
        sessions = []
        for date, session in zip(item["haystack_dates"], item["haystack_sessions"]):
            turns = []
            for t in session:
                d = documents.setdefault(f"{t['role']}: {t['content']}", len(documents))
                q = (queries.setdefault(t["content"], len(queries))
                     if t["role"] == "user" else None)
                turns.append((d, q, bool(t.get("has_answer"))))
            sessions.append((date, turns))
        sessions.sort(key=lambda s: s[0])
        users.append({"question": question, "sessions": [t for _, t in sessions if t],
                      "abstain": item["question_id"].endswith("_abs")})
    return users, len(documents), len(queries)


def quality(users, documents, queries) -> list:
    """Share of labelled evidence turns among the ten best, over whole histories."""
    rows = {}
    for n, u in enumerate(users):
        turns = [t for s in u["sessions"] for t in s]
        evidence = {i for i, t in enumerate(turns) if t[2]}
        if u["abstain"] or not evidence:
            continue
        d, q = documents[[t[0] for t in turns]], queries[[u["question"]]]

        def note(name, found):
            rows.setdefault(name, []).append(len(evidence & set(found)) / len(evidence))

        for dim in (1024, 512, 256, 128, 64):
            fd, fq = shorten(d, dim), shorten(q, dim)
            note(f"float {dim}, full scan", best(fq @ fd.T, K)[0].tolist())
            note(f"INT8 {dim}, full scan",
                 best(encode(to_raw(fq)) @ to_int8(fd).T.astype(np.int32), K)[0].tolist())
        index = Index(to_int8(shorten(d)), 16, n)
        for nprobe in PROBES:
            found = index.search(to_raw(shorten(q)), nprobe)[1][0]
            note(f"INT8 {DIM}, {nprobe} of 16 lists", [int(index.order[i]) for i, _ in found])
    return [{"method": k, "questions": len(v), "evidence_recall_at_10": round(float(np.mean(v)), 4)}
            for k, v in rows.items()]


def split(sessions):
    a, b = int(len(sessions) * 0.6), int(len(sessions) * 0.8)
    return sessions[:a], sessions[a:b], sessions[b:]


def user_queries(session):
    return [q for _, q, _ in session if q is not None]


def workload(parts, tasks, indexes, nprobe, queries, base, seed):
    """Sessions of all users in random order. Congestion changes every 2 to 8 sessions."""
    rng = random.Random(seed)
    jobs = [(u, s) for u, sessions in enumerate(parts) for s in sessions if user_queries(s)]
    rng.shuffle(jobs)
    out, left, level = [], 0, None
    for u, session in jobs:
        if not left:
            level = rng.choice([x for x in LOADS if x != level])
            left = rng.randint(2, 8)
        left -= 1
        raw = to_raw(shorten(queries[user_queries(session)]))
        probes, results = indexes[tasks[u]].search(raw, nprobe)
        members = []
        for r, p, found in zip(raw, probes, results):
            members.append(Query(tasks[u], array("i", r.tolist()), level, 1, rng.randint(0, 2000),
                                 base, p.tolist(), found))
            base += 2 * DIM // 64
        members[0].idle = 0
        # The low bit of a signature selects a topic profile, which stays unused here.
        out.append(Session(2 * u, members, idle=rng.randint(0, 2000)))
    return out, base


def build(name, stores, parts, tasks, lists, documents, queries, seed, out):
    indexes = [Index(to_int8(shorten(documents[rows])), lists, seed + i)
               for i, rows in enumerate(stores)]

    def recall(which, nprobe):
        values = []
        for u, p in enumerate(parts):
            ids = [q for s in p[which] for q in user_queries(s)]
            if ids:
                values += indexes[tasks[u]].recall(to_raw(shorten(queries[ids])), nprobe)
        return float(np.mean(values))

    trained = {n: recall(0, n) for n in PROBES}
    nprobe = next((n for n in PROBES if trained[n] >= TARGET), PROBES[-1])
    collections, base = [], 0
    for index in indexes:
        c, base = index.collection(nprobe, base)
        collections.append(c)
    train, base = workload([p[0] for p in parts], tasks, indexes, nprobe, queries, base, seed + 1)
    holdout, base = workload([p[1] for p in parts], tasks, indexes, nprobe, queries, base, seed + 2)
    if base > 1 << 20:
        raise SystemExit(f"{name} needs {base} beats, more than the engine can address")
    for s in (*train[:2], *holdout[:3]):                   # Same answers as the scalar reference.
        q = s.queries[0]
        if search(collections[q.task], q.raw) != (q.probes, q.result):
            raise SystemExit("numpy search disagrees with model/retrieval.py")
    info = {"name": name, "vectors": [len(r) for r in stores], "lists": lists, "nprobe": nprobe,
            "beats": base, "train_queries": sum(len(s.queries) for s in train),
            "holdout_queries": sum(len(s.queries) for s in holdout),
            "train_recall": {n: round(r, 4) for n, r in trained.items()},
            "holdout_recall": round(recall(1, nprobe), 4)}
    with (out / f"{name}.pickle").open("wb") as f:
        pickle.dump({"info": info, "collections": collections, "train": train,
                     "holdout": holdout}, f)
    print(json.dumps(info), flush=True)
    return info


def main(cache: Path) -> None:
    users, n_documents, n_queries = load(cache)
    documents = np.load(cache / "vectors/documents.npy", mmap_mode="r")
    queries = np.load(cache / "vectors/queries.npy", mmap_mode="r")
    if len(documents) != n_documents or len(queries) != n_queries:
        raise SystemExit("Vectors do not match the dataset")
    out = cache / "workloads"
    out.mkdir(exist_ok=True)
    report = {"quality": quality(users, documents, queries), "workloads": []}
    for row in report["quality"]:
        print(row, flush=True)

    chosen = random.Random(20261227).sample(range(len(users)), USERS * GROUPS)
    for g in range(GROUPS):
        members = [split(users[u]["sessions"]) for u in chosen[g * USERS:(g + 1) * USERS]]
        parts = [m[1:] for m in members]
        stores = [[t[0] for s in m[0] for t in s] for m in members]
        report["workloads"].append(build(f"personal{g}", stores, parts, list(range(USERS)), 16,
                                         documents, queries, 100 * g, out))
        if g:
            continue
        # The same queries against larger shared stores. Turns of the queried
        # sessions are left out, because other histories may contain them too.
        hidden = {t[0] for p in parts for sessions in p for s in sessions for t in s}
        everyone = [split(u["sessions"])[0] for u in users]
        for name, source, lists in (("shared8", [m[0] for m in members], 48),
                                    ("shared500", everyone, 127)):
            rows = sorted({t[0] for m in source for s in m for t in s} - hidden)
            report["workloads"].append(build(name, [rows], parts, [0] * USERS, lists,
                                             documents, queries, 7, out))
    (out / "report.json").write_text(json.dumps(report, indent=1) + "\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
