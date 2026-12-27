"""Synthetic memory-retrieval collections, IVF index, queries and exact reference.

Everything is seeded and uses only the standard library. A beat is 64 bytes, a
page is 16 beats. Addresses are beat addresses in one shared external memory.
"""

import random
from dataclasses import dataclass, field
from operator import mul

BEAT = 64
PAGE = 16  # beats


@dataclass(frozen=True)
class Shape:
    """Task signature: what one collection looks like to the hardware."""
    dim: int
    vectors: int
    lists: int
    nprobe: int
    k: int

    @property
    def beats_per_vector(self) -> int:
        return max(1, self.dim // BEAT)

    @property
    def vectors_per_beat(self) -> int:
        return max(1, BEAT // self.dim)

    @property
    def query_beats(self) -> int:  # Raw queries are INT16.
        return max(1, self.dim * 2 // BEAT)

    def beats(self, count: int) -> int:
        per_beat = self.vectors_per_beat
        return (count + per_beat - 1) // per_beat * self.beats_per_vector


# One rule for every signature: about sqrt(N) lists rounded to a power of two, and
# one list in sixteen probed (at least two). Large embeddings hold fewer vectors
# so that the whole corpus stays near 1.4 MB.
SHAPES = (
    Shape(16, 4096, 64, 4, 10),
    Shape(32, 4096, 64, 4, 10),
    Shape(64, 4096, 64, 4, 10),
    Shape(128, 2048, 32, 2, 10),
    Shape(256, 1024, 32, 2, 10),
    Shape(768, 512, 16, 2, 10),
)
MIX = (0.2, 0.2, 0.2, 0.2, 0.1, 0.1)
SCALE, SHIFT = 181, 14  # Fixed quantiser applied by the encoding stage.


@dataclass
class Collection:
    shape: Shape
    centroid_base: int = 0
    centroids: list = field(default_factory=list)
    vectors: list = field(default_factory=list)   # In list order; index = vector id.
    lists: list = field(default_factory=list)     # (beat base, count, first id)


def dot(a, b) -> int:
    return sum(map(mul, a, b))


def clamp(x: int, low: int = -128, high: int = 127) -> int:
    return low if x < low else high if x > high else x


def quantise(raw) -> list:
    return [clamp((x * SCALE + (1 << (SHIFT - 1))) >> SHIFT) for x in raw]


def _direction(rng, dim, around=None, spread=1.0):
    v = [rng.gauss(0, 1) for _ in range(dim)]
    if around:
        v = [a + spread * x for a, x in zip(around, v)]
    norm = sum(x * x for x in v) ** 0.5
    return [x / norm * dim ** 0.5 for x in v]  # Unit variance per element.


def _int8(v):
    return [clamp(round(x * 40)) for x in v]


def build(shape: Shape, base: int, seed: int) -> tuple[Collection, int]:
    """Create one collection at a beat address and return the next free address."""
    rng = random.Random(seed)
    centres = [_direction(rng, shape.dim) for _ in range(shape.lists)]
    codes = [_int8(c) for c in centres]
    weights = [rng.uniform(0.4, 1.6) for _ in centres]
    members = [[] for _ in centres]
    for _ in range(shape.vectors):
        c = rng.choices(range(shape.lists), weights)[0]
        v = _int8(_direction(rng, shape.dim, centres[c], 0.8))
        scores = [dot(v, code) for code in codes]
        members[scores.index(max(scores))].append(v)
    out = Collection(shape, base, codes)
    base += shape.beats(shape.lists)
    for group in members:
        out.lists.append((base, len(group), len(out.vectors)))
        out.vectors.extend(group)
        base += shape.beats(len(group))
    return out, base


def corpus(shapes=SHAPES, seed=20261226) -> tuple[list, int]:
    collections, base = [], 0
    for i, shape in enumerate(shapes):
        collection, base = build(shape, base, seed + i)
        collections.append(collection)
        base = (base + PAGE - 1) // PAGE * PAGE
    return collections, base


def top(scores, k: int) -> list:
    """Highest score first, ties broken by the smaller id."""
    return sorted(scores, key=lambda s: (-s[1], s[0]))[:k]


def search(c: Collection, raw) -> tuple[list, list]:
    """Return (probed list ids, exact top-K over those lists)."""
    q = quantise(raw)
    probes = [i for i, _ in top(((i, dot(q, v)) for i, v in enumerate(c.centroids)),
                                c.shape.nprobe)]
    scores = [(first + j, dot(q, c.vectors[first + j]))
              for _, count, first in (c.lists[p] for p in probes) for j in range(count)]
    return probes, top(scores, c.shape.k)


def exhaustive(c: Collection, raw) -> list:
    q = quantise(raw)
    return top(((i, dot(q, v)) for i, v in enumerate(c.vectors)), c.shape.k)


@dataclass
class Query:
    task: int
    raw: list
    latency: int          # External first-beat latency while this query runs.
    interval: int         # Cycles per external data beat while this query runs.
    idle: int             # Idle cycles before this query arrives.
    address: int = 0
    probes: list = field(default_factory=list)
    result: list = field(default_factory=list)


# (first-beat latency, cycles per beat). Congestion on a shared DRAM channel costs
# both: other masters lengthen the queue and take a share of the data bus.
SERVICE = ((24, 1), (48, 2), (96, 4))


def trace(collections, count: int, seed: int, base: int, *, popularity_seed=7,
          drift_at=None, mix=MIX, skew=1.1, idle=(0, 2000),
          service=SERVICE) -> tuple[list, int]:
    """Queries with Zipf topic popularity and phased external-memory congestion."""
    rng = random.Random(seed)

    def ranking(s):
        order_rng = random.Random(s)
        orders = []
        for c in collections:
            order = list(range(c.shape.lists))
            order_rng.shuffle(order)
            orders.append(order)
        return orders

    orders = ranking(popularity_seed)
    queries = []
    level, left = 0, 0
    for n in range(count):
        if n == drift_at:
            orders = ranking(popularity_seed + 1000)
        if left == 0:
            level = rng.choice([x for x in range(len(service)) if x != level]) if n else 0
            left = rng.randint(40, 120)
        left -= 1
        task = rng.choices(range(len(collections)), mix)[0]
        c = collections[task]
        weights = [1 / (r + 1) ** skew for r in range(c.shape.lists)]
        while True:
            topic = orders[task][rng.choices(range(c.shape.lists), weights)[0]]
            _, size, first = c.lists[topic]
            if size:
                break
        seedling = c.vectors[first + rng.randrange(size)]
        raw = [clamp(round((x + rng.gauss(0, 14)) * 90), -32768, 32767) for x in seedling]
        latency, interval = service[level]
        q = Query(task, raw, latency + rng.randint(0, 8), interval, rng.randint(*idle), base)
        q.probes, q.result = search(c, raw)
        base += c.shape.query_beats
        queries.append(q)
    return queries, base