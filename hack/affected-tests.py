#!/usr/bin/env python3
"""Pick the core test folders a change can break, and print or run them.

The core suite lives in folders that mirror the package: core/tests/<package>/ for each package of
core/kubepulse/, plus cli/ (kubepulse/cli.py) and testbed/ (testbed tooling and the Go agent's
NodeFacts parity). A changed file maps to folders by `rule_for` below. A change under
core/kubepulse/<package>/ also runs the folders whose code imports kubepulse.<package> (the FANOUT
table, derived from the real imports; core/tests/test_affected_tests.py fails when it drifts).

Examples, from the repository root:
  python hack/affected-tests.py                      # pytest arguments for the uncommitted changes
  python hack/affected-tests.py --explain            # ... and why each folder was picked
  python hack/affected-tests.py --base main --run    # run what this branch can break
  python hack/affected-tests.py --files core/kubepulse/store/repo.py --run -- -m "not slow"
  python hack/affected-tests.py --check-table        # compare FANOUT with the imports

Without --files or --base, the changes are `git diff HEAD` (staged and unstaged) plus untracked
files. The full suite (`make test`, or `cd core && uv run pytest -q`) is still the gate before a
commit. Standard library only, so it runs before `uv sync`.
"""

from __future__ import annotations

import argparse
import ast
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "core"
TESTS = CORE / "tests"

# The test folders under core/tests/ (tests/test_suite_layout.py checks the directories match).
FOLDERS: tuple[str, ...] = (
    "api",
    "changes",
    "cli",
    "fixer",
    "fixes",
    "graph",
    "incidents",
    "kb",
    "prechange",
    "redaction",
    "remediation",
    "runtime",
    "service",
    "snapshot",
    "store",
    "testbed",
)

# A change under core/kubepulse/<key>/ (kubepulse/cli.py for "cli") runs tests/<key> and these
# folders: each holds product code that imports kubepulse.<key> (core/kubepulse/<folder>/), or test
# files that import it directly or through a top-level helper module. One hop, not transitive: the
# full suite catches the rest before a commit. `--check-table` prints the body to paste on drift.
FANOUT: dict[str, tuple[str, ...]] = {
    "api": ("cli", "remediation", "service"),
    "changes": ("api", "cli", "fixer", "fixes", "incidents", "remediation", "service", "store"),
    "cli": ("api", "fixer", "prechange", "remediation", "runtime", "service"),
    "fixer": ("api", "cli", "fixes", "remediation", "service"),
    "fixes": ("api", "cli", "remediation", "service"),
    "graph": ("fixes", "incidents", "kb", "prechange", "remediation", "runtime", "service"),
    "incidents": ("api", "cli", "fixes", "remediation", "service", "store"),
    "kb": ("api", "cli", "fixes", "graph", "incidents", "prechange", "redaction", "remediation", "service", "store"),
    "prechange": ("api", "cli", "fixes", "graph", "kb", "remediation", "service"),
    "redaction": ("fixer", "fixes", "incidents", "remediation", "service", "snapshot"),
    "remediation": ("api", "cli", "fixer", "fixes", "incidents", "redaction", "service", "snapshot", "testbed"),
    "runtime": ("api", "cli", "incidents", "service"),
    "service": ("api", "changes", "cli", "fixer", "fixes", "kb", "remediation", "runtime", "snapshot", "store"),
    "snapshot": ("api", "changes", "cli", "fixer", "fixes", "graph", "incidents", "kb", "prechange", "redaction", "remediation", "service", "store", "testbed"),
    "store": ("api", "fixes", "remediation", "service"),
}

