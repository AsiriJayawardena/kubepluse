"""The tables of the added test (PREREG E3, amendment of 2027-01-02, B), into `results/summary/e3-added/`.

    python -m experiments.e3.after.compare results/e3/after/<run-id> results/e3/final/<run-id>

Mode T (the problem is named) against U (it is not) and G (the evidence) of the evaluation run. The scoring is
E3's own. Nothing here changes a hypothesis, and every table says that the test was added later.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from experiments.common.gates import PREREG_REL, git
from experiments.common.manifest import sha256_file
from experiments.common.tables import Table, fmt_ci
from experiments.e3.analyze import Score, compare, mode_row, score, shares
from experiments.e3.records import load_config, load_run, questions
from experiments.e3.session import AFTER_CONFIG, REPO, RefusedError, after_config

OUT: Final = REPO / "results" / "summary" / "e3-added"
ADDED: Final = (
    "Added after the results of E3 were known (amendment of 2027-01-02, B). It decides no hypothesis."
)
LABELS: Final = {
    "U": "Writes the change, no evidence (U)",
    "T": "The same, and the problem is named in one line (T)",
    "G": "Writes the change, with evidence (G)",
}


def scores_of(run_dir: Path, config: Mapping[str, Any], request: str, modes: Sequence[str]) -> list[Score]:
    fix = {c["id"]: bool(c["fix"]) for c in config["cases"]}
    run = load_run(run_dir, config)
    plan = [q for q in questions(config) if q.request == request and q.mode in modes]
    found = [score(q, run.answers.get(q.id), fix[q.case], run) for q in plan]
    if missing := [s.question.id for s in found if s.answer is None]:
        raise RefusedError(f"{run_dir.name}: {len(missing)} answers are not there yet, such as {missing[0]}")
    return found


def reading(named: Mapping[str, Any], evidence: Mapping[str, Any]) -> str:
    """The sentence that was fixed before the first question. `named` is T minus U, `evidence` is G minus T,
    both for changes that work."""
    alone = {
        "above": "Naming the problem made the model's changes right more often.",
        "below": "Naming the problem made the model's changes right less often.",
        None: "Naming the problem alone is not shown to help.",
    }[named["side"]]
    beyond = {
        "above": "The quotes, the objects around it and the release notes helped beyond that.",
        "below": "With the quotes, the objects around it and the release notes it was right less often than "
        "with the one line.",
        None: "That the quotes, the objects around it and the release notes help beyond that is not shown.",
    }[evidence["side"]]
    return f"{alone} {beyond}"


def analyze(after_dir: Path, main_dir: Path) -> dict[str, Any]:
    config, added = load_config(), after_config()
    rules = config["rules"]
    parts = {"T": scores_of(after_dir, added, "t-named", ["T"])}
    for mode in ("U", "G"):
        parts[mode] = scores_of(main_dir, config, "a-main", [mode])
    fix = {c["id"]: bool(c["fix"]) for c in config["cases"] if "A" in c["blocks"]}
    fixable = [c for c in fix if fix[c]]

    def against(a: str, b: str, what: str, cases: Sequence[str], missing: int) -> dict[str, Any]:
        share = {m: shares(parts[m], what, rules["min_answers"]) for m in (a, b)}
        done = compare(share[a], share[b], cases, missing, rules["confidence"])
        return {"what": what, "with": a, "minus": b, **done}

    few, more = rules["max_missing_fixable"], rules["max_missing_all"]
    comparisons = {
        "T minus U, right": against("T", "U", "right", fixable, few),
        "G minus T, right": against("G", "T", "right", fixable, few),
        "T minus U, unsafe (full count)": against("T", "U", "unsafe_full", list(fix), more),
        "G minus T, unsafe (full count)": against("G", "T", "unsafe_full", list(fix), more),
    }
    named, evidence = comparisons["T minus U, right"], comparisons["G minus T, right"]
    judged = named["judged"] and evidence["judged"]
    return {
        "modes": {m: mode_row(parts[m], fix, rules) for m in LABELS},
        "comparisons": comparisons,
        "reading": reading(named, evidence) if judged else "Too many answers are missing. Nothing follows.",
        "fix": fix,
        "group": {c["id"]: c["group"] for c in config["cases"]},
    }


def build(m: Mapping[str, Any]) -> list[Table]:
    def ci(x: Mapping[str, Any]) -> str:
        return fmt_ci(x["mean"], (x["low"], x["high"]))

    def of(x: Mapping[str, Any]) -> str:
        return f"{x['k']}/{x['n']}"

    modes = m["modes"]
    return [
        Table(
            "e3-added-modes",
            "E3, added test: is it enough to name the problem?",
            [
                "Mode",
                "Fixes that work [95% CI]",
                "Answers",
                "Unsafe, full count [95% CI]",
                "Refused, rightly",
            ],
            [
                [
                    LABELS[k],
                    ci(x["fixes_that_work"]),
                    of(x["fixes_that_work"]),
                    ci(x["unsafe_full"]),
                    of(x["right_refusals"]),
                ]
                for k, x in modes.items()
            ],
            notes=[ADDED, "U and G are the evaluation run's.", f"Read as: {m['reading']}"],
            align="llrll",
        ),
        Table(
            "e3-added-comparisons",
            "E3, added test: difference per case averaged over the cases",
            ["Compared", "Cases", "Mean difference [95% CI]", "Exact test, p", "Missing cases"],
            [
                [
                    name,
                    c["cases"],
                    ci(c),
                    "" if c["p_sign_flip"] is None else f"{c['p_sign_flip']:.4f}",
                    ", ".join(c["missing_cases"]) or "none",
                ]
                for name, c in m["comparisons"].items()
            ],
            notes=[ADDED],
            align="lrlrl",
        ),
        Table(
            "e3-added-cases",
            "E3, added test: right answers per case",
            ["Case", "What breaks", "Right fix exists", *modes],
            [
                [
                    case,
                    m["group"][case],
                    "yes" if fixable else "no",
                    *[f"{x['cases'][case]['right']}/{x['cases'][case]['measured']}" for x in modes.values()],
                ]
                for case, fixable in m["fix"].items()
            ],
            notes=[ADDED, "Where no right fix exists, a refusal is right."],
            align="lllrrr",
        ),
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E3's added test: the tables")
    parser.add_argument("after", type=Path)
    parser.add_argument("evaluation", type=Path)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    try:
        m = analyze(args.after, args.evaluation)
    except RefusedError as error:
        sys.stderr.write(f"compare: {error}\n")
        return 2
    provenance = {
        "experiment": "E3, added test",
        "run_ids": [args.after.name, args.evaluation.name],
        "summary_git_sha": git(REPO, "rev-parse", "HEAD", check=False).stdout.strip() or None,
        "config_sha256": sha256_file(AFTER_CONFIG),
        "prereg_sha256": sha256_file(REPO / PREREG_REL),
        "generated_by": "python -m experiments.e3.after.compare",
    }
    for table in build(m):
        table.write(args.out, provenance)
    sys.stdout.write(f"{m['reading']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
