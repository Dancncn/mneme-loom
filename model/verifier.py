"""Cycle certificates for the v0 engine and shared checks for the scan experiment.

The v1 entry point accepts exactly C1, C2 and C3. Only C2 has a measured v0
backend. Scan experiments have their own schema and cannot enter admit().
"""

import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "mneme.verifier/v1"
VERSION = "0.3.0"
EPSILON = 0.02
OPTIMAL, WITHIN, UNPROVEN, UNSAFE = (
    "CERTIFIED_OPTIMAL", "CERTIFIED_EPSILON", "UNCERTIFIED_QUALITY", "UNSAFE")
FIELDS = {"schema", "plan_id", "graph", "plan", "guard", "bounds", "witness", "replay",
          "verdict", "epsilon", "issued_at", "verifier_version", "evidence_hash"}


class Reject(Exception):
    """E100 unsupported graph, E200 unsafe or stale, E300 malformed certificate."""

    def __init__(self, code: str, reason: str):
        super().__init__(f"{code}: {reason}")
        self.code = code


def positive(value):
    return type(value) is int and value > 0


def classify(graph: list) -> dict:
    """Validate the complete operator and its shape before looking up a plan."""
    if not isinstance(graph, list) or len(graph) != 1 or not isinstance(graph[0], dict):
        raise Reject("E100", "expected a single reduction, broadcast dot or Top-1")
    node = graph[0]
    if set(node) == {"op", "m"} and node["op"] == "reduce" and positive(node["m"]):
        return {"class": "C1", "M": node["m"]}
    if (set(node) == {"op", "m", "n", "broadcast"} and node["op"] == "dot"
            and node["broadcast"] is True and positive(node["m"]) and positive(node["n"])):
        return {"class": "C2", "M": node["m"], "N": node["n"]}
    if (set(node) == {"op", "n", "k"} and node["op"] == "top"
            and positive(node["n"]) and positive(node["k"]) and node["k"] == 1):
        return {"class": "C3", "N": node["n"]}
    if (set(node) == {"op", "m", "n", "channels", "width"} and node["op"] == "scan"
            and all(positive(node[k]) for k in ("m", "n", "channels", "width"))):
        return {"class": "C4", "M": node["m"], "N": node["n"],
                "C": node["channels"], "W": node["width"]}
    raise Reject("E100", "malformed graph or operator outside the whitelist")


