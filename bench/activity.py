"""Relative switching activity from a VCD, as a proxy for dynamic energy.

Counts bit toggles of every register in the engine, RAM output registers
included, and of the external data bus. No capacitance is applied, so numbers
only compare runs of this same netlist on the same queries.
"""

import json
import re

from bench.simulate import FIXED, ROOT, Setup, check, predict, simulate, write_inputs
from model import scheduler as S
from model.engine import Plan
from model.retrieval import corpus


def toggles(path) -> dict:
    groups, scope = {}, []
    names = {}
    with path.open(encoding="ascii") as source:
        for line in source:
            if line.startswith("$scope"):
                scope.append(line.split()[2])
            elif line.startswith("$upscope"):
                scope.pop()
            elif line.startswith("$var"):
                _, kind, width, code, name = line.split()[:5]
                if name == "mem_rsp_data":
                    names[code] = "external_bus"
                elif kind == "reg" and code not in names:
                    names[code] = ("array" if "array" in scope else
                                   "sorters" if "sorters" in scope else
                                   "ram_outputs" if name == "rdata" else "control")
            elif line.startswith("$enddefinitions"):
                break
        last = {}
        for line in source:
            if line[0] == "b":
                value, code = line[1:].split()
            elif line[0] in "01xz":
                value, code = line[0], line[1:].strip()
            else:
                continue
            group = names.get(code)
            if group is None:
                continue
            number = int(re.sub("[xz]", "0", value), 2)
            groups[group] = groups.get(group, 0) + (number ^ last.get(code, 0)).bit_count()
            last[code] = number
    return groups


def query_cycles(events) -> int:
    """Charge session setup to its first query, as in bench.retrieval.collect."""
    opened = None
    cycles = 0
    for event in events:
        if event["kind"] == "s":
            opened = event["bell"]
        else:
            cycles += event["last"] - (event["bell"] if opened is None else opened)
            opened = None
    return cycles


def main() -> None:
    collections, base = corpus()
    train, base = S.sessions(collections, 60, 1, base)
    pages = S.templates(S.visit_counts(collections, train))
    work, _ = S.sessions(collections, 6, 21, base, idle=(0, 0))
    count = sum(len(s.queries) for s in work)
    report = {"queries": count}
    for name, setup in (("double_buffer", Setup(FIXED, Plan(2, 4))),
                        ("deep_prefetch", Setup(FIXED, Plan(4, 16))),
                        ("lanes_16", Setup(FIXED, Plan(4, 16, 16))),
                        ("resident", Setup(FIXED, Plan(4, 16), 28, templates=pages))):
        directory = ROOT / "activity" / name
        write_inputs(directory, collections, work, setup)
        events, results = simulate(directory, "+dump")
        check(collections, work, events, results,
              predict(collections, work, setup, 2, events[0])[0])
        groups = toggles(directory / "engine.vcd")
        (directory / "engine.vcd").unlink()
        total = sum(groups.values())
        cycles = query_cycles(events)
        # The VCD also covers reset and the one-time programming of the device.
        boot = events[0]["bell"] - work[0].idle
        report[name] = {"toggles": groups, "total": total, "cycles": cycles, "boot_cycles": boot}
        print(f"{name:14} {total / count:10.0f} toggles/query  {cycles / count:7.1f} cycles/query  "
              + "  ".join(f"{k} {v / count:.0f}" for k, v in sorted(groups.items())))
    (ROOT / "activity.json").write_text(json.dumps(report, indent=1) + "\n")


if __name__ == "__main__":
    main()
