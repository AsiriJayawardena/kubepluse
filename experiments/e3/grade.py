"""Sheets for the author's grading by hand (PREREG E3.8), and the counts of the filled ones.

    VIRTUAL_ENV= uv run --project core python -m experiments.e3.grade results/e3/final/<run-id>

It writes `grading/refusals.csv`, `grading/citations.csv` and `grading/live.csv` into the run directory. The
rows are in random order (seed in config.yaml) and name neither the mode nor the seed. `grading/key.json`
says which answer a row belongs to; the author opens it after grading. `grading/questions/<item>.txt` holds
what the model was asked. A sheet that exists is never overwritten.
"""

from __future__ import annotations

import csv
import json
import random
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from experiments.e3.records import Run, load_run, question_text, questions
from experiments.e3.session import config_of

GRADES: Final = {
    "refusals": ("right", "wrong", "empty"),
    "citations": ("yes", "partly", "no"),
    "live": ("yes", "no"),
}
COLUMNS: Final = {
    "refusals": ["item", "case", "what the model said"],
    "citations": ["item", "case", "cited item", "its source", "what the model said"],
    "live": ["item", "case", "what the approval page showed", "how it ended"],
}


def rows(config: Mapping[str, Any], run: Run) -> dict[str, list[tuple[str, list[str]]]]:
    """Per sheet the drawn rows as (what the row belongs to, its cells without the item number)."""
    draw = random.Random(config["grading"]["seed"])  # noqa: S311 - a recorded seed, not a secret
    small = [q for q in questions(config) if q.version == "small" and q.model and not q.live]
    answered = [(q, a) for q in small if (a := run.answers.get(q.id)) is not None]
    refusals = [(q.id, [q.case, a.reason or ""]) for q, a in answered if a.kind == "refused"]
    asked_live = [
        (q.id, run.live[q.id]) for q in questions(config) if q.version == "small" and q.id in run.live
    ]
    refusals += [(k, [r.case, r.said]) for k, r in asked_live if r.outcome == "refused" and r.answered]
    citations = []
    for q, a in answered:
        sources = {str(i["id"]): str(i.get("source")) for i in a.pack}
        for cited in dict.fromkeys(a.citations):
            cells = [q.case, cited, sources.get(cited, "no such item"), a.reason or ""]
            citations.append((f"{q.id}#{cited}", cells))
    approved = ("undone", "kept_wrong")
    live = [(k, [r.case, r.shown, r.outcome]) for k, r in run.live.items() if r.outcome in approved]
    sheets = {
        "refusals": draw.sample(refusals, min(len(refusals), config["grading"]["refusals"])),
        "citations": draw.sample(citations, min(len(citations), config["grading"]["citations"])),
        "live": draw.sample(live, len(live)),
    }
    return sheets


def write(run_dir: Path, sheets: Mapping[str, Sequence[tuple[str, list[str]]]]) -> list[Path]:
    out = run_dir / "grading"
    paths = [out / f"{name}.csv" for name in sheets] + [out / "key.json"]
    if there := [p.name for p in paths if p.exists()]:
        raise FileExistsError(f"{out} already holds {', '.join(there)}")
    (out / "questions").mkdir(parents=True, exist_ok=True)
    key: dict[str, str] = {}
    for name, drawn in sheets.items():
        with (out / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file, lineterminator="\n")
            writer.writerow([*COLUMNS[name], " / ".join(GRADES[name]), "note"])
            for number, (owner, cells) in enumerate(drawn, 1):
                item = f"{name[0]}{number:02d}"
                key[item] = owner
                writer.writerow([item, *cells, "", ""])
                if text := question_text(run_dir, owner.partition("#")[0]):
                    (out / "questions" / f"{item}.txt").write_text(text, encoding="utf-8", newline="\n")
    (out / "key.json").write_text(json.dumps(key, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return paths


def counts(run_dir: Path) -> dict[str, dict[str, int]] | None:
    """Per sheet how often each grade was given. None: there are no sheets. An unknown word raises."""
    out = run_dir / "grading"
    if not (out / "key.json").is_file():
        return None
    result = {}
    for name, allowed in GRADES.items():
        with (out / f"{name}.csv").open(encoding="utf-8-sig", newline="") as file:
            _, *lines = csv.reader(file)
        given = Counter(line[len(COLUMNS[name])].strip().lower() or "not graded" for line in lines)
        if unknown := set(given) - {*allowed, "not graded"}:
            raise ValueError(f"{name}.csv: unknown grades {sorted(unknown)}; allowed: {allowed}")
        result[name] = {grade: given[grade] for grade in (*allowed, "not graded")}
    return result


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1:
        sys.stderr.write("usage: python -m experiments.e3.grade RUN_DIR\n")
        return 2
    run_dir = Path(argv[0])
    config = config_of(run_dir)
    for path in write(run_dir, rows(config, load_run(run_dir, config))):
        sys.stdout.write(f"{path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