def comparisons_bound(n: int, ports: int) -> int:
    """C3. Each round eliminates at most min(ports, floor(n/2)) candidates."""
    if not positive(n) or not positive(ports):
        raise Reject("E100", "invalid tournament size")
    # Jump over rounds with all comparators busy, then halve the remaining pool.
    full = max(0, n // ports - 1)
    return full + (n - full * ports - 1).bit_length()


def closed_form_lb(graph, *, fetch=1, tile=16, lanes=1, ports=1, resident=False):
    """Whole-tile delivery, full compute slots even for a padded tail, no inter-dot overlap.

    fetch is ONE operand burst. C1 has a single stream. C2 has two streams
    (blocked) or one stream after preloading the shared operand (resident).
    """
    info = classify(graph)
    if info["class"] == "C3":
        return comparisons_bound(info["N"], ports)
    if info["class"] == "C4":
        return scan_bound(info["M"], info["N"], info["C"], info["W"])
    if not all(map(positive, (fetch, tile, lanes))):
        raise Reject("E100", "invalid pipeline geometry")
    blocks = (info["M"] + tile - 1) // tile
    compute = (tile + lanes - 1) // lanes
    transfer = fetch if resident or info["class"] == "C1" else 2 * fetch
    dot = transfer + max((blocks - 1) * transfer, (blocks - 1) * compute) + compute
    if info["class"] == "C1":
        return dot
    return 1 + (blocks * fetch if resident else 0) + info["N"] * dot


def v0_graph(uses):
    return [{"op": "dot", "m": 64, "n": uses, "broadcast": True}]


def v0_bound(latency: int, uses: int, resident: int) -> int:
    return closed_form_lb(v0_graph(uses), fetch=latency + 4, resident=resident)


def digest(value):
    encoded = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(encoded.encode()).hexdigest()


def hardware_hash(root=Path("."), *, scan=False) -> str:
    """Revoke on changes to the RTL, timing model, driver or relevant firmware."""
    paths = ["model/verifier.py"]
    if scan:
        paths += [str(p.relative_to(root).as_posix()) for p in root.glob("rtl/scan_*.sv")]
        paths += ["firmware/scan.S", "vendor/picorv32/picorv32.v", "tb/tb_scan_soc.sv",
                  "model/engine.py", "model/retrieval.py", "model/encoding.py",
                  "model/scan_bounds.py", "bench/simulate.py", "bench/certify.py"]
    else:
        paths += ["rtl/dot64.sv", "rtl/dot64_mem.sv", "tb/tb_dot64_mem.sv", "bench/report.py"]
    identity = hashlib.sha256()
    for name in sorted(paths):
        data = (root / name).read_bytes().replace(b"\r\n", b"\n")
        identity.update(name.encode() + b"\0" + data)
    return "sha256:" + identity.hexdigest()


def replay_evidence(model, measured, hardware):
    if not model or not measured:
        raise Reject("E200", "empty timing replay")
    sim, rtl = digest(model), digest(measured)
    return {"sim_hash": sim, "rtl_hash": rtl, "match": sim == rtl, "hardware": hardware}


def _sha256(value):
    return (isinstance(value, str) and len(value) == 71 and value.startswith("sha256:")
            and all(c in "0123456789abcdef" for c in value[7:]))


def replay_ok(replay):
    if (not isinstance(replay, dict) or set(replay) != {"match", "sim_hash", "rtl_hash", "hardware"}
            or type(replay["match"]) is not bool
            or not all(_sha256(replay[key]) for key in ("sim_hash", "rtl_hash", "hardware"))):
        raise Reject("E300", "invalid replay evidence")
    return replay["match"] and replay["sim_hash"] == replay["rtl_hash"]


def _quality(gap):
    return OPTIMAL if gap == 0 else WITHIN if gap <= EPSILON else UNPROVEN


def issue(schema, graph, plan, guard, ub, lb, witness, replay, broken=None):
    """Serialize the result of a bound calculation. Only the typed loaders admit it."""
    if not positive(lb) or not positive(ub) or lb > ub:
        raise Reject("E200", "inconsistent cycle bounds")
    gap = (ub - lb) / ub
    safe = replay_ok(replay) and broken is None
    record = {
        "schema": schema, "plan_id": digest([schema, graph, plan, guard]),
        "graph": graph, "plan": plan, "guard": guard,
        "bounds": {"ub_cycles": ub, "lb_cycles": lb, "gap": gap, "ub_energy_pj": None},
        "witness": witness, "replay": replay, "verdict": _quality(gap) if safe else UNSAFE,
        "epsilon": EPSILON, "issued_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "verifier_version": VERSION,
    }
    # Detect accidental edits in transit. This checksum does not authenticate the issuer.
    record["evidence_hash"] = digest(record)
    return record


def validate(record, schema, hardware, realtime=True):
    """Check shared fields before the backend checks its graph, plan and guard."""
    if (not isinstance(record, dict) or set(record) != FIELDS or record["schema"] != schema
            or record["verifier_version"] != VERSION or record["epsilon"] != EPSILON):
        raise Reject("E300", "missing, unknown or outdated fields")
    if not replay_ok(record["replay"]) or record["replay"]["hardware"] != hardware:
        raise Reject("E200", "replay drift or changed hardware, revoke the certificate set")
    try:
        issued = record["issued_at"]
        if not issued.endswith("Z"):
            raise ValueError("timestamp must be UTC")
        datetime.fromisoformat(issued[:-1])
        bounds = record["bounds"]
        ub, lb, gap = bounds["ub_cycles"], bounds["lb_cycles"], bounds["gap"]
        if (set(bounds) != {"ub_cycles", "lb_cycles", "gap", "ub_energy_pj"}
                or not positive(lb) or not positive(ub) or lb > ub
                or type(gap) is not float or gap != (ub - lb) / ub
                or bounds["ub_energy_pj"] is not None):
            raise ValueError("invalid bounds")
        witness = record["witness"]
        if (set(witness) != {"method", "expression", "derivation"}
                or not all(isinstance(v, str) and v for v in witness.values())):
            raise ValueError("invalid witness")
        ident = digest([schema, record["graph"], record["plan"], record["guard"]])
        checksum = digest({k: v for k, v in record.items() if k != "evidence_hash"})
        if ident != record["plan_id"] or checksum != record["evidence_hash"]:
            raise ValueError("certificate content was altered")
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError) as error:
        raise Reject("E300", str(error)) from error
    if record["verdict"] == UNSAFE:
        raise Reject("E200", "unsafe plan")
    if record["verdict"] != _quality(gap):
        raise Reject("E300", "incorrect quality claim")
    if realtime and record["verdict"] == UNPROVEN:
        raise Reject("E200", "unproven quality in real-time mode")


def _v0_fields(latency, uses, resident):
    if (not positive(latency) or latency > 255 or not positive(uses) or uses > 255
            or type(resident) is not int or resident not in (0, 1)):
        raise Reject("E100", "unsupported v0 plan")
    graph = {**classify(v0_graph(uses)), "dtype": "int8"}
    plan = {"resident": resident, "tile": 16, "depth": 2}
    guard = {"tile_fetch_cycles": {"min": 5, "max": latency + 4}, "lanes": 1,
             "clock_mhz": {"min": 100, "max": 100}, "constant_latency": True,
             "request_stalls": 0, "response_gaps": 0}
    witness = {"method": "closed_form",
               "expression": "1 + preload + N * (F + max(3 * F, 48) + 16)",
               "derivation": "B = L+4; preload = 4*B, F = B" if resident else
                             "B = L+4; preload = 0, F = 2*B"}
    return graph, plan, guard, witness


