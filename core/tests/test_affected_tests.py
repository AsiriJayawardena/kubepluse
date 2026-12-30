"""hack/affected-tests.py: the test folders each kind of change selects, how it reads git, and its
fan-out table checked against the real imports (so the table cannot drift without failing here)."""

from __future__ import annotations

import ast
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from conftest import REPO_ROOT, TESTS_DIR

SCRIPT = REPO_ROOT / "hack" / "affected-tests.py"


def load_selector() -> ModuleType:
    """The script by path (its file name has a hyphen)."""
    spec = importlib.util.spec_from_file_location("affected_tests", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up while the class is built
    spec.loader.exec_module(module)
    return module


at = load_selector()
STORE_REPO = "core/kubepulse/store/repo.py"
KB_ENTRY = "kb/k8s/1.24/k8s-1.24-kubeadm-master-label-removed.yaml"


def picked(*paths: str) -> set[str]:
    """What a change to `paths` selects: folder names, or {ALL} when it is the whole suite."""
    selection = at.select(paths)
    return {at.ALL} if selection.everything else set(selection.folders())


# ---------------------------------------------------------------- sample changes


def test_a_store_module_runs_store_and_the_packages_that_import_it() -> None:
    got = picked(STORE_REPO)
    assert got == {"store", *at.FANOUT["store"]}
    assert {"store", "service", "api"} <= got
    assert not got & {"graph", "kb", "prechange", "runtime", "snapshot"}


@pytest.mark.parametrize(
    "path",
    [
        "core/tests/kubefake.py",
        "core/tests/conftest.py",
        "core/tests/kbhelpers.py",
        "core/tests/data/kb-entry.schema.json",
        "core/pyproject.toml",
        "core/uv.lock",
        "core/kubepulse/__init__.py",
    ],
)
def test_shared_test_code_and_configuration_run_everything(path: str) -> None:
    assert at.select([path]).pytest_args() == ["tests"]


def test_a_kb_entry_runs_the_kb_and_analyzer_tests() -> None:
    folders = {"fixes", "kb", "prechange", "remediation"}  # the last ones read real entries too
    assert picked(KB_ENTRY) == folders
    assert picked("kb/fixtures/k8s-1.24-x/positive/objects.yaml") == folders


def test_docs_and_ui_changes_run_nothing() -> None:
    selection = at.select(["docs/roadmap.md", "docs/adr/0001-x.md", "README.md", "ui/src/main.tsx"])
    assert selection.empty
    assert selection.pytest_args() == []
    assert len(selection.ignored) == 4


def test_nothing_to_run_starts_no_pytest(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*args: Any) -> int:
        raise AssertionError("pytest must not start")

    monkeypatch.setattr(at, "run_pytest", refuse)
    assert at.main(["--files", str(REPO_ROOT / "docs" / "roadmap.md"), "--run"]) == 0
    assert "no tests to run" in capsys.readouterr().err


def test_a_test_folder_change_runs_that_folder_and_the_suite_checks() -> None:
    selection = at.select(["core/tests/runtime/test_runtime_rules.py"])
    assert set(selection.folders()) == {"runtime"}
    assert selection.pytest_args() == ["tests/runtime", *at.suite_files()]
    assert "tests/test_suite_layout.py" in at.suite_files()


def test_the_cli_runs_its_folder_and_the_folders_whose_tests_call_it() -> None:
    got = picked("core/kubepulse/cli.py")
    assert got == {"cli", *at.FANOUT["cli"]}
    assert at.ALL not in got


@pytest.mark.parametrize(
    "path",
    [
        "core/kubepulse/newpackage/module.py",
        "core/kubepulse/py.typed",
        "core/notes.txt",
        "core/tests/new/test_x.py",
    ],
)
def test_unknown_core_paths_run_everything(path: str) -> None:
    assert picked(path) == {at.ALL}


@pytest.mark.parametrize(
    ("path", "folders"),
    [
        ("testbed/llm-stub/server.py", {"remediation"}),
        ("testbed/snapshot.py", {"service", "testbed"}),
        ("agent/internal/facts/testdata/golden/nodefacts-cp-v2.json", {"testbed"}),
        ("charts/kubepulse/values.yaml", {"service"}),
        ("docs/specs/api.md", {"api"}),
        ("docs/specs/data-formats.md", {"fixes", "kb", "store"}),
        ("core/dev/config.yaml", {"service"}),
        ("core/Dockerfile", set()),
        ("docs/specs/config.md", {"service"}),
        ("testbed/up.sh", set()),
        ("scenarios/lib/remediate_tool.py", {"fixes", "testbed"}),
        ("scenarios/S6-pdb-blocks-drain/fixes/right.json", {"testbed"}),
    ],
)
def test_files_outside_the_package_that_tests_read(path: str, folders: set[str]) -> None:
    assert picked(path) == folders


def test_a_change_to_this_selector_runs_the_suite_checks_only() -> None:
    assert at.select(["hack/affected-tests.py"]).pytest_args() == at.suite_files()


def test_explain_gives_the_reason_for_each_folder() -> None:
    text = at.explain(at.select([STORE_REPO, KB_ENTRY, "docs/roadmap.md"]))
    assert "importers of kubepulse.store: api, fixes, remediation, service" in text
    assert "KB entries and fixtures" in text
    assert "Ignored, no core test reads them (1): docs/roadmap.md" in text
    folders = ("api", "fixes", "kb", "prechange", "remediation", "service", "store")
    assert "pytest arguments: " + " ".join(f"tests/{name}" for name in folders) in text


# ---------------------------------------------------------------- command line and git


def test_run_hands_the_folders_and_extra_arguments_to_pytest(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], list[str]]] = []
    monkeypatch.setattr(at, "run_pytest", lambda args, extra: calls.append((list(args), list(extra))) or 0)
    argv = ["--files", str(REPO_ROOT / STORE_REPO), "--run", "--", "-m", "not slow"]
    assert at.main(argv) == 0
    folders = [f"tests/{f}" for f in ("api", "fixes", "remediation", "service", "store")]
    assert calls == [([*folders, *at.suite_files()], ["-m", "not slow"])]


