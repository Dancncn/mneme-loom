"""Write inputs for tb/tb_scan_soc.sv, run it and check it against the models."""

import csv
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from model.encoding import (GUARD, Session, bucket_of, decode, plan_word, service_class,
                            table_index)
from model.engine import Device, Plan
from model.retrieval import BEAT, SCALE

ROOT = Path("build/scan")
FIXED, THRESHOLD, TABLE = 0, 1, 2
RESET_EDGES = 4               # tb_scan_soc holds rst_n low for four rising edges.
COUNTER_ROWS = 2048           # scan_residency accepts no commands during INIT.


def _beat(values, bits) -> str:
    """One 64-byte beat, element 0 in the least significant position."""
    mask, word = (1 << bits) - 1, 0
    for i, v in enumerate(values):
        word |= (v & mask) << (i * bits)
    return f"{word:0{BEAT * 2}x}"


def memory_image(collections, queries) -> list:
    lines = []

    def block(base, vectors, bits):
        flat = [x for v in vectors for x in v]
        per_beat = BEAT * 8 // bits
        lines.append(f"@{base:x}")
        lines.extend(_beat(flat[i:i + per_beat], bits) for i in range(0, len(flat), per_beat))

    for c in collections:
        block(c.centroid_base, c.centroids, 8)
        for base, count, first in c.lists:
            if count:
                block(base, c.vectors[first:first + count], 8)
    for q in queries:
        block(q.address, [q.raw], 16)
    return lines


@dataclass
class Setup:
    policy: int = THRESHOLD
    plan: Plan = Plan(4, 16)
    pages: int = 0
    threshold: int = 0
    learn: bool = False
    table: dict = None            # table index -> plan word
    templates: dict = None        # signature -> pages, most valuable first
    guard: tuple = GUARD
    contract: tuple = None        # (lag, rate) of the memory service, or None.
    background: bool = False      # Loading yields to a waiting command.


def boot_image(collections, setup: Setup) -> list:
    words = []

    def write(address, value):
        words.extend((address, value & 0xffffffff))

    offset = 0
    for i, c in enumerate(collections):
        s = c.shape
        task = (offset << 49 | s.k << 44 | s.nprobe << 40 | s.query_beats << 35
                | (s.vectors_per_beat.bit_length() - 1) << 33 | s.beats_per_vector << 29
                | s.beats(s.lists) << 20 | c.centroid_base)
        write(0x3000 + 8 * i, task)
        write(0x3004 + 8 * i, task >> 32)
        for base, count, first in c.lists:
            entry = (count % s.vectors_per_beat) << 56 | first << 36 | s.beats(count) << 20 | base
            write(0x4000 + 8 * offset, entry)
            write(0x4004 + 8 * offset, entry >> 32)
            offset += 1
    if offset > 512 or len(collections) > 8:
        raise ValueError("Too many list or task descriptors")
    for index, word in sorted((setup.table or {}).items()):
        if not 0 <= index < 512 or not 0 <= word < 1 << 32:
            raise ValueError("Plan RAM address or data out of range")
        write(0x5000 + 4 * index, word)
    for sig, pages in sorted((setup.templates or {}).items()):
        for slot, page in enumerate(pages[:28]):
            write(0x6000 + 4 * (sig << 5 | slot), page)
        write(0x6800 + 4 * sig, len(pages[:28]))
    write(0x201c, SCALE)
    if len(setup.guard) != 4:
        raise ValueError("Expected four service guards")
    for i, (latency, interval) in enumerate(setup.guard):
        if not 0 <= latency <= 255 or not 0 <= interval <= 15:
            raise ValueError("Guard exceeds its packed field width")
        write(0x2020 + 4 * i, interval << 8 | latency)
    if setup.contract:
        lag, rate = setup.contract
        if not 0 <= lag < 4096 or not 0 < rate < 16:
            raise ValueError("Contract exceeds its packed field width")
        write(0x2030, 1 << 31 | rate << 16 | lag)
    write(0x2004, plan_word(setup.plan, setup.pages))
    write(0x2000, setup.threshold << 8 | setup.background << 3 | setup.learn << 2 | setup.policy)
    words.append(0)
    if len(words) > 4096:
        raise ValueError("Boot image exceeds the testbench buffer")
    return words


def script(sessions) -> list:
    lines = []
    for s in sessions:
        q = s.queries[0]
        word = 1 << 30 | s.sig << 8 | min(255, s.uses or len(s.queries))
        lines.append(f"{word:x} {q.latency} {q.interval} {s.idle} 0 0")
        for i, q in enumerate(s.queries):
            save = s.save and i == len(s.queries) - 1
            deadline = getattr(q, "deadline", None)
            word = (deadline is not None) << 31 | save << 29 | q.task << 20 | q.address
            lines.append(f"{word:x} {q.latency} {q.interval} {q.idle} "
                         f"{int(deadline is not None)} {deadline or 0:x}")
    return lines