# Paths outside core/kubepulse and core/tests that core tests read. test_affected_tests.py checks
# that every REPO_ROOT-relative path in the tests is covered. First match wins.
REPO_FILES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("kb/", ("fixes", "kb", "prechange", "remediation"), "KB entries and fixtures (test_kb_fixtures, analyzer tests, fixfixtures.real_kb)"),
    ("scenarios/lib/remediate_tool.py", ("fixes", "testbed"), "the harness that judges fixes (test_remediate_tool, test_fix_command)"),
    ("scenarios/", ("testbed",), "reference fixes and the manifests they change (test_remediate_tool)"),
    ("testbed/llm-stub/", ("remediation",), "the stand-in LLM provider (test_llm_stub)"),
    ("testbed/snapshot.py", ("service", "testbed"), "the testbed snapshot tool and its cache parity test"),
    ("agent/internal/facts/testdata/", ("testbed",), "the Go agent's NodeFacts golden and redaction cases"),
    ("charts/kubepulse/values.yaml", ("service",), "chart values loaded as core config"),
    ("charts/kubepulse/schemas/remediationfix_v1alpha1.json", ("fixer",), "the CRD's schema (fixerfake.py)"),
    ("charts/kubepulse/templates/fixer-policies.yaml", ("fixer",), "the policy that the fixer's own list must match (test_fixer_rights)"),
    ("charts/kubepulse/tests/crs/valid/", ("fixer",), "the RemediationFix examples (test_fixer_model)"),
    ("docs/specs/api.md", ("api",), "the REST API contract"),
    ("docs/specs/config.md", ("service",), "the runtime-overrides table (test_service_overrides)"),
    ("docs/specs/data-formats.md", ("fixes", "kb", "store"), "the KB schema of §3.3 (test_kb), the candidate and the states of §11 (test_fix_plan, test_store_fixes)"),
    ("core/dev/", ("service",), "the dev config (test_service_settings)"),
)

# Files under core/ that no test reads, and files that change every test run.
NO_TESTS: frozenset[str] = frozenset({"core/Dockerfile"})
EVERYTHING: frozenset[str] = frozenset({"core/pyproject.toml", "core/uv.lock", "core/kubepulse/__init__.py"})

ALL = "*"  # target: the whole suite
SUITE = "suite"  # target: the top-level checks core/tests/test_*.py (layout, this selector)
SELF = "hack/affected-tests.py"


@dataclass
class Selection:
    """Targets (folder names, ALL, SUITE) with the paths that picked each, and why per path."""

    targets: dict[str, list[str]] = field(default_factory=dict)
    notes: list[tuple[str, str]] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)

    def add(self, path: str, targets: Iterable[str], why: str) -> None:
        picked = sorted(set(targets))
        if not picked:
            self.ignored.append(path)
            return
        self.notes.append((path, why))
        for target in picked:
            self.targets.setdefault(target, []).append(path)

    @property
    def empty(self) -> bool:
        return not self.targets

    @property
    def everything(self) -> bool:
        if ALL in self.targets:
            return True
        present = {f for f in FOLDERS if (TESTS / f).is_dir()}
        return bool(present) and present <= self.targets.keys()

    def folders(self) -> list[str]:
        return sorted(t for t in self.targets if t in FOLDERS)

    def pytest_args(self) -> list[str]:
        """Arguments for pytest run in core/: `tests`, or the folders plus the suite checks."""
        if self.empty:
            return []
        if self.everything:
            return ["tests"]
        return [f"tests/{f}" for f in self.folders() if (TESTS / f).is_dir()] + suite_files()


def suite_files() -> list[str]:
    return sorted(f"tests/{p.name}" for p in TESTS.glob("test_*.py"))