def test_pytest_arguments_need_run() -> None:
    with pytest.raises(SystemExit):
        at.main(["--files", STORE_REPO, "--", "-x"])


def test_paths_are_relative_to_the_working_directory(tmp_path: Path) -> None:
    core = REPO_ROOT / "core"
    assert at.to_repo_path("kubepulse/store/repo.py", core) == STORE_REPO
    assert at.to_repo_path(str(REPO_ROOT / "kb" / "x.yaml"), tmp_path) == "kb/x.yaml"
    assert at.to_repo_path("elsewhere.txt", tmp_path) is None


def test_changes_come_from_git_against_head_or_a_merge_base(tmp_path: Path) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")

    def run(*args: str) -> str:
        argv = [git, "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        argv += ["-c", "commit.gpgsign=false", *args]
        return subprocess.run(argv, check=True, capture_output=True, text=True).stdout.strip()  # noqa: S603

    run("init", "-q")
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_text("1\n", encoding="utf-8")
    run("add", ".")
    run("commit", "-q", "-m", "first")
    first = run("rev-parse", "HEAD")
    (tmp_path / "committed.txt").write_text("1\n", encoding="utf-8")
    run("add", "committed.txt")
    run("commit", "-q", "-m", "second")

    (tmp_path / "a.txt").write_text("2\n", encoding="utf-8")  # unstaged
    (tmp_path / "b.txt").write_text("2\n", encoding="utf-8")
    run("add", "b.txt")  # staged
    run("mv", "c.txt", "d.txt")  # a rename counts as both paths
    (tmp_path / "new.txt").write_text("1\n", encoding="utf-8")  # untracked

    working = ["a.txt", "b.txt", "c.txt", "d.txt", "new.txt"]
    assert at.changed_files(tmp_path) == working
    assert at.changed_files(tmp_path, base=first) == sorted([*working, "committed.txt"])


# ---------------------------------------------------------------- the table and the layout


def test_the_folders_are_the_directories_on_disk() -> None:
    on_disk = {p.name for p in TESTS_DIR.iterdir() if p.is_dir() and p.name not in {"data", "__pycache__"}}
    assert on_disk == set(at.FOLDERS)
    assert all(any((TESTS_DIR / f).glob("test_*.py")) for f in at.FOLDERS)


def test_the_fanout_table_names_only_known_folders() -> None:
    for unit, folders in at.FANOUT.items():
        assert unit in at.FOLDERS, unit
        assert set(folders) <= set(at.FOLDERS) - {unit}, unit


def test_the_fanout_table_matches_the_imports() -> None:
    derived = at.derive_fanout()
    assert derived == at.FANOUT, (
        "FANOUT in hack/affected-tests.py is out of date (`python hack/affected-tests.py --check-table`). "
        f"Replace the table body with:\n{at.format_table(derived)}"
    )


# A test may name a repository path without reading what is there.
COMPARED_ONLY = {("cli/test_cli_analyze.py", "kb"): "compares cli.DEFAULT_KB with the path"}
ROOTS = {"REPO_ROOT": "", "CORE_DIR": "core/", "PACKAGE_DIR": "core/kubepulse/"}


def path_literals(tree: ast.AST) -> set[str]:
    """Repo-relative paths built as `REPO_ROOT / "a" / "b"` (constant parts; CORE_DIR, PACKAGE_DIR too)."""
    inner = {id(n.left) for n in ast.walk(tree) if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)}
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Div) or id(node) in inner:
            continue
        parts: list[ast.expr] = []
        current: ast.expr = node
        while isinstance(current, ast.BinOp) and isinstance(current.op, ast.Div):
            parts.insert(0, current.right)
            current = current.left
        if not (isinstance(current, ast.Name) and current.id in ROOTS):
            continue
        names: list[str] = []
        for part in parts:
            if not (isinstance(part, ast.Constant) and isinstance(part.value, str)):
                break
            names.append(part.value)
        if names:
            found.add(ROOTS[current.id] + "/".join(names))
    return found


def test_every_repository_file_a_test_reads_selects_that_test() -> None:
    seen, missing = 0, []
    for path in sorted(TESTS_DIR.glob("*/test_*.py")):
        name = path.relative_to(TESTS_DIR).as_posix()
        for literal in path_literals(ast.parse(path.read_text(encoding="utf-8"))):
            seen += 1
            got = picked(literal)
            if path.parent.name not in got and at.ALL not in got and (name, literal) not in COMPARED_ONLY:
                missing.append(f"{name} reads {literal}, but a change there selects {sorted(got) or '-'}")
    assert seen >= 10  # the scan finds the paths (kb/, testbed/, charts/, docs/specs/, core/dev/, ...)
    assert not missing, missing