def write_inputs(directory: Path, collections, sessions, setup, memory=None):
    directory.mkdir(parents=True, exist_ok=True)
    queries = [q for s in sessions for q in s.queries]
    memory = memory or memory_image(collections, queries)
    (directory / "memory.hex").write_text("\n".join(memory) + "\n")
    (directory / "boot.hex").write_text(
        "\n".join(f"{w:08x}" for w in boot_image(collections, setup)) + "\n")
    (directory / "script.txt").write_text("\n".join(script(sessions)) + "\n")


def simulate(directory: Path, *plusargs) -> tuple[list, list]:
    """Run the simulator named by SCAN_SIM and return (events, results per query)."""
    command = os.environ.get("SCAN_SIM", "vvp build/scan/tb.vvp").split()
    log = subprocess.run([*command, f"+dir={directory}", *plusargs], text=True,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (directory / "sim.log").write_text(log.stdout)
    if log.returncode or "DONE:" not in log.stdout:
        raise RuntimeError(f"Simulation failed in {directory}:\n{log.stdout[-2000:]}")
    with (directory / "events.csv").open() as source:
        events = [{k: v if k == "kind" else int(v) for k, v in row.items()}
                  for row in csv.DictReader(source)]
    results, current = [], []
    with (directory / "results.csv").open() as source:
        for line in source:
            i, score = map(int, line.split(","))
            if i < 0:
                results.append(current)
                current = []
            else:
                current.append((i, score))
    return events, results


def select(setup: Setup, session: Session, measured) -> tuple:
    """Decoded plan and lookup cycles, exactly as the hardware picks them."""
    uses = min(255, session.uses or len(session.queries))
    if setup.policy == TABLE:
        index = table_index(session.sig, service_class(measured), bucket_of(uses))
        # The reset sweep installs the uncertified four-burst baseline in every slot.
        word = setup.table.get(index, plan_word(Plan(4, 16)))
        return decode(word), 1
    pages = setup.pages
    if setup.policy == THRESHOLD and uses < setup.threshold:
        pages = 0
    return (setup.plan, pages, False, 0), 0


def predict(collections, sessions, setup, gap=2, first=None):
    """Model timestamps for a whole run. `first` is the measured first event, which
    fixes when configuration ended."""
    device = Device(collections, setup.templates, setup.learn, gap, setup.guard,
                    setup.background, setup.contract)
    if first is not None:
        device.idle_from = RESET_EDGES + COUNTER_ROWS
    first = first or {"bell": 0, "pop": 0}
    device.command_end = first["bell"] - 1 - sessions[0].idle
    device.poll = first["pop"]
    rows = []
    for s in sessions:
        (plan, pages, certified, bound), lookup = select(setup, s, device.measured[0])
        q = s.queries[0]
        bell, fire = device.session(s.sig, plan, pages, q.latency, q.interval, s.idle, lookup,
                                    certified, bound, service_class(device.measured[0]))
        rows.append({"kind": "s", "bell": bell, "fire": fire})
        for i, q in enumerate(s.queries):
            save = s.save and i == len(s.queries) - 1
            bell, fire, last, done, cost = device.query(
                q, q.idle, save, getattr(q, "deadline", None))
            rows.append({"kind": "q", "bell": bell, "fire": fire, "last": last, "done": done,
                         "cost": cost, "resident": len(device.tags), "level": device.level,
                         "bound": device.bound})
            # A refused query publishes its status before its probe returns.
            if setup.contract and cost:
                rows[-1]["late"] = cost.late
    return rows, device


def check(collections, sessions, events, results, rows=None):
    """Raise on the first wrong result or timestamp."""
    queries = [q for s in sessions for q in s.queries]
    if len(events) != len(queries) + len(sessions) or (rows is not None and len(rows) != len(events)):
        raise ValueError("Missing or extra command events")
    ran = [not event["status"] >> 31 for event in events if event["kind"] == "q"]
    if len(ran) != len(queries):
        raise ValueError(f"{len(ran)} finished queries, expected {len(queries)}")
    queries = [q for q, ok in zip(queries, ran) if ok]
    if len(results) != len(queries):
        raise ValueError(f"{len(results)} result groups for {len(queries)} queries")
    for i, (q, got) in enumerate(zip(queries, results)):
        if got != q.result:
            raise ValueError(f"Query {i} (dim {collections[q.task].shape.dim}): "
                             f"expected {q.result}, got {got}")
    for i, (row, event) in enumerate(zip(rows or (), events)):
        if row["kind"] == "q" and (row["cost"] is None) != bool(event["status"] >> 31):
            raise ValueError(f"Command {i}: model and hardware disagree on rejection")
        for key in ("kind", "bell", "fire", "last", "done", "level", "bound", "late"):
            if key in row and row[key] != event[key]:
                raise ValueError(f"Command {i} {key}: model {row}, simulation {event}")
