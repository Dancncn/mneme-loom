"""Run the software baseline on the same queries, split over several processes."""

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from model.engine import Plan, run_query

DATA = 0x100000                # Byte address of beat 0 in the baseline's memory.


def _image(collections, queries, program: Path) -> list:
    words = [f"@0 {program.read_text().split(maxsplit=1)[1]}"]
    table, tasks = 0xa000, []
    lists = []
    for c in collections:
        s = c.shape
        tasks += [s.dim, s.lists, DATA + c.centroid_base * 64, s.nprobe, s.k, table, 0, 0]
        for base, count, first in c.lists:
            lists += [DATA + base * 64, count, first, 0]
        table += 16 * s.lists
    words.append(f"@{0x9000 // 4:x}\n" + "\n".join(f"{w:x}" for w in tasks))
    words.append(f"@{0xa000 // 4:x}\n" + "\n".join(f"{w:x}" for w in lists))

    def block(beat, raw):
        raw += bytes(-len(raw) % 4)
        words.append(f"@{(DATA + beat * 64) // 4:x}\n" + "\n".join(
            f"{int.from_bytes(raw[i:i + 4], 'little'):x}" for i in range(0, len(raw), 4)))

    for c in collections:
        block(c.centroid_base, bytes(x & 255 for v in c.centroids for x in v))
        for base, count, first in c.lists:
            if count:
                block(base, bytes(x & 255 for v in c.vectors[first:first + count] for x in v))
    for q in queries:
        block(q.address, b"".join((x & 0xffff).to_bytes(2, "little") for x in q.raw))
    return words


def software_cycles(collections, queries, directory: Path, program: Path, workers=16) -> list:
    """Measured cycles per query. Raises if any software result is wrong."""
    simulator = os.environ.get("BASELINE_SIM", "vvp build/scan/baseline.vvp").split()

    def part(index):
        chunk = queries[index::workers]
        if not chunk:
            return []
        folder = directory / f"soft{index}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "soft.hex").write_text("\n".join(_image(collections, chunk, program)) + "\n")
        commands = [w for q in chunk for w in (q.task, DATA + q.address * 64)] + [0xffffffff]
        (folder / "command.hex").write_text("\n".join(f"{w:x}" for w in commands) + "\n")
        log = subprocess.run([*simulator, f"+dir={folder}"], text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if log.returncode or "DONE:" not in log.stdout:
            raise RuntimeError(log.stdout[-2000:])
        cycles, current = [], []
        for line in (folder / "soft.csv").read_text().split():
            i, value = map(int, line.split(","))
            if i >= 0:
                current.append((i, value))
                continue
            if current != chunk[len(cycles)].result:
                raise ValueError(f"Software result {len(cycles)} in {folder} is wrong")
            cycles.append(value)
            current = []
        if current or len(cycles) != len(chunk):
            raise ValueError(f"Missing or incomplete software results in {folder}")
        return cycles

    with ThreadPoolExecutor(workers) as pool:
        parts = list(pool.map(part, range(workers)))
    out = [0] * len(queries)
    for i, cycles in enumerate(parts):
        out[i::workers] = cycles
    return out


def vector_bound(collections, q) -> int:
    """Optimistic cycles for a 128-bit vector core, modelled and never simulated.

    One load and one dot-accumulate per 16 bytes at one instruction per cycle
    (8 MAC/cycle). Reuse the engine's burst model, encoder and sorter timing
    with no extra CPU instruction overhead. This is a width sensitivity estimate.
    """
    return run_query(collections, q, Plan(8, 8, 8), set()).cycles
