"""Cycle model of the retrieval engine in rtl/scan_engine.sv.

The model follows bursts instead of clock edges, so one query costs microseconds
to evaluate. bench/retrieval.py checks it against RTL for every simulated query.
Cycle 0 is the clock in which START is accepted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import NamedTuple

from model.retrieval import PAGE

FRAMES = 32            # 32 frames x 16 beats x 64 bytes = 32 KiB
PIPE = 6               # Last operand read to first cycle with a settled sorter.
QUERY_II = 2           # The encoder quantises 16 of 32 INT16 elements per cycle.
QUERY_WRITE = 4        # Last raw-query read to first legal read of the query store.


LATE_LIMIT = 4095      # Saturation of the contract monitor's counters.


class Plan(NamedTuple):
    depth: int         # Outstanding bursts, one buffer slot each.
    burst: int         # Beats per burst and per slot.
    lanes: int = 64
    grouped: int = 0   # 0 keeps probe order, 1 scans resident lists first.

    @property
    def frames(self) -> int:
        return (self.depth * self.burst + PAGE - 1) // PAGE


@dataclass
class Cost:
    cycles: int = 0            # START to last result, inclusive.
    beats: int = 0             # External data beats, raw query included.
    bursts: int = 0
    scanned: int = 0           # Corpus beats through the array.
    centroid_done: int = 0
    visits: list = field(default_factory=list)
    late: int = 0              # Largest lateness against the contract's rate.
    paired: bool = False       # Some burst had two beats, so spacing was measured.


def run(shape, query_address, centroid_base, lists, plan, resident, latency, interval=1,
        gap=2, latencies=None, rate=0):
    """Cost of one query. `lists` holds (base, count) in probe order.

    `resident` contains page numbers. `latencies`, when given, supplies one
    first-beat latency per burst and overrides `latency`. interval is the spacing of
    data beats, so 1/interval is the share of peak bandwidth left to the engine.
    """
    depth, burst, lanes, grouped = plan
    ii = 64 // lanes
    cost = Cost()
    freed = []                 # Last read cycle of each burst's slot.
    bus = -gap                 # First cycle after the previous data beat.
    walk = 0                   # Cycle in which the fetcher finished its last step.
    ready = 0                  # Earliest next operand read.
    scan = 0                   # Cycle in which the scanner finished its last job.
    promised = 0               # When the contract's reference server falls idle.
    draw = iter(latencies) if latencies is not None else None

    def job(base, beats, pushed, step, raw=False):
        nonlocal bus, walk, ready, scan, promised
        # A pushed job is visible one cycle later and loaded one cycle after that.
        cursor = max(pushed + 1, walk) + 1
        ready = max(ready, max(pushed + 1, scan) + 1)
        left = beats
        while left:
            page = base // PAGE
            here = min(PAGE - base % PAGE, left)
            hit = not raw and page in resident
            if not raw:
                cost.visits.append(page)
            if hit:
                walk = cursor
                cursor += 1
                scan = ready + (here - 1) * step
                ready = scan + step
                base += here
                left -= here
                continue
            while here:
                size = min(burst, here)
                issue = cursor
                if len(freed) >= depth:
                    issue = max(issue, freed[-depth] + 1)
                delay = next(draw) if draw else latency
                first = max(issue + delay, bus + gap)
                bus = first + size * interval
                start = max(issue, promised)
                cost.late = min(LATE_LIMIT, max(
                    cost.late, first - start - rate,
                    first + (size - 1) * interval - start - size * rate))
                promised = min(start + size * rate, issue + 1 + LATE_LIMIT)
                walk = issue
                cursor = issue + 1
                scan = max(ready + (size - 1) * step,
                           first + 1 + (size - 1) * max(step, interval))
                ready = scan + step
                freed.append(scan)
                cost.beats += size
                cost.bursts += 1
                cost.paired |= size > 1
                base += size
                left -= size
                here -= size

    opened = 1
    job(query_address, shape.query_beats, opened, QUERY_II, raw=True)
    ready = scan + QUERY_II - 1 + QUERY_WRITE
    job(centroid_base, shape.beats(shape.lists), opened + 1, ii)
    cost.scanned += shape.beats(shape.lists)
    drain = scan + ii - 1 + PIPE
    cost.centroid_done = drain

    # One descriptor per cycle leaves the list table one cycle after its id.
    early, late = [], []
    for i, (base, count) in enumerate(lists):
        if count:
            target = late if grouped and base // PAGE not in resident else early
            target.append((base, shape.beats(count), drain + 1 + i))
    closed = drain + len(lists)
    for i, (base, beats, _) in enumerate(late):
        late[i] = base, beats, closed + 1 + i
    closed += len(late)
    for base, beats, pushed in early + late:
        job(base, beats, pushed, ii)
        cost.scanned += beats
    results = min(shape.k, sum(count for _, count in lists))
    finish = max(scan + ii - 1 + PIPE, closed + 1)
    # With fewer than K results one more cycle discovers that the sorters are empty.
    cost.cycles = finish + results + (results < shape.k)
    return cost


def probe_range(q, collection) -> tuple[int, int]:
    """One in-bounds burst, preferring a pair in the collection's centroids."""
    shape = collection.shape
    for base, beats in ((collection.centroid_base, shape.beats(shape.lists)),
                        (q.address, shape.query_beats)):
        skip = int(base % PAGE == PAGE - 1)
        if beats >= 2 + skip:
            return base + skip, 2
    return q.address, 1


