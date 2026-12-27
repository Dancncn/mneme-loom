"""Bit-level formats shared by the scheduler, the simulator driver and the RTL."""

from dataclasses import dataclass

from model.engine import Plan

# Largest first-beat latency and beat spacing for which a class is certified. Class
# 3 means unknown or out of range. Its zero guard rejects every real-time query.
GUARD = ((40, 1), (72, 2), (112, 4), (0, 0))


def plan_word(plan: Plan, pages: int = 0, certified: bool = False, bound: int = 0) -> int:
    if (plan.depth not in (1, 2, 4, 8) or plan.burst not in (2, 4, 8, 16)
            or plan.lanes not in (16, 32, 64) or plan.grouped not in (0, 1)
            or plan.depth * plan.burst > 64 or not 0 <= pages <= 28
            or not 0 <= bound < 65536 or type(certified) is not bool):
        raise ValueError("Invalid scan plan or field width")
    return (bound << 16 | certified << 13 | plan.grouped << 12
            | {64: 0, 32: 1, 16: 2}[plan.lanes] << 10
            | (2, 4, 8, 16).index(plan.burst) << 8 | (1, 2, 4, 8).index(plan.depth) << 5 | pages)


def table_index(sig: int, service: int, bucket: int) -> int:
    return sig << 5 | service << 3 | bucket


def bucket_of(uses: int) -> int:
    return max(uses, 1).bit_length() - 1


@dataclass
class Session:
    sig: int
    queries: list
    uses: int = 0                 # Expected number of queries told to the device.
    save: bool = False
    idle: int = 0                 # Idle cycles before the session command.


def service_class(latency) -> int:
    if latency is None or latency > 112:
        return 3
    return 0 if latency <= 40 else 1 if latency <= 72 else 2


def decode(word: int) -> tuple:
    """Plan, pages, certified flag and certified bound."""
    if (word & 0xc080 or (word >> 10 & 3) == 3 or (word & 31) > 28
            or (word & 0x360) == 0x360):
        return Plan(4, 16), 0, False, 0  # Mirrors the RTL invalid-write fallback.
    return Plan(1 << (word >> 5 & 3), 2 << (word >> 8 & 3), 64 >> (word >> 10 & 3),
                word >> 12 & 1), word & 31, bool(word >> 13 & 1), word >> 16
