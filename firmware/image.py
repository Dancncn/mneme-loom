"""Pack a flat binary into the big-endian word image the ROM $readmemh expects.

``objcopy -O verilog --verilog-data-width=4`` prints bytes in memory order, so
the hex text differs between binutils releases. Packing the binary here keeps
``build/firmware.hex`` identical for every toolchain.
"""

import argparse
import sys
from pathlib import Path

WORDS_PER_LINE = 4


def to_hex(raw: bytes) -> str:
    if len(raw) % 4:
        raise ValueError(f"binary length {len(raw)} is not a multiple of 4")
    words = [int.from_bytes(raw[i:i + 4], "little") for i in range(0, len(raw), 4)]
    lines = ["@00000000"]
    for start in range(0, len(words), WORDS_PER_LINE):
        lines.append(" ".join(f"{w:08X}" for w in words[start:start + WORDS_PER_LINE]))
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("hex", type=Path)
    args = parser.parse_args(argv)
    text = to_hex(args.binary.read_bytes())
    args.hex.parent.mkdir(parents=True, exist_ok=True)
    args.hex.write_bytes(text.encode("ascii"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))