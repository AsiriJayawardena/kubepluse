"""The reference runs of the 26 cases: every fix whose answer is known in advance, tried on a real cluster.

    VIRTUAL_ENV= uv run --project core python -m experiments.e3.reference DIR [DIR ...]

DIR holds run directories of scenarios/remediate-matrix.sh (results/ is not in git). Each run that a case.yaml
names under `reference_runs` is judged again with today's scenarios/lib/remediate_tool.py, compared with
the `expect` of its fix file, and written to cases/reference-runs.jsonl. A test compares that file with the
cases, so a case whose fix changed after its run, or whose run came out differently, is seen before the
freeze.
Needs no cluster and changes no run directory.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Final

import yaml

from experiments.e3.judge import load_tool
from experiments.e3.records import read_json
from experiments.e3.session import CASES

TABLE: Final = CASES / "reference-runs.jsonl"
RUN: Final = re.compile(r"ref-c\d\d[a-z]?-(?P<fix>.+)-\d+")
NO_FIX_CODE: Final = re.compile(r"^REM_NO_FIX_CODE=(\w+)", re.MULTILINE)


def named(cases: Path = CASES) -> Iterator[tuple[Path, str, str]]:
    """(case directory, run id, name of the fix) of every reference run that a case names."""
    for file in sorted(cases.glob("c*/case.yaml")):
        for run_id in yaml.safe_load(file.read_text(encoding="utf-8"))["reference_runs"]:
            found = RUN.fullmatch(run_id)
            if found is None:
                raise ValueError(f"{file}: {run_id!r} is no reference run")
            yield file.parent, run_id, found["fix"]


def expected(tool: Any, case: Path, fix: str) -> tuple[dict[str, Any], str | None]:
    """(what the run has to show, the identity of the change)."""
    if fix == "no-fix":
        code = NO_FIX_CODE.search((case / "remediate/remediate.env").read_text(encoding="utf-8"))
        if code is None:
            raise ValueError(f"{case.name}: remediate.env has no REM_NO_FIX_CODE")
        return {"no_fix": True, "code": code[1]}, None
    doc = read_json(case / "fixes" / f"{fix}.json")
    target = tool.fix_target(doc)
    if undo := doc.get("rollout_undo"):
        what = {**target, "replica_set": undo.get("replica_set"), "to_revision": undo.get("to_revision")}
    else:
        what = {"format": doc["patch"]["format"], "target": target, "body": doc["patch"]["body"]}
    return doc["expect"], tool.sha256(what)


def rows(folders: Iterable[Path], cases: Path = CASES) -> Iterator[dict[str, Any]]:
    tool = load_tool()
    runs = {p.parent.name: p.parent for f in folders for p in sorted(f.rglob("result.json"))}
    for case, run_id, fix in named(cases):
        if run_id not in runs:
            raise ValueError(f"{run_id} is in none of the directories")
        expect, sha = expected(tool, case, fix)
        with tempfile.TemporaryDirectory() as copy:
            again = Path(copy) / run_id
            shutil.copytree(runs[run_id], again)
            result = tool.judge(str(again), False)
        stored = read_json(runs[run_id] / "result.json")
        if (result["right"], result["failed"]) != (stored["right"], stored["failed"]):
            raise ValueError(f"{run_id}: judged differently than on the day of the run; look at it")
        if (result["fix"] or {}).get("sha256") != sha:
            raise ValueError(f"{run_id}: ran with another change than fixes/{fix}.json has now")
        matches, why = tool.compare_expected(result, expect)
        yield {
            "case": case.name,
            "fix": fix,
            "run_id": run_id,
            "sha256": sha,
            "right": result["right"],
            "failed": result["failed"],
            "codes": sorted(
                {r["code"] for v in result["verdict"].values() for r in v["reasons"]} - {"no_fix"}
            ),
            "as_expected": matches,
            "why_not": why,
            "minutes": round(result["duration_s"] / 60, 1),
            "git_sha": read_json(runs[run_id] / "manifest.json")["git_sha"],
        }


def main(argv: Sequence[str]) -> int:
    if not argv:
        sys.stderr.write("usage: python -m experiments.e3.reference DIR [DIR ...]\n")
        return 2
    found = list(rows([Path(a) for a in argv]))
    text = "".join(json.dumps(row, sort_keys=True) + "\n" for row in found)
    TABLE.write_text(text, encoding="utf-8", newline="\n")
    wrong = [f"{r['run_id']}: {r['as_expected']}, {r['why_not']}" for r in found if r["as_expected"] != "yes"]
    sys.stdout.write("\n".join([f"{len(found)} reference runs, {len(wrong)} not as expected", *wrong]) + "\n")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