def rule_for(path: str) -> tuple[frozenset[str], str]:
    """The targets for one repo-relative POSIX path, and why. An empty set: no core test cares."""
    parts = path.split("/")
    if path in EVERYTHING:
        return frozenset({ALL}), "imported or read by every test run"
    if parts[:2] == ["core", "kubepulse"]:
        unit = parts[2] if len(parts) > 3 else parts[-1].removesuffix(".py")
        if unit in FANOUT:
            fan = FANOUT[unit]
            why = f"{unit}: tests/{unit}"
            if fan:
                why += f" + importers of kubepulse.{unit}: {', '.join(fan)}"
            return frozenset({unit, *fan}), why
        return frozenset({ALL}), "not in the fan-out table (a new package?), so everything"
    if parts[:2] == ["core", "tests"]:
        rest = parts[2:]
        if len(rest) >= 2 and rest[0] in FOLDERS:
            return frozenset({rest[0]}), f"test folder {rest[0]}"
        if len(rest) == 1 and rest[0].startswith("test_") and rest[0].endswith(".py"):
            return frozenset({SUITE}), "a top-level suite check"
        return frozenset({ALL}), "shared test code or data (conftest, helper modules, data/)"
    for prefix, folders, why in REPO_FILES:
        if path == prefix.rstrip("/") or (prefix.endswith("/") and path.startswith(prefix)):
            return frozenset(folders), why
    if path in NO_TESTS:
        return frozenset(), "no core test reads it"
    if parts[0] == "core":
        return frozenset({ALL}), "unknown path under core/, so everything"
    if path == SELF:
        return frozenset({SUITE}), "this selector (tests/test_affected_tests.py)"
    return frozenset(), "outside core/ and not read by core tests"


def select(paths: Iterable[str]) -> Selection:
    selection = Selection()
    for path in sorted(set(paths)):
        targets, why = rule_for(path)
        selection.add(path, targets, why)
    if not selection.empty:
        selection.targets.setdefault(SUITE, [])
    return selection


# ---------------------------------------------------------------- changed files


def git(repo: Path, *args: str) -> list[str]:
    """Output of a git command split on NUL (use -z) or, failing that, one entry."""
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise SystemExit(f"affected-tests: git {' '.join(args)} failed: {message}")
    return [p for p in result.stdout.decode("utf-8", "surrogateescape").split("\0") if p.strip()]


def changed_files(repo: Path = REPO, base: str | None = None) -> list[str]:
    """Paths changed against HEAD, or since the merge base with `base`: committed on the branch
    (with `base`), staged, unstaged and untracked. Renames count as a delete plus an add."""
    against = "HEAD" if base is None else git(repo, "merge-base", base, "HEAD")[0].strip()
    diffed = git(repo, "diff", "--name-only", "--no-renames", "-z", against)
    untracked = git(repo, "ls-files", "--others", "--exclude-standard", "-z")
    return sorted(set(diffed) | set(untracked))


def to_repo_path(arg: str, cwd: Path, repo: Path = REPO) -> str | None:
    """`arg` (absolute, or relative to `cwd`) as a repo-relative POSIX path; None outside the repo."""
    path = Path(arg)
    if not path.is_absolute():
        path = cwd / path
    try:
        return path.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return None


# ---------------------------------------------------------------- the fan-out table


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _imported_names(tree: ast.AST) -> list[str]:
    """Absolute module names imported anywhere in `tree` (function bodies and TYPE_CHECKING too)."""
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
            names.extend(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _units_of(tree: ast.AST, units: frozenset[str]) -> set[str]:
    """The kubepulse units (packages, root modules) `tree` imports, plus the source it reads
    through `PACKAGE_DIR / "<unit>"` (tests that scan code, like test_remediation_safety)."""
    found: set[str] = set()
    for name in _imported_names(tree):
        parts = name.split(".")
        if parts[0] == "kubepulse" and len(parts) > 1 and parts[1] in units:
            found.add(parts[1])
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Div)
            and isinstance(node.left, ast.Name)
            and node.left.id == "PACKAGE_DIR"
            and isinstance(node.right, ast.Constant)
            and str(node.right.value).removesuffix(".py") in units
        ):
            found.add(str(node.right.value).removesuffix(".py"))
    return found


# A helper import: (helper module, the names imported from it, or None for the whole module).
HelperUse = tuple[str, frozenset[str] | None]


def _helper_uses(tree: ast.AST, helpers: Iterable[str]) -> list[HelperUse]:
    known = set(helpers)
    uses: list[HelperUse] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            uses.extend((a.name, None) for a in node.names if a.name in known)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in known:
            uses.append((node.module, frozenset(a.name for a in node.names)))
    return uses


