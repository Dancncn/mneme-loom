"""Issue or recheck the v0 PR #3 certificates against a complete RTL replay."""

import argparse
import json
import random
import time
from pathlib import Path

from bench.report import expected_counts, read_samples
from model import verifier as V
from model.plans import LATENCIES, fit

SAMPLES = 100_000


def replay_grid(path):
    try:
        samples = read_samples(path)
    except (ValueError, KeyError, TypeError) as error:
        raise V.Reject("E200", f"revoke v0 certificate set, replay failed: {error}") from error
    keys = sorted(samples)
    fields = tuple(expected_counts(*keys[0]))
    model = [(k, [expected_counts(*k)[f] for f in fields]) for k in keys]
    actual = [(k, [samples[k][f] for f in fields]) for k in keys]
    return samples, V.replay_evidence(model, actual, V.hardware_hash())


def check_set(certificates, samples, replay):
    """A single bad replay or missing row prevents using the entire table."""
    if not isinstance(certificates, list) or len(certificates) != len(samples):
        raise V.Reject("E300", "incomplete v0 certificate set")
    if not V.replay_ok(replay):
        raise V.Reject("E200", "revoke all v0 certificates after replay drift")
    for key, certificate in zip(sorted(samples), certificates):
        latency, uses, mode = key
        selected = V.admit(certificate, replay["hardware"], latency=latency, uses=uses,
                           deadline=samples[key]["cycles"])
        if (certificate["replay"] != replay or selected != mode
                or certificate["guard"]["tile_fetch_cycles"]["max"] != latency + 4
                or certificate["bounds"]["ub_cycles"] != samples[key]["cycles"]):
            raise V.Reject("E200", f"certificate does not match active replay at {key}")


def search(latency, uses, mode, bound):
    """Exhaust the constant-latency guard, then sample it with replacement.

    Independent event recurrence: a slot may be filled again after its previous
    compute finishes. Input bytes never affect this machine's timing.
    """
    def cost(delay):
        burst = delay + 4
        bus = 0
        done = [0, 0]
        for tile in range(4):
            bus = max(bus, done[tile % 2]) + burst * (1 if mode else 2)
            done[tile % 2] = max(bus, max(done)) + 16
        return 1 + (4 * burst if mode else 0) + uses * max(done)

    costs = [cost(delay) for delay in range(1, latency + 1)]
    rng = random.Random((latency << 16) | (uses << 1) | mode)
    worst = max(max(costs), max(rng.choices(costs, k=SAMPLES)))
    return None if worst <= bound else {"cycles": worst, "bound": bound}


def run(measurements, directory, check_only=False):
    samples, replay = replay_grid(measurements)
    path = directory / "certificates.json"
    if check_only:
        check_set(json.loads(path.read_text(encoding="ascii")), samples, replay)
        print(f"PASS: all {len(samples)} v0 certificates match the current RTL and replay")
        return
    plans = fit(measurements)
    records, timings = [], []
    fastest = tight = selected = original_matches = original_over = 0
    for key in sorted(samples):
        latency, uses, mode = key
        measured = samples[key]["cycles"]
        broken = search(*key, measured)
        start = time.perf_counter_ns()
        cert = V.certify(*key, expected_counts, replay, broken)
        timings.append(time.perf_counter_ns() - start)
        if cert["verdict"] != V.OPTIMAL:
            raise V.Reject("E200", f"failed to reproduce {key}: {broken or cert['verdict']}")
        records.append(cert)
        tight += cert["bounds"]["lb_cycles"] == measured
        fastest += measured <= samples[latency, uses, 1 - mode]["cycles"]
        # The batch half of the actual plan ROM, including N > 16 slot saturation.
        bit = LATENCIES.index(latency) * 16 + min(uses, 16) - 1
        if ((plans.bits >> bit) & 1) == mode:
            if measured > samples[latency, uses, 1 - mode]["cycles"]:
                raise V.Reject("E200", f"ROM chose a slower path at {key}")
            selected += 1
        # Audit the original common-fetch interpretation of section 6.2.
        burst = latency + 4
        original = 1 + 4 * burst + uses * (burst + max(3 * burst, 48) + 16)
        original_matches += original == measured
        original_over += original > measured
    check_set(records, samples, replay)
    p99_us = sorted(timings)[int(0.99 * len(timings))] / 1000
    if p99_us > 1000:
        raise RuntimeError(f"V3 failed: v0 certificate p99 {p99_us:.1f} us")
    results = {"points": len(records), "path_tight": tight, "fastest_including_ties": fastest,
               "batch_rom_fastest": selected, "original_matches": original_matches,
               "original_above_feasible": original_over, "closed_form_p99_us": p99_us,
               "exhaustive_guard_points": sum(k[0] for k in samples),
               "samples_per_certificate": SAMPLES, "replay": replay}
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records, indent=1) + "\n", encoding="ascii")
    check_set(json.loads(path.read_text(encoding="ascii")), samples, replay)
    (directory / "report.json").write_text(json.dumps(results, indent=2) + "\n", encoding="ascii")
    print(f"PASS: {tight}/{len(records)} path bounds tight, {fastest} fastest including ties, "
          f"batch ROM {selected}/{len(samples)//2}, p99 {p99_us:.1f} us, "
          f"{SAMPLES} samples per guard")
    print(f"Original C2 as written: {original_matches} equal, {original_over} above feasible")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify existing certificates only")
    args = parser.parse_args()
    run(Path("build/measurements.csv"), Path("build/verifier"), args.check)
