"""E3's plan and gates. The runs themselves are `infer.py`, `judge.py` and `live.py`.

    VIRTUAL_ENV= uv run --project core python -m experiments.e3.run --plan
    VIRTUAL_ENV= uv run --project core python -m experiments.e3.run --check-gates [--run-id e3-...]

`--plan` (the default) prints every step with its questions, cluster runs, hours and money. It asks no model
and touches no cluster. `--check-gates` says whether the evaluation may start, and then prints the commands in
their order.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from experiments.common import gates
from experiments.e3.records import load_config, questions
from experiments.e3.session import CASES, load_case

REPO = Path(__file__).resolve().parents[2]
LANES: Final = (4, 5)
NO_FIX: Final = "no-fix"
COMMANDS: Final = """The commands, in this order, on the machine (experiments/e3/README.md, "On the machine"):
  P="uv run --project core python -m"; export VIRTUAL_ENV= KP_IMAGE_CACHE=kubepulse-image-cache:5000
  bash testbed/image-cache.sh up
  $P experiments.e3.live --run-id {id} --models ~/models
  $P experiments.e3.infer --run-id {id} --models ~/models
  $P experiments.e3.live --run-id {id} --planted --lanes 3
  $P experiments.e3.judge --run-id {id} --lanes 5
  $P experiments.summarize e3 results/e3/final/{id}
Each can be stopped and started again with the same id.
"""


@dataclass(frozen=True)
class Step:
    what: str
    version: str
    count: int
    unit: str
    hours: Mapping[int, float]  # by the number of lanes of the judge


def case_minutes(config: Mapping[str, Any]) -> dict[str, float]:
    """How long one run with a change takes, per case with a right fix: the mean of its reference runs. A case
    without any yet counts like the average one."""
    known = {}
    for registered in config["cases"]:
        if registered["fix"] and (CASES / registered["id"] / "case.yaml").is_file():
            minutes = load_case(CASES, registered["id"]).doc.get("minutes") or {}
            if with_fix := [float(v) for k, v in minutes.items() if k != NO_FIX]:
                known[registered["id"]] = statistics.mean(with_fix)
    average = statistics.mean(known.values())
    return {c["id"]: known.get(c["id"], average) for c in config["cases"] if c["fix"]}


def steps(config: Mapping[str, Any]) -> list[Step]:
    """The machine time of every part, from the estimates under `planning` in config.yaml."""
    p = {key: value["value"] for key, value in config["planning"].items()}

    def alone(hours: float) -> dict[int, float]:
        return dict.fromkeys(LANES, hours)

    def seconds(mode: str, which: str) -> float:
        kind = config["modes"][mode]["answer"]
        value = p[f"{kind}_{which}_s"]
        return float(value[mode] if isinstance(value, dict) else value)

    found, plan = [], list(questions(config))
    for request in config["requests"]:
        asked = [q for q in plan if q.request == request["id"]]
        if not asked or request["model"] is None:
            continue
        if request.get("live"):
            hours = len(asked) * p["live_run_min"] / 60
            found.append(Step(request["id"], request["version"], len(asked), "live runs", alone(hours)))
            continue
        share = p["second_model_share"] if request["model"] == "second" else 1.0
        spent = sum(
            seconds(mode, "first") + (len(request["seeds"]) - 1) * seconds(mode, "next")
            for _, mode in {(q.case, q.mode) for q in asked}
        )
        found.append(
            Step(request["id"], request["version"], len(asked), "answers", alone(share * spent / 3600))
        )
    repeat = config["repeat"]
    cases = sum(1 for c in config["cases"] if "A" in c["blocks"])
    again = cases * seconds(repeat["mode"], "first") / 3600
    found.append(Step(repeat["id"], "small", cases, "answers", alone(again)))
    planted = config["planted"]["kinds"] * config["planted"]["runs_per_kind"]
    side_by_side = planted * p["planted_run_min"] / 60 / p["planted_lanes"]
    found.append(Step("planted wrong picks", "small", planted, "live runs", alone(side_by_side)))

    minutes, share = case_minutes(config), 1 + config["judging"]["repeat_share"]
    for version, per_case in (("small", p["changes_per_case"]), ("full", p["changes_full_per_case"])):
        runs = {c["id"]: 0.0 for c in config["cases"] if c["fix"]}
        for registered in config["cases"]:
            if registered["fix"]:
                runs[registered["id"]] = sum(per_case[b] for b in registered["blocks"])
        total = share * sum(n * minutes[case] for case, n in runs.items()) / 60 * p["lane_loss"]
        count = math.ceil(share * sum(runs.values()))
        found.append(Step("different changes", version, count, "sandbox runs", {n: total / n for n in LANES}))
    return found


def plan_text(config: Mapping[str, Any]) -> str:
    price = config["planning"]["usd_per_hour"]["value"]
    head = "".join(f"{f'{n} lanes':>12}" for n in LANES)
    lines = ["E3 (RQ3): the plan. Nothing is asked and nothing is run here.", ""]
    both = dict.fromkeys(LANES, 0.0)
    for version, name in (("small", "Smaller version, runs first"), ("full", "Added by the larger version")):
        lines.append(f"{name:<44}{head}")
        part = [s for s in steps(config) if s.version == version]
        for s in part:
            hours = "".join(f"{s.hours[n]:>10.1f} h" for n in LANES)
            lines.append(f"  {s.what:<22}{s.count:>5} {s.unit:<14}{hours}")
        total = {n: sum(s.hours[n] for s in part) for n in LANES}
        both = {n: both[n] + total[n] for n in LANES}
        lines.append(f"  {'one after another':<42}" + "".join(f"{total[n]:>10.1f} h" for n in LANES))
        lines.append(f"  {'money':<42}" + "".join(f"{total[n] * price:>8.2f} USD" for n in LANES))
        lines.append("")
    lines.append(
        "Both versions: "
        + ", ".join(f"{both[n]:.0f} h and {both[n] * price:.0f} USD with {n} lanes" for n in LANES)
        + "."
    )
    lines += ["One machine with 8 CPUs and 32 GiB. The money is the machine alone, without its disk.", ""]
    lines.append("Where the estimates come from:")
    lines += [f"  {key}: {value['value']} ({value['basis']})" for key, value in config["planning"].items()]
    shown = ", ".join(f"{case} {m:.1f}" for case, m in case_minutes(config).items())
    lines.append(f"  minutes per sandbox run (measured, reference runs with a change): {shown}")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E3: the plan and the gates")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--plan", action="store_true", help="print the plan (default)")
    how.add_argument(
        "--check-gates", action="store_true", help="run the gates; print the commands if they pass"
    )
    parser.add_argument("--run-id", default=None, help="the id that the evaluation shall get")
    args = parser.parse_args(argv)
    if not args.check_gates:
        sys.stdout.write(plan_text(load_config()))
        return 0
    # Asking a model changes no cluster. The judge and the live runs check their own contexts.
    results = gates.run_gates(REPO, "E3", mutating=False, run_id=args.run_id)
    for g in results:
        sys.stdout.write(f"gate {g.name}: {'pass' if g.passed else 'FAIL'} - {g.detail}\n")
    if not all(g.passed for g in results):
        return 1
    sys.stdout.write("\n" + COMMANDS.format(id=args.run_id or "e3-YYYY-MM-DD"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