@dataclass
class _Helper:
    """A top-level helper module: what its module body imports, and what each function or class
    (with the same-module functions it calls) imports on top of that."""

    units: set[str]
    uses: list[HelperUse]
    local_units: dict[str, set[str]]
    local_uses: dict[str, list[HelperUse]]

    @classmethod
    def parse(cls, tree: ast.Module, units: frozenset[str], helpers: Iterable[str]) -> _Helper:
        helpers = list(helpers)
        kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        defs = {s.name: s for s in tree.body if isinstance(s, kinds)}
        body = ast.Module(body=[s for s in tree.body if not isinstance(s, kinds)], type_ignores=[])
        calls = {
            name: {n.id for n in ast.walk(d) if isinstance(n, ast.Name) and n.id in defs}
            for name, d in defs.items()
        }
        local_units: dict[str, set[str]] = {}
        local_uses: dict[str, list[HelperUse]] = {}
        for name in defs:
            reach, todo = set(), [name]
            while todo:
                current = todo.pop()
                if current not in reach:
                    reach.add(current)
                    todo.extend(calls[current])
            local_units[name] = set().union(*(_units_of(defs[r], units) for r in reach))
            local_uses[name] = [u for r in reach for u in _helper_uses(defs[r], helpers)]
        return cls(_units_of(body, units), _helper_uses(body, helpers), local_units, local_uses)


def _resolve(use: HelperUse, info: Mapping[str, _Helper], seen: set[HelperUse] | None = None) -> set[str]:
    """The units a test depends on through one helper import (and the helpers that helper uses)."""
    seen = set() if seen is None else seen
    if use in seen:
        return set()
    seen.add(use)
    module, names = use
    helper = info[module]
    picked = helper.local_units.keys() if names is None else names & helper.local_units.keys()
    found = set(helper.units).union(*(helper.local_units[n] for n in picked))
    for nested in [*helper.uses, *(u for n in picked for u in helper.local_uses[n])]:
        found |= _resolve(nested, info, seen)
    return found


def derive_fanout(core: Path = CORE) -> dict[str, tuple[str, ...]]:
    """The FANOUT table as the imports give it today (product code and core/tests/<folder>/).

    Product code counts every import, at package granularity. A test file counts its own imports,
    and through a top-level helper module that helper's module-level imports plus those of the
    functions and classes the test imports from it (so a test that takes only a constant from
    conftest does not depend on the packages conftest's helpers import lazily)."""
    package, tests = core / "kubepulse", core / "tests"
    units = frozenset(
        [p.name for p in package.iterdir() if (p / "__init__.py").is_file()]
        + [p.stem for p in package.glob("*.py") if p.stem != "__init__"]
    )
    importers: dict[str, set[str]] = {unit: set() for unit in units}
    for path in package.rglob("*.py"):
        rel = path.relative_to(package).parts
        owner = rel[0] if len(rel) > 1 else Path(rel[0]).stem
        if owner == "__init__":
            continue
        for unit in _units_of(_parse(path), units):
            importers[unit].add(owner)

    helper_trees = {p.stem: _parse(p) for p in tests.glob("*.py") if not p.stem.startswith("test_")}
    info = {name: _Helper.parse(tree, units, helper_trees) for name, tree in helper_trees.items()}
    for path in tests.rglob("test_*.py"):
        rel = path.relative_to(tests).parts
        if len(rel) < 2 or rel[0] == "data":
            continue  # top-level suite checks and test data are not package tests
        tree = _parse(path)
        used = _units_of(tree, units)
        for use in _helper_uses(tree, helper_trees):
            used |= _resolve(use, info)
        for unit in used:
            importers[unit].add(rel[0])
    return {unit: tuple(sorted(importers[unit] - {unit})) for unit in sorted(units)}


def format_table(table: Mapping[str, Sequence[str]]) -> str:
    """The FANOUT body as Python source, one package per line."""
    lines = []
    for unit, folders in table.items():
        inner = ", ".join(f'"{f}"' for f in folders) + ("," if len(folders) == 1 else "")
        lines.append(f'    "{unit}": ({inner}),')
    return "\n".join(lines)


