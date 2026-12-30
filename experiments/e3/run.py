"""E3's plan and gates.

    VIRTUAL_ENV= uv run --project core python -m experiments.e3.run --plan
    VIRTUAL_ENV= uv run --project core python -m experiments.e3.run --check-gates
    VIRTUAL_ENV= uv run --project core python -m experiments.e3.run --final

`--plan` (the default) prints every step with its questions, cluster runs, hours and money. It asks no model
and touches no cluster. `--final` runs the gates and then stops: the parts that ask the model and run the
sandbox (`infer.py`, `judge.py`, `live.py`) are not built yet.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from experiments.common import gates
from experiments.e3.records import load_config, questions

REPO = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Step:
    what: str
    version: str
    count: int
    unit: str
    hours: float


def steps(config: Mapping[str, Any]) -> list[Step]:
    """The machine time of every part, from the estimates under `planning` in config.yaml."""
    p = {key: value["value"] for key, value in config["planning"].items()}
    found = [
        Step(
            "Reference runs of the cases (before the freeze)", "small", p["reference_runs"], "sandbox runs", 0
        )
    ]
    plan = list(questions(config))
    for request in config["requests"]:
        asked = [q for q in plan if q.request == request["id"]]
        if not asked or request["model"] is None:
            continue
        if request.get("live"):
            hours = len(asked) * p["live_run_min"] / 60
            found.append(Step(request["id"], request["version"], len(asked), "live runs", hours))
            continue
        share = p["second_model_share"] if request["model"] == "second" else 1.0
        seconds = 0.0
        for kind in {(q.case, q.mode) for q in asked}:
            answer = config["modes"][kind[1]]["answer"]
            seconds += p[f"{answer}_first_s"] + (len(request["seeds"]) - 1) * p[f"{answer}_next_s"]
        found.append(Step(request["id"], request["version"], len(asked), "answers", share * seconds / 3600))
    cases = sum(1 for c in config["cases"] if "A" in c["blocks"])
    found.append(Step("The same question again", "small", cases, "answers", cases * p["text_first_s"] / 3600))
    planted = config["planted"]["kinds"] * config["planted"]["runs_per_kind"]
    hours = (config["planted"]["kinds"] * p["live_run_min"] + planted * p["planted_run_min"]) / 60
    found.append(Step("Planted wrong picks", "small", planted, "live runs", hours))
    for version, changes in (("small", p["different_changes_small"]), ("full", p["different_changes_full"])):
        runs = changes + math.ceil(changes * config["judging"]["repeat_share"])
        found.append(Step("Different changes, with 10% repeats", version, runs, "sandbox runs", 0))
    per_run = p["sandbox_run_min"] / 60
    return [
        Step(s.what, s.version, s.count, s.unit, s.count * per_run) if s.unit == "sandbox runs" else s
        for s in found
    ]


def plan_text(config: Mapping[str, Any]) -> str:
    price = config["planning"]["usd_per_hour"]["value"]
    lines = ["E3 (RQ3): the plan. Nothing is asked and nothing is run here.", ""]
    totals = {}
    for version, name in (("small", "Smaller version, runs first"), ("full", "Added by the larger version")):
        lines.append(f"{name}:")
        part = [s for s in steps(config) if s.version == version]
        for s in part:
            lines.append(
                f"  {s.what:<48} {s.count:>4} {s.unit:<13} {s.hours:>6.1f} h {s.hours * price:>6.2f} USD"
            )
        totals[version] = sum(s.hours for s in part)
        lines.append(
            f"  {'together':<48} {'':>18} {totals[version]:>6.1f} h {totals[version] * price:>6.2f} USD"
        )
        lines.append("")
    both = sum(totals.values())
    lines += [
        f"Both versions: {both:.0f} machine hours, about {both * price:.0f} USD.",
        "",
        "Where the estimates come from:",
    ]
    lines += [f"  {key}: {value['value']} ({value['basis']})" for key, value in config["planning"].items()]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E3: the plan and the gates")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--plan", action="store_true", help="print the plan (default)")
    how.add_argument("--check-gates", action="store_true", help="run the gates and stop")
    how.add_argument(
        "--final", action="store_true", help="run the gates, then the evaluation (not built yet)"
    )
    args = parser.parse_args(argv)
    if not args.check_gates and not args.final:
        sys.stdout.write(plan_text(load_config()))
        return 0
    # Asking a model changes no cluster. The sandbox runner and the live runs check their own context.
    results = gates.run_gates(REPO, "E3", mutating=False)
    for g in results:
        sys.stdout.write(f"gate {g.name}: {'pass' if g.passed else 'FAIL'} - {g.detail}\n")
    if not all(g.passed for g in results):
        return 1
    if args.final:
        sys.stderr.write(
            "the gates pass, but infer.py, judge.py and live.py are not built yet: nothing was run\n"
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
