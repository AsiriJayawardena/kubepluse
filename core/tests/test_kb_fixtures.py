"""Every fixture directory under the repo's kb/fixtures/ is a parametrized case (kb-entry skill).

A fixture `kb/fixtures/<id>/<positive|negative>` runs through the analyzer against the entry that
references it: positive fixtures must produce their expected findings, negative ones none. Entries
of check kinds the analyzer does not evaluate yet are skipped, with the kind in the reason.
The schema is `kb/schema/kb-entry.schema.json`, or the test copy of data-formats §3.3 while kb/schema
does not exist.
"""

from __future__ import annotations

import functools
from pathlib import Path

import pytest

from kubepulse.kb.loader import KnowledgeBase, load_kb
from kubepulse.prechange.fixtures import run_fixture

from conftest import REPO_ROOT, SCHEMA_PATH

KB_ROOT = REPO_ROOT / "kb"
REPO_SCHEMA = KB_ROOT / "schema" / "kb-entry.schema.json"
FIXTURE_DIRS = (
    sorted(p for p in (KB_ROOT / "fixtures").glob("*/*") if p.is_dir())
    if (KB_ROOT / "fixtures").is_dir()
    else []
)


@functools.cache
def repo_kb() -> KnowledgeBase:
    return load_kb(KB_ROOT, schema_path=REPO_SCHEMA if REPO_SCHEMA.is_file() else SCHEMA_PATH)


def _case_id(path: Path) -> str:
    return f"{path.parent.name}/{path.name}"


# With no fixtures yet, pytest skips the empty parameter set cleanly ("got empty parameter set").
@pytest.mark.parametrize("fixture_dir", FIXTURE_DIRS, ids=_case_id)
def test_kb_fixture(fixture_dir: Path) -> None:
    polarity = fixture_dir.name
    assert polarity in ("positive", "negative"), f"{_case_id(fixture_dir)}: expected positive/ or negative/"
    kb = repo_kb()
    entry_id = fixture_dir.parent.name
    owners = [
        e
        for e in kb.entries
        if e.fixtures and (kb.root / e.fixtures[polarity]).resolve() == fixture_dir.resolve()
    ]
    if not owners:
        problems = [f"{p.path}: [{p.code}] {p.message}" for p in kb.problems if p.entry_id == entry_id]
        pytest.fail(
            f"no valid KB entry references {_case_id(fixture_dir)}"
            + ("; entry problems:\n" + "\n".join(problems) if problems else "")
        )
    entry = owners[0]
    fixture = kb.fixtures[entry.id][polarity]
    result = run_fixture(entry, fixture)
    if result.status == "skipped":
        pytest.skip(f"{entry.check_kind} is not evaluated yet")
    assert result.status == "pass", "\n".join(result.problems)