def certify(latency, uses, resident, oracle, replay, broken=None):
    """C2 worst case for constant L in [1, latency], conditional on this path."""
    graph, plan, guard, witness = _v0_fields(latency, uses, resident)
    ub = oracle(latency, uses, resident)["cycles"]
    lb = v0_bound(latency, uses, resident)
    return issue(SCHEMA, graph, plan, guard, ub, lb, witness, replay, broken)


def admit(record, hardware, *, latency, uses, deadline, clock_mhz=100, lanes=1,
          request_stalls=0, response_gaps=0, realtime=True):
    """Return the v0 path bit only for a matching task and a sufficient deadline."""
    validate(record, SCHEMA, hardware, realtime)
    try:
        limit = record["guard"]["tile_fetch_cycles"]["max"] - 4
        n, mode = record["graph"]["N"], record["plan"]["resident"]
        expected = _v0_fields(limit, n, mode)
        actual = tuple(record[k] for k in ("graph", "plan", "guard", "witness"))
        if digest(expected) != digest(actual):
            raise Reject("E300", "invalid v0 graph, plan, guard or witness")
    except (KeyError, TypeError) as error:
        raise Reject("E300", "invalid v0 fields") from error
    ub = record["bounds"]["ub_cycles"]
    if not record["bounds"]["lb_cycles"] == v0_bound(limit, n, mode) == ub:
        raise Reject("E300", "v0 bounds inconsistent with the plan")
    if (not all(map(positive, (latency, uses, clock_mhz, lanes, deadline)))
            or latency > limit or uses != n or lanes != 1 or clock_mhz != 100
            or request_stalls != 0 or response_gaps != 0 or ub > deadline):
        raise Reject("E200", "v0 guard or deadline violated")
    return mode


# ---- v2: one query broadcast to N channels (docs/channels-v2.md) -----------


def scan_bound(m: int, n: int, channels: int, width: int) -> int:
    """C4. Each channel streams its share of the corpus at W bytes per cycle,
    then one command cycle and ceil(log2 C) merge stages follow.

    With m = width (one vector per cycle per channel) and n = channels * vecs,
    this reduces to vecs + ceil(log2 channels) + 1, which is the latency the
    RTL in rtl/scan_channels.sv actually takes.
    """
    if not all(map(positive, (m, n, channels, width))):
        raise Reject("E100", "invalid scan shape")
    stream = math.ceil(m * n / (channels * width))
    return stream + (channels - 1).bit_length() + 1


def _scan_fields(m: int, n: int, channels: int, width: int):
    info = classify([{"op": "scan", "m": m, "n": n, "channels": channels, "width": width}])
    graph = {**info, "dtype": "int8"}
    plan = {"channels": channels, "width": width, "lanes": width, "single_query": True}
    guard = {"channels": channels, "width": width,
             "per_channel_bytes": math.ceil(m * n / channels),
             "clock_mhz": {"min": 100, "max": 100}, "single_query": True}
    witness = {"method": "closed_form",
               "expression": "ceil(M*N/(C*W)) + ceil(log2 C) + 1",
               "derivation": "C-way split scan, one command cycle, log2 C merge stages"}
    return graph, plan, guard, witness


def certify_scan(m, n, channels, width, replay, ub=None, broken=None):
    """C4 certificate. The v2 engine realises the bound exactly, so ub defaults
    to lb; pass a measured ub to record slack."""
    graph, plan, guard, witness = _scan_fields(m, n, channels, width)
    lb = scan_bound(m, n, channels, width)
    return issue(SCHEMA, graph, plan, guard, lb if ub is None else ub, lb,
                 witness, replay, broken)


def admit_scan(record, hardware, *, m, n, channels, width, deadline,
               clock_mhz=100, realtime=True):
    """Return True only for a matching scan shape and a sufficient deadline."""
    validate(record, SCHEMA, hardware, realtime)
    expected = _scan_fields(m, n, channels, width)
    actual = tuple(record[k] for k in ("graph", "plan", "guard", "witness"))
    if digest(expected) != digest(actual):
        raise Reject("E300", "invalid scan graph, plan, guard or witness")
    if record["bounds"]["lb_cycles"] != scan_bound(m, n, channels, width):
        raise Reject("E300", "scan bound inconsistent with the plan")
    if (not all(map(positive, (m, n, channels, width, deadline)))
            or clock_mhz != 100 or record["bounds"]["ub_cycles"] > deadline):
        raise Reject("E200", "scan guard or deadline violated")
    return True