def probe(q, collection) -> tuple[int, int | None]:
    """Refusal to idle. One burst issues at START+3, before the next host command."""
    _, size = probe_range(q, collection)
    scan = 3 + q.latency + 1 + (size - 1) * max(QUERY_II, q.interval)
    return scan + 3, q.interval if size == 2 else None


def run_query(collections, q, plan, resident, gap=2, latencies=None, rate=0):
    c = collections[q.task]
    lists = [c.lists[p][:2] for p in q.probes]
    return run(c.shape, q.address, c.centroid_base, lists, plan, resident, q.latency,
               q.interval, gap, latencies, rate)


# Firmware timing in clock cycles, fixed by the instruction sequence in
# firmware/scan.S and PicoRV32's instruction timing.
POLL_AFTER_QUERY = 16
POLL_AFTER_SAVE = 22
POLL_AFTER_SESSION = 8
POP_TO_SESSION = 15
POP_TO_START = 16
POP_TO_REALTIME = 31
START_TO_STATUS = 5
STATUS_TO_DONE = 5
DONE_TO_SAVE = 14

FIRST = 4              # Frames below this one buffer streamed bursts.
MARGIN = 7             # Extra uses a page needs before it replaces another.


class Device:
    """Replays sessions and queries with absolute clock cycles.

    It reproduces page placement, learning, template write-back and firmware
    timing, so its timestamps can be compared one by one with the simulation.
    """

    def __init__(self, collections, templates=None, learn=False, gap=2, guard=((112, 4),) * 4,
                 background=False, contract=None):
        self.collections = collections
        self.templates = {k: list(v) for k, v in (templates or {}).items()}
        self.learn = learn
        self.background = background
        self.pending, self.keep = [], set()   # Template pages still to load.
        self.load_at = None        # First cycle of the load that a session starts.
        self.gap = gap
        self.guard = guard
        self.contract = contract   # (lag, rate) replaces the per-class guards.
        self.late = None           # Lateness measured during the last query.
        self.measured = None, None  # Latency and beat spacing of the last query.
        self.certified, self.bound, self.level = False, 0, 3
        self.tags = {}             # frame -> page
        self.used = set()
        self.counts = {}           # page mod 2048 -> (epoch, count)
        self.queries = 0
        self.log = []
        self.plan = Plan(4, 16)
        self.sig = 0
        self.poll = 0              # First cycle in which the CPU reads the host.
        self.idle_from = 0         # First cycle with an idle engine and directory.
        self.save_at = None
        self.latency, self.interval = 24, 1
        self.bus = 0
        self.fills = 0

    def resident(self):
        return set(self.tags.values())

    def _count(self, page):
        epoch, count = self.counts.get(page % 2048, (0, 0))
        age = ((self.queries >> 7) - epoch) % 16
        return 0 if age >= 8 else count >> age

    def _burst(self, issue, latency, interval, size=PAGE):
        first = max(issue + latency, self.bus + self.gap)
        self.bus = first + size * interval
        return first + (size - 1) * interval

    def _place(self, page):
        frames = [f for f in range(FIRST, FRAMES) if f not in self.tags] or \
                 [f for f in range(FIRST, FRAMES) if f not in self.keep]
        self.tags[frames[0]] = page
        self.keep.add(frames[0])
        self.used.add(frames[0])

    def _load(self, cursor, bell, latency, interval, attempt):
        """Background load, two pages in flight, until a command waits at `attempt`."""
        ends = []
        drained = cursor
        while self.pending:
            page = self.pending[0]
            hit = page in self.tags.values()
            step = cursor if hit or len(ends) < 2 else max(cursor, ends[-2] + 1)
            if step >= attempt:
                return max(attempt, drained)
            self.pending.pop(0)
            if not hit:
                service = (latency, interval) if step >= bell else (self.latency, self.interval)
                ends.append(self._burst(step, *service))
                drained = ends[-1] + 1
                self._place(page)
            cursor = step + 1
        settled = max(cursor, drained) + 1
        return settled if settled <= attempt else max(attempt, drained)

    def _idle(self, bell, latency, interval, attempt, session):
        """Run saving and learning until a command presented at `attempt` fires."""
        t = self.idle_from
        frames = range(FIRST, FRAMES)
        if self.pending and (self.load_at is not None or t + 1 < attempt):
            t = self._load(t + 2 if self.load_at is None else self.load_at,
                           bell, latency, interval, attempt)
        elif self.pending:
            t = max(t, attempt)    # The command arrives before the load resumes.
        self.load_at = None
        while t < attempt:
            if self.save_at is not None and t > self.save_at:
                saved, index, t = set(), 0, t + 1
                previous = len(self.templates.get(self.save_sig, []))
                while True:
                    left = [f for f in frames if f in self.tags and f in self.used
                            and f not in saved]
                    store = t + len(frames) + 1 + (FRAMES - 1 in left)
                    if store >= attempt:
                        # Interrupted: new entries land, the old length stays.
                        if self.save_sig in self.templates:
                            del self.templates[self.save_sig][previous:]
                        t = attempt
                        break
                    t = store + 1
                    if not left:
                        if index:
                            self.templates[self.save_sig] = self.templates.get(
                                self.save_sig, [])[:index]
                        self.save_at = None
                        break
                    best = max(left, key=lambda f: (self._count(self.tags[f]), -f))
                    slots = self.templates.setdefault(self.save_sig, [])
                    slots[index:index + 1] = [self.tags[best]]
                    saved.add(best)
                    index += 1
                continue
            if not (self.learn and self.log):
                if self.save_at is None:
                    break
                t = self.save_at + 1
                continue
            pop = t + 1
            if pop >= attempt:
                break
            page = self.log.pop(0)
            if page in self.tags.values():
                t = pop + 1
                continue
            empty = [f for f in frames if f not in self.tags]
            if empty:
                victim, request = empty[0], pop + 2
            else:
                victim = min(frames, key=lambda f: (self._count(self.tags[f]), f))
                request = pop + 2 + len(frames) + 1
                if request - 1 < attempt and self._count(page) <= self._count(self.tags[victim]) + MARGIN:
                    t = request
                    continue
            if request - 1 >= attempt:
                break
            service = (latency, interval) if request >= bell else (self.latency, self.interval)
            t = self._burst(request, *service) + 1
            self.tags[victim] = page
            self.used.add(victim)
            self.fills += 1
        self.log = []
        if session:
            self.save_at = None
        self.latency, self.interval = latency, interval
        return max(attempt, t)

    def session(self, sig, plan, pages, latency, interval, idle, lookup=0, certified=False,
                bound=0, level=3):
        """Return (bell, fire). Loading delays only the next query's START."""
        bell = self.next_bell(idle)
        fire = self._idle(bell, latency, interval, max(bell, self.poll) + POP_TO_SESSION, True)
        if lookup and not (plan.depth in (1, 2, 4, 8) and plan.burst in (2, 4, 8, 16)
                           and plan.depth * plan.burst <= 64 and plan.lanes in (16, 32, 64)
                           and plan.grouped in (0, 1) and 0 <= pages <= FRAMES - FIRST):
            plan, pages, certified, bound = Plan(4, 16), 0, False, 0
        self.sig, self.plan, self.used = sig, plan, set()
        self.certified = lookup == 1 and certified and 0 <= sig < 16
        self.bound, self.level = bound if lookup else 0, level
        go = fire + lookup
        wanted = self.templates.get(sig, [])[:pages]
        ready = go + 1
        if wanted:
            keep = {f for f, page in self.tags.items() if page in wanted}
            self.used |= keep
            self.keep = keep
        self.pending = []
        if wanted and self.background:
            self.pending, self.load_at = wanted, go + len(wanted) + 1
        elif wanted:
            cursor, ends = go + len(wanted) + 1, []
            for page in wanted:
                if page in self.tags.values():
                    cursor += 1
                    continue
                if len(ends) >= 8:
                    cursor = max(cursor, ends[-8] + 1)
                ends.append(self._burst(cursor, latency, interval))
                self._place(page)
                cursor += 1
            ready = max(cursor, ends[-1] + 1 if ends else 0) + 1
        self.idle_from = ready
        self.poll = fire + POLL_AFTER_SESSION
        self.command_end = fire + 1
        return bell, fire

    def next_bell(self, idle):
        # The testbench offers the next command `idle` cycles after the last one.
        return self.command_end + idle + 1

    def _query_ok(self, q):
        if not 0 <= q.task < min(8, len(self.collections)):
            return False
        collection = self.collections[q.task]
        shape = collection.shape
        return (0 <= q.address <= (1 << 20) - shape.query_beats
                and (shape.dim in (16, 32) or 0 < shape.dim <= 15 * 64 and shape.dim % 64 == 0)
                and 0 <= collection.centroid_base <= (1 << 20) - shape.beats(shape.lists)
                and 0 < shape.beats(shape.lists) < 512 and 0 < shape.nprobe <= 8
                and 0 < shape.k <= 16)

    def _admit(self, task, deadline):
        if not (self.certified and self.sig >> 1 == task and 0 <= self.level < min(4, len(self.guard))
                and 0 < self.bound <= deadline <= 65535):
            return False
        if self.contract:
            lag, rate = self.contract
            return self.late is not None and 0 < rate <= 15 and self.late <= lag <= LATE_LIMIT
        latency, interval = self.measured
        limit, spacing = self.guard[self.level]
        return (latency is not None and 0 < latency <= limit <= 255
                and interval is not None and 0 < interval <= spacing <= 15)

    def query(self, q, idle, save=False, deadline=None):
        """Return (bell, fire, last, done, cost). A rejected query has no cost."""
        bell = self.next_bell(idle)
        pop = max(bell, self.poll)
        attempt = pop + (POP_TO_START if deadline is None else POP_TO_REALTIME)
        fire = self._idle(bell, q.latency, q.interval, attempt, False)
        self.queries += 1
        query_ok = deadline is None or self._query_ok(q)
        if deadline is not None and not (query_ok and self._admit(q.task, deadline)):
            last, cost = fire, None
            self.idle_from = fire + 1
            if query_ok:
                cycles, spacing = probe(q, self.collections[q.task])
                self.idle_from = fire + cycles
                self.measured = q.latency, spacing
                size, rate = probe_range(q, self.collections[q.task])[1], self._rate()
                self.late = max(0, q.latency - rate,
                                q.latency + (size - 1) * q.interval - size * rate)
        else:
            last, cost = self._run(q, fire)
        done = max(last, fire + START_TO_STATUS) + STATUS_TO_DONE
        self.poll = done + (POLL_AFTER_SAVE if save else POLL_AFTER_QUERY)
        if save:
            self.save_at, self.save_sig = done + DONE_TO_SAVE, self.sig
        self.command_end = done
        return bell, fire, last, done, cost

    def _rate(self):
        return self.contract[1] if self.contract else 0

    def _run(self, q, fire):
        by_page = {page: f for f, page in self.tags.items()}
        cost = run_query(self.collections, q, self.plan, by_page.keys(), self.gap,
                         rate=self._rate())
        self.late = cost.late
        for page in cost.visits:
            self.counts[page % 2048] = ((self.queries >> 7) % 16, min(255, self._count(page) + 1))
            if page in by_page:
                self.used.add(by_page[page])
            elif len(self.log) < 64:
                self.log.append(page)
        self.idle_from = fire + cost.cycles
        self.measured = q.latency, q.interval if cost.paired else None
        return self.idle_from, cost
