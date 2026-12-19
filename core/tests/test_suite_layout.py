"""The suite's layout: package tests in folders, shared helpers at the top, unique basenames.

pytest runs in its default `prepend` import mode with no `__init__.py` under tests/: each test module
is imported by its basename (its folder goes on sys.path), and `pythonpath = ["tests"]` lets every
folder import the top-level helpers and the one conftest.py. Two files with the same basename, or a
second conftest.py, would shadow each other; a test module imported by another test would run its
module code twice under two names. These checks fail first, with the file names.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

from conftest import TESTS_DIR

# The top-level test files: checks of the suite itself and of hack/affected-tests.py, not of a package.
SUITE_CHECKS = frozenset({"test_affected_tests.py", "test_suite_layout.py"})
SKIPPED_DIRS = frozenset({"data", "__pycache__"})


def python_files() -> list[Path]:
    return sorted(
        p for p in TESTS_DIR.rglob("*.py") if not SKIPPED_DIRS & set(p.relative_to(TESTS_DIR).parts[:-1])
    )


def rel(path: Path) -> str:
    return path.relative_to(TESTS_DIR).as_posix()


def test_basenames_are_unique() -> None:
    by_name: dict[str, list[str]] = defaultdict(list)
    for path in python_files():
        by_name[path.name].append(rel(path))
    duplicates = {name: paths for name, paths in by_name.items() if len(paths) > 1}
    assert not duplicates, f"rename one of each (prepend import mode needs unique basenames): {duplicates}"


def test_one_conftest_and_no_packages() -> None:
    assert [rel(p) for p in python_files() if p.name == "conftest.py"] == ["conftest.py"]
    assert not [rel(p) for p in python_files() if p.name == "__init__.py"]


def test_test_files_live_in_folders_and_helpers_at_the_top() -> None:
    misplaced = []
    for path in python_files():
        nested = len(path.relative_to(TESTS_DIR).parts) > 1
        is_test = path.name.startswith("test_")
        if is_test and not nested and path.name not in SUITE_CHECKS:
            misplaced.append(f"{rel(path)}: move it to the folder of the package it tests")
        if not is_test and nested:
            misplaced.append(f"{rel(path)}: shared helpers stay at the top of tests/")
    assert not misplaced, misplaced


def test_helpers_do_not_share_a_name_with_a_folder() -> None:
    folders = {p.name for p in TESTS_DIR.iterdir() if p.is_dir()}
    helpers = {p.stem for p in TESTS_DIR.glob("*.py")}
    assert not folders & helpers


def test_no_test_module_imports_another() -> None:
    """Shared code goes in a top-level helper module (kbhelpers.py, runtimesignals.py, ...)."""
    found = []
    for path in python_files():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            found += [f"{rel(path)} imports {n}" for n in names if n.split(".")[0].startswith("test_")]
    assert not found, found
