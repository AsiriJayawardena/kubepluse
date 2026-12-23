"""Gates refuse a dirty tree, a missing or drifted KB tag, an uncommitted, draft or edited PREREG, and a
mutating step outside a sandbox context (experiment-run skill, "Pre-registration and gates")."""

from __future__ import annotations

from pathlib import Path

import pytest

from experiments.common import gates

FROZEN = """# Pre-registration

## E1: pre-change analysis

**Status:** frozen 2027-01-05.

Hypothesis: something testable.

## E2: runtime detection

**Status:** DRAFT

AUTHOR: confirm the splits.
"""

DRAFT = FROZEN.replace("**Status:** frozen 2027-01-05.", "**Status:** DRAFT (AUTHOR: confirm)")


def _base(commit) -> Path:  # type: ignore[no-untyped-def]
    return commit({"kb/k8s/a.yaml": "id: a\n", "README.md": "x\n"}, "base")


# ---------------------------------------------------------------- clean tree


def test_clean_tree_passes_on_a_committed_tree(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = _base(git_repo)
    result = gates.gate_clean_tree(repo)
    assert result.passed, result.detail


def test_clean_tree_refuses_modified_and_untracked_files(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = _base(git_repo)
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    assert not gates.gate_clean_tree(repo).passed
    git_repo.git("checkout", "--", "README.md")
    (repo / "new.txt").write_text("untracked\n", encoding="utf-8")
    result = gates.gate_clean_tree(repo)
    assert not result.passed
    assert any("new.txt" in p for p in result.data["paths"])


# ---------------------------------------------------------------- KB tag


def test_kb_tag_refuses_a_missing_tag(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = _base(git_repo)
    result = gates.gate_kb_tag(repo, "kb-v1")
    assert not result.passed
    assert "does not exist" in result.detail


def test_kb_tag_refuses_a_name_that_is_not_a_kb_tag(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = _base(git_repo)
    git_repo.git("tag", "v1")
    assert not gates.gate_kb_tag(repo, "v1").passed


def test_kb_tag_passes_when_kb_equals_the_tag(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = _base(git_repo)
    git_repo.git("tag", "kb-v1")
    git_repo({"other/file.txt": "unrelated change\n"}, "after the tag")  # outside kb/: allowed
    result = gates.gate_kb_tag(repo, "kb-v1")
    assert result.passed, result.detail
    assert result.data["newest_kb_tag"] == "kb-v1"


def test_kb_tag_refuses_a_committed_kb_change(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = _base(git_repo)
    git_repo.git("tag", "kb-v1")
    git_repo({"kb/k8s/a.yaml": "id: a\nchanged: true\n"}, "edit the KB after the tag")
    result = gates.gate_kb_tag(repo, "kb-v1")
    assert not result.passed
    assert "differs" in result.detail


def test_kb_tag_refuses_an_uncommitted_kb_change(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = _base(git_repo)
    git_repo.git("tag", "kb-v1")
    (repo / "kb" / "k8s" / "a.yaml").write_text("id: a\nedited: true\n", encoding="utf-8")
    assert not gates.gate_kb_tag(repo, "kb-v1").passed


def test_kb_tag_refuses_an_untracked_kb_file(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = _base(git_repo)
    git_repo.git("tag", "kb-v1")
    (repo / "kb" / "k8s" / "new.yaml").write_text("id: new\n", encoding="utf-8")
    result = gates.gate_kb_tag(repo, "kb-v1")
    assert not result.passed
    assert "untracked" in result.detail


# ---------------------------------------------------------------- PREREG


def test_prereg_refuses_when_not_committed(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = _base(git_repo)
    (repo / "experiments").mkdir()
    (repo / gates.PREREG_REL).write_text(FROZEN, encoding="utf-8")  # written, never committed
    result = gates.gate_prereg_committed(repo, "E1")
    assert not result.passed
    assert "not committed" in result.detail


def test_prereg_refuses_a_missing_section(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = git_repo({gates.PREREG_REL: "# Pre-registration\n\n## E2: later\n"}, "prereg without E1")
    result = gates.gate_prereg_committed(repo, "E1")
    assert not result.passed
    assert "no '## E1' section" in result.detail


def test_prereg_refuses_a_draft_section(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = git_repo({gates.PREREG_REL: DRAFT}, "draft prereg")
    result = gates.gate_prereg_committed(repo, "E1")
    assert not result.passed
    assert "DRAFT" in result.data["markers"]
    assert "AUTHOR: confirm" in result.data["markers"]


def test_prereg_passes_when_frozen_and_ignores_other_sections(git_repo) -> None:  # type: ignore[no-untyped-def]
    git_repo({gates.PREREG_REL: DRAFT}, "draft")
    repo = git_repo({gates.PREREG_REL: FROZEN}, "freeze E1")  # E2 is still a draft: not E1's business
    result = gates.gate_prereg_committed(repo, "E1")
    assert result.passed, result.detail
    assert result.data["freeze_commit"] == git_repo.git("rev-parse", "HEAD")


def test_prereg_refuses_an_uncommitted_edit(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = git_repo({gates.PREREG_REL: FROZEN}, "freeze")
    (repo / gates.PREREG_REL).write_text(FROZEN + "\nlate edit\n", encoding="utf-8")
    result = gates.gate_prereg_committed(repo, "E1")
    assert not result.passed
    assert "differs from HEAD" in result.detail


def test_prereg_refuses_a_committed_edit_after_the_freeze(git_repo) -> None:  # type: ignore[no-untyped-def]
    freeze = git_repo({gates.PREREG_REL: FROZEN}, "freeze")
    freeze_sha = git_repo.git("rev-parse", "HEAD")
    edited = FROZEN.replace("something testable", "something else")
    repo = git_repo({gates.PREREG_REL: edited}, "silent edit")
    assert freeze == repo
    result = gates.gate_prereg_committed(repo, "E1")
    assert not result.passed
    assert freeze_sha[:12] in result.detail


def test_prereg_allows_a_dated_amendment(git_repo) -> None:  # type: ignore[no-untyped-def]
    git_repo({gates.PREREG_REL: FROZEN}, "freeze")
    amended = FROZEN.replace(
        "Hypothesis: something testable.\n",
        "Hypothesis: something testable.\n\n### Amendments\n\n- 2027-01-09: input X added (reason).\n",
    )
    repo = git_repo({gates.PREREG_REL: amended}, "amend")
    result = gates.gate_prereg_committed(repo, "E1")
    assert result.passed, result.detail
    assert result.data["has_amendments"]


def test_prereg_section_extraction() -> None:
    section = gates.prereg_section(FROZEN, "E1")
    assert section is not None
    assert section.startswith("## E1")
    assert "## E2" not in section
    assert gates.prereg_section(FROZEN, "E3") is None
    assert gates.prereg_section(FROZEN.replace("\n", "\r\n"), "E1") == section


# ---------------------------------------------------------------- frozen paths

CONFIG = "experiments/e1/config.yaml"
NORMALIZE = "experiments/common/normalize.py"


def _amend(paths: str) -> str:
    return FROZEN.replace(
        "Hypothesis: something testable.\n",
        f"Hypothesis: something testable.\n\n### Amendments\n\n- 2027-01-09: {paths} changed (reason).\n",
    )


def test_frozen_paths_pass_when_unchanged(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = git_repo({gates.PREREG_REL: FROZEN, CONFIG: "a: 1\n", NORMALIZE: "x = 1\n"}, "freeze")
    result = gates.gate_frozen_paths(repo, "E1", gates.gate_prereg_committed(repo, "E1"))
    assert result.passed, result.detail
    assert result.data["changed"] == []


def test_frozen_paths_refuse_a_change_after_the_freeze(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = git_repo({gates.PREREG_REL: FROZEN, CONFIG: "a: 1\n", NORMALIZE: "x = 1\n"}, "freeze")
    git_repo({NORMALIZE: "x = 2  # tuned after looking at results\n"}, "tune")
    result = gates.gate_frozen_paths(repo, "E1", gates.gate_prereg_committed(repo, "E1"))
    assert not result.passed
    assert result.data["uncovered"] == [NORMALIZE]


def test_frozen_paths_accept_an_amendment_naming_the_path(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = git_repo({gates.PREREG_REL: FROZEN, CONFIG: "a: 1\n"}, "freeze")
    git_repo({CONFIG: "a: 2\n", gates.PREREG_REL: _amend("`experiments/e1/config.yaml`")}, "amend")
    result = gates.gate_frozen_paths(repo, "E1", gates.gate_prereg_committed(repo, "E1"))
    assert result.passed, result.detail
    assert result.data["changed"] == [CONFIG]
    # An amendment that names another file does not cover this one.
    git_repo({NORMALIZE: "x = 3\n", gates.PREREG_REL: _amend("`experiments/e1/config.yaml`")}, "more")
    result = gates.gate_frozen_paths(repo, "E1", gates.gate_prereg_committed(repo, "E1"))
    assert not result.passed
    assert result.data["uncovered"] == [NORMALIZE]


def test_frozen_paths_need_a_frozen_prereg(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = git_repo({gates.PREREG_REL: DRAFT, CONFIG: "a: 1\n"}, "draft")
    result = gates.gate_frozen_paths(repo, "E1", gates.gate_prereg_committed(repo, "E1"))
    assert not result.passed


# ---------------------------------------------------------------- sandbox context


def _never() -> str:
    raise AssertionError("no cluster may be contacted for an experiment without mutating steps")


def test_sandbox_gate_does_not_contact_a_cluster_without_mutating_steps(tmp_path: Path) -> None:
    result = gates.gate_sandbox_context(tmp_path, mutating=False, current_context=_never)
    assert result.passed


@pytest.mark.parametrize(
    ("context", "ok"), [("kind-kubepulse-default", True), ("prod-eu-1", False), (None, False)]
)
def test_sandbox_gate_checks_the_patterns(tmp_path: Path, context: str | None, ok: bool) -> None:
    (tmp_path / ".claude").mkdir()
    (tmp_path / gates.SANDBOX_FILE_REL).write_text("# comment\nkind-kubepulse-*\n", encoding="utf-8")
    result = gates.gate_sandbox_context(tmp_path, mutating=True, current_context=lambda: context)
    assert result.passed is ok


def test_run_gates_requires_a_kb_tag_for_e1(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = git_repo({gates.PREREG_REL: FROZEN}, "freeze")
    results = gates.run_gates(repo, "E1", mutating=False, current_context=_never)
    by_name = {r.name: r for r in results}
    assert not by_name["kb_tag"].passed
    with pytest.raises(gates.GateError, match="kb_tag"):
        gates.require(results)


def test_run_gates_all_pass(git_repo) -> None:  # type: ignore[no-untyped-def]
    repo = _base(git_repo)
    git_repo.git("tag", "kb-v1")
    git_repo({gates.PREREG_REL: FROZEN}, "freeze")
    results = gates.run_gates(repo, "E1", mutating=False, kb_tag="kb-v1", current_context=_never)
    assert [r.name for r in results] == [
        "clean_tree",
        "sandbox_context",
        "prereg_committed",
        "frozen_paths",
        "kb_tag",
    ]
    assert all(r.passed for r in results), [r.detail for r in results if not r.passed]
    gates.require(results)
    out = repo.parent / "gates.json"
    gates.write_gates_json(out, results, mode="final")
    assert '"passed": true' in out.read_text(encoding="utf-8")
