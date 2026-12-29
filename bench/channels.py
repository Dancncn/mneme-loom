"""Sweep the N-channel model before any RTL exists.

Answers the question docs/channels-v2.md poses: for a given memory size and
deadline, is there an (N, W) in which an N-channel device beats a host CPU on
energy, pin traffic or latency? If the answer is empty, the RTL should not be
built.

Model, from section 4 of that document:

    cycles      = ceil(S / (N*W)) + ceil(log2 N) + 1
    energy      = S*(e_sram + e_mac) + N*k*4*e_pin        if N*C >= S
                  S*(e_ext + e_mac) + N*k*4*e_pin         otherwise
    area        = N*(L*A_mac + C*8*A_bit + A_ctrl)      with L = W
    pins        = N*W*8
    pin bytes   = N*k*4

The energy model assumes residency when it holds; a corpus that does not fit
is streamed from external memory, which costs an order of magnitude more per
byte and is what rules the large libraries out.
"""

import argparse
import csv
import math
from pathlib import Path

E_SRAM = 1.5e-12      # J/byte, on-chip array read
E_EXT = 15e-12        # J/byte, external memory read across the pins
E_MAC = 0.5e-12       # J per INT8 multiply-accumulate
E_PIN = 40e-12        # J/byte across the package boundary
A_MAC = 1.0e-8        # mm^2 per lane, SKY130
A_BIT = 3.0e-5        # mm^2 per bit as a flip-flop (30 um^2)
A_BIT_MACRO = 2.0e-6  # mm^2 per bit in an SRAM macro (2 um^2)
A_CTRL = 5.0e-3       # mm^2 per channel of control and broadcast
CLOCK = 100e6         # Hz
K = 10                # results returned per query
CHANNEL_SRAM = 32 * 1024  # bytes resident per channel

# Host reference: Cortex-A55 class with LPDDR5, measured averages for a
# 256 KB working set. Only used to classify, never as a claim.
HOST_LATENCY_US = 15.0
HOST_ENERGY_UJ = 15.0

# A memory is sized in entries of 64 INT8 dimensions.
ENTRY_BYTES = 64

PRESETS = (290, 4096, 123158)
CHANNELS = (8, 16, 32, 128)
WIDTHS = (8, 32)
MAX_PINS = 2048  # data pins a single package can plausibly carry (4 x 64 B)


def latency_cycles(size: int, n: int, w: int) -> int:
    if size <= 0 or n <= 0 or w <= 0:
        raise ValueError("size, channels and width must be positive")
    return math.ceil(size / (n * w)) + math.ceil(math.log2(n)) + 1


def resident(size: int, n: int) -> bool:
    """Residency holds only when the whole corpus fits across the channels."""
    return n * CHANNEL_SRAM >= size


def energy_joules(size: int, n: int, w: int, k: int = K) -> float:
    per_byte = (E_SRAM if resident(size, n) else E_EXT) + E_MAC
    return size * per_byte + n * k * 4 * E_PIN


def channel_bytes(size: int, n: int) -> int:
    """Storage each channel needs: its share of the corpus, capped at one macro."""
    return min(math.ceil(size / n), CHANNEL_SRAM)


def area_mm2(n: int, w: int, per_channel: int, per_bit: float) -> float:
    return n * (w * A_MAC + per_channel * 8 * per_bit + A_CTRL)


def pins(n: int, w: int) -> int:
    return n * w * 8


def pin_bytes(n: int, k: int = K) -> int:
    return n * k * 4


def classify(size: int, n: int, w: int, k: int = K) -> tuple[int, list[str]]:
    """Count how many of X1-X3 hold. X4 (certifiable deadline) is by design."""
    met = []
    if HOST_ENERGY_UJ / (energy_joules(size, n, w, k) * 1e6) >= 5.0:
        met.append("X1")
    if latency_cycles(size, n, w) / CLOCK * 1e6 <= HOST_LATENCY_US:
        met.append("X2")
    if size / pin_bytes(n, k) >= 100:
        met.append("X3")
    return len(met), met


def rows(entries_list=PRESETS, channels=CHANNELS, widths=WIDTHS, k=K,
         max_pins=MAX_PINS):
    for entries in entries_list:
        size = entries * ENTRY_BYTES
        for n in channels:
            for w in widths:
                cycles = latency_cycles(size, n, w)
                met, names = classify(size, n, w, k)
                hold = resident(size, n)
                room = pins(n, w) <= max_pins
                per_channel = channel_bytes(size, n)
                yield {
                    "entries": entries,
                    "corpus_bytes": size,
                    "channels": n,
                    "width": w,
                    "lanes": w,
                    "resident": int(hold),
                    "cycles": cycles,
                    "latency_us": round(cycles / CLOCK * 1e6, 2),
                    "energy_uj": round(energy_joules(size, n, w, k) * 1e6, 3),
                    "mm2_ff": round(area_mm2(n, w, per_channel, A_BIT), 2),
                    "mm2_macro": round(area_mm2(n, w, per_channel, A_BIT_MACRO), 2),
                    "pins": pins(n, w),
                    "pin_bytes": pin_bytes(n, k),
                    "criteria": "+".join(names) or "-",
                    "exists": int(met >= 2 and hold and room),
                }


def report(rows_list, out: Path | None = None) -> None:
    head = (f"{'entries':>8} {'N':>4} {'W':>3} {'res':>3} {'us':>9} {'uJ':>8} "
            f"{'mm2_ff':>7} {'mm2_mac':>8} {'pins':>5} {'pinB':>6}  criteria  exists")
    print(head)
    last = None
    for row in rows_list:
        if last is not None and row["entries"] != last:
            print()
        last = row["entries"]
        print(f"{row['entries']:>8} {row['channels']:>4} {row['width']:>3} "
              f"{'yes' if row['resident'] else 'no':>3} "
              f"{row['latency_us']:>9.2f} {row['energy_uj']:>8.3f} "
              f"{row['mm2_ff']:>7.2f} {row['mm2_macro']:>8.2f} "
              f"{row['pins']:>5} {row['pin_bytes']:>6}  "
              f"{row['criteria']:>8}  {'yes' if row['exists'] else 'no'}")
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="ascii", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=list(rows_list[0]))
            writer.writeheader()
            writer.writerows(rows_list)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=Path("build/channels.csv"))
    args = parser.parse_args()
    table = list(rows())
    report(table, args.output)
    exists = [r for r in table if r["exists"]]
    print(f"\n{len(exists)} of {len(table)} configurations clear two criteria.")
    for entries in dict.fromkeys(r["entries"] for r in table):
        picked = [r for r in exists if r["entries"] == entries]
        if not picked:
            print(f"  {entries:>7} entries: no viable configuration")
        else:
            best = min(picked, key=lambda r: r["latency_us"])
            print(f"  {entries:>7} entries: N={best['channels']} W={best['width']} "
                  f"-> {best['latency_us']} us, {best['energy_uj']} uJ, {best['criteria']}")


if __name__ == "__main__":
    main()