def check_table() -> int:
    derived = derive_fanout()
    print("Fan-out derived from the imports (a change in the package also runs these folders):")
    for unit, folders in derived.items():
        print(f"  {unit:12s} {', '.join(folders) or '-'}")
    if derived == FANOUT:
        print("FANOUT in hack/affected-tests.py matches.")
        return 0
    print("\nFANOUT in hack/affected-tests.py is out of date. Replace the table body with:\n")
    print(format_table(derived))
    return 1


# ---------------------------------------------------------------- output and main


def explain(selection: Selection) -> str:
    out = [f"Changed files that core tests depend on ({len(selection.notes)}):"]
    out.extend(f"  {path}\n      -> {why}" for path, why in selection.notes)
    if selection.ignored:
        shown = ", ".join(selection.ignored[:5]) + (", ..." if len(selection.ignored) > 5 else "")
        out.append(f"Ignored, no core test reads them ({len(selection.ignored)}): {shown}")
    if selection.empty:
        out.append("Nothing under core/ (or read by core tests) changed: no tests to run.")
        return "\n".join(out)
    out.append("Selected:")
    if selection.everything:
        reasons = selection.targets.get(ALL) or ["every test folder is selected"]
        out.append(f"  tests (the whole suite): {', '.join(reasons)}")
    else:
        for folder in selection.folders():
            missing = "" if (TESTS / folder).is_dir() else " (no such folder; skipped)"
            out.append(f"  tests/{folder:12s} {', '.join(selection.targets[folder])}{missing}")
        out.append("  tests/test_*.py    suite checks (layout, this selector), with every selection")
    out.append(f"pytest arguments: {shlex.join(selection.pytest_args())}")
    return "\n".join(out)


def run_pytest(args: Sequence[str], extra: Sequence[str]) -> int:
    uv = shutil.which("uv")
    if uv is None:
        print("affected-tests: uv not found on PATH", file=sys.stderr)
        return 2
    print(f"affected-tests: cd core && uv run pytest -q {shlex.join([*args, *extra])}", file=sys.stderr)
    sys.stderr.flush()
    code = subprocess.run([uv, "run", "pytest", "-q", *args, *extra], cwd=CORE, check=False).returncode
    if code == 5:  # pytest: nothing collected, e.g. `-m "not slow"` over a folder of slow tests
        print("affected-tests: pytest collected no tests; nothing failed", file=sys.stderr)
        return 0
    return code


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    extra: list[str] = []
    if "--" in args:
        cut = args.index("--")
        args, extra = args[:cut], args[cut + 1 :]
    parser = argparse.ArgumentParser(
        prog="affected-tests.py",
        description="Print (or run) the core test folders that the changed files can break.",
        epilog="With --run, arguments after `--` go to pytest, for example: --run -- -m 'not slow'.",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--base", metavar="REF", help="changes since the merge base with REF, not HEAD")
    source.add_argument("--files", nargs="+", metavar="PATH", help="these paths instead of git's changes")
    parser.add_argument("--explain", action="store_true", help="say why each folder was picked")
    parser.add_argument("--run", action="store_true", help="run `uv run pytest -q <folders>` in core/")
    parser.add_argument("--check-table", action="store_true", help="compare FANOUT with the imports")
    opts = parser.parse_args(args)
    if extra and not opts.run:
        parser.error("arguments after `--` need --run")
    if opts.check_table:
        return check_table()

    if opts.files is not None:
        paths = [p for p in (to_repo_path(f, Path.cwd()) for f in opts.files) if p is not None]
    else:
        paths = changed_files(REPO, opts.base)
    selection = select(paths)
    pytest_args = selection.pytest_args()

    if opts.explain:
        print(explain(selection))
    if not pytest_args:
        if not opts.explain:
            print("affected-tests: nothing under core/ or read by core tests changed; no tests to run", file=sys.stderr)
        return 0
    if opts.run:
        return run_pytest(pytest_args, extra)
    if not opts.explain:
        print(shlex.join(pytest_args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
