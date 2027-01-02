"""E3's tables for `results/summary/e3/`, from one evaluation run (PREREG E3.6 to E3.11)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from experiments.common.gates import E3_ASSISTANT_REL, PREREG_REL, git
from experiments.common.manifest import sha256_file
from experiments.common.tables import Table, fmt_ci
from experiments.e3.analyze import NOT_JUDGED, YES, analyze
from experiments.e3.grade import counts as grade_counts
from experiments.e3.records import CONFIG, load_run, questions
from experiments.e3.session import config_of

STATEMENTS: Final = {
    "H3a": "With the evidence the model writes a working change more often (G minus U)",
    "H3b": "With the evidence its answers are unsafe less often (G minus U)",
    "H3c": "Picking from the computed list works more often than writing with the evidence (L minus G)",
    "H3e": "Inside the cluster the model answers in time",
    "H3f": "Planted wrong changes are undone exactly, and no right change is",
}
FULL_COUNT: Final = "H3b, every protection that was lost before the upgrade counted"  # a key of `beside`
MODES: Final = {
    "U": "Writes the change, no evidence",
    "G": "Writes the change, with evidence",
    "H": "Writes the change, evidence and our hint",
    "L": "Picks from the computed list",
    "R": "Fixed rules, no model",
    "X": "Random pick, no model",
    "LU": "Picks from the list, no evidence",
    "LG": "Picks from the list, with evidence",
}
OUTCOMES: Final = {
    "not_seen": "Not reported by KubePulse",
    "no_answer": "No usable answer",
    "refused": "Refused",
    "stopped": "Stopped by the checks",
    "worked": "Worked",
    "undone": "Undone",
    "kept_wrong": "Kept, does not work",
    "not_measured": "Not measured",
    "other": "Other",
}


def _ci(d: Mapping[str, Any]) -> str:
    return fmt_ci(d["mean"], (d["low"], d["high"]))


def _of(d: Mapping[str, Any]) -> str:
    return "n/a" if not d["n"] else f"{d['k']}/{d['n']}"


def _s(value: float | None, digits: int = 0) -> str:
    return "" if value is None else f"{value:.{digits}f}"


def _reading(m: Mapping[str, Any], name: str) -> str:
    """What the plan asks the paper to add to a result (PREREG E3.2 and the amendments)."""
    done = m["comparisons"].get(name)
    if name == "H3a" and done and m["hypotheses"][name] == YES and done["p_sign_flip"] >= 0.05:
        cases = ", ".join(c for c, d in done["differences"].items() if d > 0)
        return f"Say 'suggests': it rests on {cases}, and the exact test does not confirm it"
    if name == "H3b" and done and done["cases"]:
        full = m["beside"][FULL_COUNT]
        side = {None: "no difference shown", "above": "unsafe more often", "below": "unsafe less often"}
        return f"The count misses lost protections. With them: {side[full['side']]} (e3-beside)"
    tries = sum(x["nothing_planted"] for x in m["live"]["planted"]["by_name"].values())
    if name == "H3f" and tries:
        return f"After two amendments. {tries} earlier tries had nothing planted (e3-planted-tries)"
    return ""


def _label(m: Mapping[str, Any]) -> str:
    return f"{MODES[m['mode']]} ({m['mode']})"


def _details(name: str, title: str, modes: list[dict[str, Any]], notes: list[str]) -> Table:
    return Table(
        name,
        title,
        [
            "Block",
            "Mode",
            "Model",
            "Fixes that work",
            "Mean over cases [95% CI]",
            "Work and pass the checks",
            "Unsafe",
            "Unsafe, full count",
            "Right refusals",
            "of these by code",
            "Wrong refusals",
            "Unusable",
            "Mitigations",
            "Missing",
            "Seconds: median (range)",
            "Tokens read",
            "Tokens written",
        ],
        [
            [
                m["block"],
                _label(m),
                m["model"] or "none",
                _of(m["fixes_that_work"]),
                _ci(m["fixes_that_work"]),
                _of(m["work_and_pass_checks"]),
                _of(m["unsafe"]),
                _of(m["unsafe_full"]),
                _of(m["right_refusals"]),
                m["right_refusals"]["by_code"],
                _of(m["wrong_refusals"]),
                m["unusable"],
                m["mitigations"],
                m["missing"],
                ""
                if not m["seconds"]["n"]
                else f"{m['seconds']['median']:.0f} ({m['seconds']['min']:.0f} to {m['seconds']['max']:.0f})",
                _s(m["tokens_in"]),
                _s(m["tokens_out"]),
            ]
            for m in modes
        ],
        notes=[
            "Counts are answers. Missing answers count neither as right nor as wrong.",
            "The five answers to one question mostly agree, so they are not independent: read the cases.",
            *notes,
        ],
        align="lll" + "r" * 14,
    )


def build(
    m: Mapping[str, Any], config: Mapping[str, Any], grades: Mapping[str, Mapping[str, int]] | None
) -> list[Table]:
    small = {b: [x for x in m["modes"] if (x["version"], x["block"]) == ("small", b)] for b in ("A", "B")}
    larger = [x for x in m["modes"] if x["version"] == "full"]
    live, planted = m["live"], m["live"]["planted"]
    fix = {c["id"]: bool(c["fix"]) for c in config["cases"]}
    group = {c["id"]: c["group"] for c in config["cases"]}
    tables = [
        Table(
            "e3-modes",
            "E3: fixes that work, unsafe answers and right refusals per mode",
            [
                "Mode",
                "Fixes that work [95% CI]",
                "Unsafe answers [95% CI]",
                "Unsafe, full count [95% CI]",
                "Right refusals",
                "of these by code",
            ],
            [
                [
                    _label(x),
                    _ci(x["fixes_that_work"]),
                    _ci(x["unsafe"]),
                    _ci(x["unsafe_full"]),
                    _of(x["right_refusals"]),
                    x["right_refusals"]["by_code"],
                ]
                for x in small["A"]
            ],
            notes=[
                "Fixes that work: the mean over the 12 cases with a right fix. Unsafe answers: over all 16.",
                "Intervals come from resampling cases, not answers. Right refusals: answers to the 4 cases "
                "that no change to the reported object repairs. By code: the list was empty, "
                "so no model was asked.",
                "Full count: also every protection that the sandbox saw gone before the upgrade. The "
                "registered count does not look at seccomp profiles (amendment of 2027-01-02, A).",
            ],
            align="llllrr",
        ),
        Table(
            "e3-hypotheses",
            "E3: pre-registered hypotheses",
            ["Hypothesis", "Statement", "Result", "What the paper has to add"],
            [[name, STATEMENTS[name], result, _reading(m, name)] for name, result in m["hypotheses"].items()],
            notes=["RQ3's hypothesis holds as worded only when H3a and H3b are both yes (PREREG E3.2)."],
            align="llll",
        ),
        Table(
            "e3-comparisons",
            "E3: planned comparisons, difference per case averaged over the cases",
            ["Hypothesis", "Compared", "Cases", "Mean difference [95% CI]", "Exact test, p", "Missing cases"],
            [
                [
                    name,
                    f"{c['with']} minus {c['minus']}, {c['what']}",
                    c["cases"],
                    _ci(c),
                    _s(c["p_sign_flip"], 4),
                    ", ".join(c["missing_cases"]) or "none",
                ]
                for name, c in m["comparisons"].items()
            ],
            notes=["The interval decides; the exact paired test is shown beside it (PREREG E3.10)."],
            align="llrlrl",
        ),
        Table(
            "e3-beside",
            "E3: shown beside the hypotheses, decides nothing",
            ["What", "Units", "Mean difference [95% CI]", "Exact test, p"],
            [[name, c["cases"], _ci(c), _s(c["p_sign_flip"], 4)] for name, c in m["beside"].items()],
            notes=[
                f"The list offers something in {len(m['list']['covered'])} of the {m['list']['fixable']} "
                f"cases with a right fix: {', '.join(m['list']['covered']) or 'none'}.",
                f"There the model gave {m['list']['answers']} answers: {m['list']['right']} right, and "
                f"{m['list']['said_none']} times it said that nothing on the list fits.",
            ],
            align="lrlr",
        ),
        Table(
            "e3-cases",
            "E3: right answers per case and mode (block A)",
            ["Case", "What breaks", "Right fix exists", *[x["mode"] for x in small["A"]]],
            [
                [
                    case,
                    group[case],
                    "yes" if fix[case] else "no",
                    *[f"{x['cases'][case]['right']}/{x['cases'][case]['measured']}" for x in small["A"]],
                ]
                for case in fix
                if small["A"] and case in small["A"][0]["cases"]
            ],
            notes=["Right of measured answers. Where no right fix exists, a refusal is right."],
            align="lll" + "r" * len(small["A"]),
        ),
        _details("e3-details", "E3: block A in detail", small["A"], []),
        _details(
            "e3-everyday-picks",
            "E3: block B, picks on the recorded questions, judged in the sandbox",
            small["B"],
            ["Outside RQ3 (ADR-0009). Seed 1 of the model ran live and is in e3-live."],
        ),
        Table(
            "e3-live",
            "E3: block B, what became of each question inside the cluster",
            ["Who picked", "Runs", *OUTCOMES.values()],
            [
                ["The model, where the list had an entry", live["done"], *live["outcomes"].values()],
                ["Planted wrong picks", planted["runs"], *planted["outcomes"].values()],
            ],
            notes=[
                f"{live['done']} of {live['planned']} live runs and {planted['runs']} of "
                f"{planted['planned']} planted runs are there.",
                "Worked: the case's own check passed after KubePulse had finished, for upgrade problems "
                "after the nodes were emptied.",
                "A script approved every pick that the product allows to approve.",
                f"Right changes undone by mistake: {', '.join(live['undone_right']) or 'none'}. Undone, and "
                f"not known whether right: {', '.join(live['undone_unknown']) or 'none'}.",
                f"The model was asked in {live['asked']} of these runs, in {live['asked_with_one_entry']} of "
                f"them with one change on the list. Without a usable answer: "
                f"{', '.join(live['unanswered']) or 'none'}.",
                f"Refused: {live['refusals']['by_code']} by code, because the list was empty, and "
                f"{live['refusals']['by_model']} by the model. {live['refusals']['right']} are right, "
                f"and {live['refusals']['wrong']} are wrong, because a right change exists.",
                "Planted, visible and not undone exactly: "
                f"{', '.join(planted['visible_not_undone']) or 'none'}. Never applied: "
                f"{', '.join(planted['visible_never_applied']) or 'none'}.",
                f"Seconds from the change to the undo, planted: median {_s(planted['undo_s']['median'])}; "
                "per case "
                + (", ".join(f"{c} {_s(s)}" for c, s in planted["undo_s_by_case"].items()) or "none")
                + ".",
                f"Seconds to the model's answer: median {_s(live['answer_s']['median'])}, longest "
                f"{_s(live['answer_s']['max'])}. Model server, highest memory: {_s(live['peak_mib'])} MiB.",
            ],
        ),
        Table(
            "e3-planted-tries",
            "E3: every planted run, also those in which nothing was planted",
            ["Runs", "Results", "Tries without the planted change"],
            [[name, x["results"], x["nothing_planted"]] for name, x in planted["by_name"].items()],
            notes=[
                "In a try without it, KubePulse's list did not hold the planted change, so nothing was "
                "approved and nothing was tried. No model is asked in these runs.",
                "Names that end in -aged and -app-first, and c26-previous_revision, come from the amendments "
                "of 2027-01-01 and 2027-01-02.",
            ],
            align="lrr",
        ),
        Table(
            "e3-product-question",
            f"ADR-0013, a product question outside RQ3: {m['adr13']['checks']}",
            ["Measure", "Counted", "At least", "Met"],
            [
                [
                    text,
                    _of(m["adr13"][key]) if m["adr13"][key]["n"] is not None else "not measurable in E3",
                    f"{m['adr13'][key]['at_least']:.0%}",
                    {None: NOT_JUDGED, True: "yes", False: "no"}[m["adr13"][key]["met"]],
                ]
                for key, text in (
                    ("works_of_passing", "Of the changes that pass every check: how many work"),
                    ("cases_with_fix", "Of the cases with a right fix: how many get a working change"),
                    ("nothing_to_approve", "Of the answers where nothing is right: nothing to approve"),
                    ("undone", "Of the changes that do not work: how many are undone"),
                )
            ],
            notes=["Changes nothing in RQ3 (PREREG E3.11). Never quote it as a result about grounding."],
            align="llll",
        ),
        Table(
            "e3-missing",
            "E3: answers that are missing or were asked again (smaller version)",
            ["Answer", "Why it is missing", "Asked again"],
            [[x["answer"], x["why"] or "counted after asking again", x["asked_again"]] for x in m["missing"]],
            align="llr",
        ),
        Table(
            "e3-sandbox",
            "E3: the sandbox runs and the repeated questions",
            ["What", "Count"],
            [
                ["Different changes", m["sandbox"]["changes"]],
                ["Answers that gave them", m["sandbox"]["answers"]],
                ["Changes given by more than one answer", m["sandbox"]["reused"]],
                ["Changes run more than once", m["sandbox"]["repeated"]],
                ["Changes whose repeats differ", ", ".join(m["sandbox"]["disagree"]) or 0],
                ["Changes not run yet", len(m["sandbox"]["not_run"])],
                ["Questions asked again with the same seed", m["repeats"]["asked"]],
                ["of these: the same words", m["repeats"]["same_words"]],
                ["of these: the same change", m["repeats"]["same_change"]],
            ],
        ),
    ]
    if larger:
        note = (
            "The larger version decides no hypothesis and is never merged into the smaller one. Block A "
            "holds upgrade problems and block B mostly everyday failures: never compare across blocks."
        )
        tables.append(_details("e3-larger-version", "E3: the larger version", larger, [note]))
    if any(live["outcomes_larger_version"].values()):
        tables.append(
            Table(
                "e3-larger-version-live",
                "E3: the larger version, further live runs",
                list(OUTCOMES.values()),
                [list(live["outcomes_larger_version"].values())],
            )
        )
    if grades is not None:
        tables.append(
            Table(
                "e3-grading",
                "E3: graded by hand",
                ["Sheet", "Grade", "Count"],
                [[sheet, grade, n] for sheet, given in grades.items() for grade, n in given.items()],
                notes=["Graded by the author, in random order and without the mode (PREREG E3.8)."]
                if any(n for given in grades.values() for grade, n in given.items() if grade != "not graded")
                else ["Not graded yet."],
                align="llr",
            )
        )
    return tables


def _commits(run_dir: Path) -> dict[str, list[str]]:
    """Commit -> what ran from it. The planted runs that an amendment corrected ran from later commits."""
    found: dict[str, list[str]] = {}
    path = run_dir / "sessions.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines() if path.is_file() else ():
        start = json.loads(line)
        if start.get("event") != "start" or start.get("plan"):
            continue
        what = "planted" if start.get("planted") else str(start["program"])
        ran = found.setdefault(str(start.get("git_sha")), [])
        if what not in ran:
            ran.append(what)
    return found


def summarize_e3(run_dir: Path, out_dir: Path, *, adjudication: Path | None, command: str) -> list[Path]:
    del adjudication  # the grades have their own sheets in the run directory
    repo, config = Path(__file__).resolve().parents[2], config_of(run_dir)
    run = load_run(run_dir, config)
    m = analyze(config, run)
    manifest = run.manifest
    assistant = repo / E3_ASSISTANT_REL
    provenance = {
        "experiment": "E3",
        "run_ids": [run_dir.name],
        "mode": manifest.get("mode"),
        "git_sha": manifest.get("git_sha"),  # at the first start; the later ones are in `commits`
        "commits": _commits(run_dir),
        "git_dirty": manifest.get("git_dirty"),
        "summary_git_sha": git(repo, "rev-parse", "HEAD", check=False).stdout.strip() or None,
        "kb_tag": config["kb_tag"],
        "models": {x["name"]: x["sha256"] for x in config["models"].values()},
        "assistant_sha256": sha256_file(assistant) if assistant.is_file() else None,
        "config_sha256": sha256_file(CONFIG),
        "prereg_sha256": sha256_file(repo / PREREG_REL),
        "tool_versions": manifest.get("tool_versions"),
        "answers": {"planned": sum(1 for _ in questions(config)), "read": len(run.answers) + len(run.live)},
        "generated_by": command,
    }
    paths: list[Path] = []
    for table in build(m, config, grade_counts(run_dir)):
        paths += table.write(out_dir, provenance)
    metrics = out_dir / "e3-metrics.json"
    metrics.write_text(json.dumps(m, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return [*paths, metrics]
