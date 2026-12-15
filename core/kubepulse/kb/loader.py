"""Load KB entries from a directory, validate them against the JSON Schema, check consistency.

Layout (kb-entry skill):

```
k8s/<minor>/<id>.yaml          version changes (directory = applies.version)
addons/<component>/<id>.yaml   add-on compatibility matrices (directory = component)
readiness/<id>.yaml            any_upgrade rules
fixtures/<id>/{positive,negative}/   meta.yaml, expect.yaml; optional objects.yaml, nodefacts.yaml,
                               manifests/, helm-releases.yaml
schema/kb-entry.schema.json    data-formats §3.3
```

`load_kb` never raises for a bad entry: it records a `Problem` and skips the entry, so one run
reports every problem. It raises `KBError` only when the KB itself cannot be read (no directory,
no schema).
"""

from __future__ import annotations

import hashlib
import json
import string
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError

from kubepulse.graph.paths import PathError, parse_config_path, parse_path
from kubepulse.graph.selectors import SelectorError, parse_label_selector
from kubepulse.kb.expect import ExpectedFinding, ExpectError, load_expect
from kubepulse.kb.model import MESSAGE_PLACEHOLDERS, KBEntry, severity_rank
from kubepulse.kb.versions import ANY_UPGRADE, VersionError
from kubepulse.kb.yamlio import YamlError, load_one
from kubepulse.prechange.addons import ComponentParamsError, ComponentSpec, parse_applicability
from kubepulse.prechange.flagmatch import FlagParamsError, FlagSpec
from kubepulse.prechange.nodereq import NodeRequirementParamsError, NodeRequirementSpec
from kubepulse.prechange.predicates import Predicate, PredicateError

ENTRY_DIRS: Final = ("k8s", "addons", "readiness")
SCHEMA_RELPATH: Final = Path("schema") / "kb-entry.schema.json"
VERSION_FILE: Final = "VERSION"


class KBError(Exception):
    """The KB directory or its schema cannot be used at all."""


@dataclass(frozen=True, order=True)
class Problem:
    """One validation problem. `path` is relative to the KB root, with forward slashes."""

    path: str
    code: str
    message: str
    entry_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "entry_id": self.entry_id, "code": self.code, "message": self.message}


@dataclass(frozen=True)
class Fixture:
    """A resolved fixture directory with its parsed expectations."""

    entry_id: str
    polarity: str  # positive | negative
    path: Path
    expected: tuple[ExpectedFinding, ...]


@dataclass
class KnowledgeBase:
    root: Path
    schema_path: Path
    version: str
    entries: tuple[KBEntry, ...] = ()
    problems: list[Problem] = field(default_factory=list)
    fixtures: dict[str, dict[str, Fixture]] = field(default_factory=dict)

    def by_id(self) -> dict[str, KBEntry]:
        return {e.id: e for e in self.entries}


def load_schema(path: Path) -> Draft202012Validator:
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise KBError(f"cannot read the KB schema {path}: {exc}") from exc
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise KBError(f"{path}: not a valid draft 2020-12 schema: {exc.message}") from exc
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def entry_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for name in ENTRY_DIRS:
        base = root / name
        if base.is_dir():
            files.extend(p for p in base.rglob("*") if p.is_file() and p.suffix in (".yaml", ".yml"))
    return sorted(files, key=lambda p: p.relative_to(root).as_posix())


def kb_version(root: Path, files: Sequence[Path]) -> str:
    """`VERSION` file content (for example `kb-v1`), else `unversioned+<sha12>` over the entry files."""
    version_file = root / VERSION_FILE
    if version_file.is_file():
        text = version_file.read_text(encoding="utf-8").strip()
        if text:
            return text
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return f"unversioned+{digest.hexdigest()[:12]}"


def _schema_problems(
    validator: Draft202012Validator, doc: Any, rel: str, entry_id: str | None
) -> list[Problem]:
    problems = []
    for error in sorted(
        validator.iter_errors(doc), key=lambda e: (list(map(str, e.absolute_path)), e.message)
    ):
        where = "/".join(str(p) for p in error.absolute_path) or "(root)"
        problems.append(Problem(rel, "schema", f"{where}: {error.message}", entry_id))
    return problems


def _layout_problems(root: Path, path: Path, entry: KBEntry, rel: str) -> list[Problem]:
    problems: list[Problem] = []
    parts = path.relative_to(root).parts
    top = parts[0]
    if path.stem != entry.id:
        problems.append(
            Problem(
                rel, "id_mismatch", f"id {entry.id!r} does not equal the file name {path.stem!r}", entry.id
            )
        )
    if top == "k8s":
        if len(parts) != 3:
            problems.append(Problem(rel, "layout", "k8s entries live in k8s/<minor>/<id>.yaml", entry.id))
        elif entry.trigger == ANY_UPGRADE:
            problems.append(Problem(rel, "layout", "any_upgrade entries belong in readiness/", entry.id))
        elif parts[1] != entry.version:
            problems.append(
                Problem(
                    rel,
                    "version_mismatch",
                    f"directory {parts[1]!r} does not equal applies.version {entry.version!r}",
                    entry.id,
                )
            )
    elif top == "addons":
        if len(parts) != 3:
            problems.append(
                Problem(rel, "layout", "add-on entries live in addons/<component>/<id>.yaml", entry.id)
            )
        elif parts[1] != entry.component:
            problems.append(
                Problem(
                    rel,
                    "component_mismatch",
                    f"directory {parts[1]!r} does not equal component {entry.component!r}",
                    entry.id,
                )
            )
    elif top == "readiness":
        if len(parts) != 2:
            problems.append(Problem(rel, "layout", "readiness entries live in readiness/<id>.yaml", entry.id))
        elif entry.trigger != ANY_UPGRADE:
            problems.append(
                Problem(rel, "layout", "readiness entries need applies.trigger: any_upgrade", entry.id)
            )
    return problems


def _content_problems(entry: KBEntry, rel: str) -> list[Problem]:
    """Rules the schema cannot express: remediation hint, placeholders, parseable params."""
    problems: list[Problem] = []
    if severity_rank(entry.severity) > severity_rank("low") and not (entry.remediation_hint or "").strip():
        problems.append(
            Problem(rel, "remediation_hint", "remediation_hint is required above severity low", entry.id)
        )
    try:
        names = {name for _, name, _, _ in string.Formatter().parse(entry.message) if name is not None}
    except ValueError as exc:
        problems.append(Problem(rel, "message", f"message is not a valid template: {exc}", entry.id))
    else:
        unknown = sorted(names - MESSAGE_PLACEHOLDERS)
        if unknown:
            problems.append(Problem(rel, "message", f"unknown placeholders {unknown}", entry.id))
    params = entry.params
    for key in ("nodes_losing_label", "nodes_gaining_taint"):
        if key in params:
            try:
                parse_label_selector(str(params[key]))
            except SelectorError as exc:
                problems.append(
                    Problem(rel, "params", f"{key}: not a Kubernetes label selector: {exc}", entry.id)
                )
    if entry.check_kind in ("field_removed", "default_changed") and "path" in params:
        try:
            parse_path(str(params["path"]))
        except PathError as exc:
            problems.append(Problem(rel, "params", f"path: {exc}", entry.id))
    if entry.check_kind == "node_requirement" and {"source", "field", "at_risk_when"} <= params.keys():
        try:
            NodeRequirementSpec.from_params(params)
        except NodeRequirementParamsError as exc:
            problems.append(Problem(rel, "params", str(exc), entry.id))
    if entry.check_kind == "config_value" and "path" in params:
        try:
            parse_config_path(str(params["path"]))
        except PathError as exc:
            problems.append(Problem(rel, "params", f"path: {exc}", entry.id))
    if entry.check_kind == "config_value" and isinstance(params.get("at_risk_when"), Mapping):
        try:
            Predicate.from_params(params["at_risk_when"])
        except PredicateError as exc:
            problems.append(Problem(rel, "params", f"at_risk_when: {exc}", entry.id))
    if entry.check_kind == "component_version":
        try:
            ComponentSpec.from_params(params)
        except ComponentParamsError as exc:
            problems.append(Problem(rel, "params", str(exc), entry.id))
    if entry.check_kind == "flag_removed":
        try:
            FlagSpec.from_params(params)
        except FlagParamsError as exc:
            problems.append(Problem(rel, "params", str(exc), entry.id))
    try:
        parse_applicability(entry.when_detected, entry.unless_detected)
    except ComponentParamsError as exc:
        problems.append(Problem(rel, "params", str(exc), entry.id))
    return problems


def _fixture_problems(root: Path, entry: KBEntry, rel: str) -> tuple[list[Problem], dict[str, Fixture]]:
    problems: list[Problem] = []
    fixtures: dict[str, Fixture] = {}
    if not entry.fixtures:
        return problems, fixtures  # the schema lets only a `manual` entry omit its fixtures
    for polarity in ("positive", "negative"):
        relpath = entry.fixtures[polarity]
        path = (root / relpath).resolve()
        if not path.is_dir():
            problems.append(
                Problem(rel, "fixture_missing", f"{polarity} fixture {relpath!r} does not exist", entry.id)
            )
            continue
        if not (path / "meta.yaml").is_file():
            problems.append(
                Problem(rel, "fixture_invalid", f"{polarity} fixture {relpath!r} has no meta.yaml", entry.id)
            )
            continue
        try:
            expected = load_expect(path)
        except ExpectError as exc:
            problems.append(Problem(rel, "expect_invalid", f"{polarity}: {exc}", entry.id))
            continue
        if polarity == "negative" and expected:
            problems.append(
                Problem(rel, "expect_invalid", "negative fixture must expect findings: []", entry.id)
            )
            continue
        if polarity == "positive":
            if not expected and entry.check_kind != "manual":
                problems.append(
                    Problem(rel, "expect_invalid", "positive fixture expects no findings", entry.id)
                )
                continue
            others = sorted({e.kb_id for e in expected if e.kb_id != entry.id})
            if others:
                problems.append(
                    Problem(
                        rel,
                        "expect_invalid",
                        f"positive fixture expects findings of other entries {others}",
                        entry.id,
                    )
                )
                continue
        fixtures[polarity] = Fixture(entry.id, polarity, path, tuple(expected))
    return problems, fixtures


def load_kb(
    root: str | Path, *, schema_path: str | Path | None = None, check_fixtures: bool = True
) -> KnowledgeBase:
    """Load every entry under `root`. Bad entries become problems and are left out of `entries`."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise KBError(f"KB directory {root} does not exist")
    schema = Path(schema_path).resolve() if schema_path is not None else root / SCHEMA_RELPATH
    if not schema.is_file():
        raise KBError(
            f"KB schema {schema} does not exist (pass --schema, or add {SCHEMA_RELPATH.as_posix()})"
        )
    validator = load_schema(schema)
    files = entry_files(root)
    kb = KnowledgeBase(root=root, schema_path=schema, version=kb_version(root, files))

    entries: list[KBEntry] = []
    seen: dict[str, str] = {}
    referenced: set[Path] = set()
    for path in files:
        rel = _rel(root, path)
        try:
            doc = load_one(path)
        except YamlError as exc:
            kb.problems.append(Problem(rel, "yaml", str(exc)))
            continue
        entry_id = doc.get("id") if isinstance(doc, Mapping) and isinstance(doc.get("id"), str) else None
        fixtures_field = doc.get("fixtures") if isinstance(doc, Mapping) else None
        if isinstance(fixtures_field, Mapping):
            referenced.update((root / str(p)).resolve() for p in fixtures_field.values())
        schema_problems = _schema_problems(validator, doc, rel, entry_id)
        if schema_problems:
            kb.problems.extend(schema_problems)
            continue
        entry = KBEntry.from_dict(doc, path)
        problems = _layout_problems(root, path, entry, rel) + _content_problems(entry, rel)
        if entry.id in seen:
            problems.append(
                Problem(rel, "duplicate_id", f"id {entry.id!r} is also used by {seen[entry.id]}", entry.id)
            )
        seen.setdefault(entry.id, rel)
        if check_fixtures:
            fixture_problems, fixtures = _fixture_problems(root, entry, rel)
            problems.extend(fixture_problems)
            kb.fixtures[entry.id] = fixtures
        if problems:
            kb.problems.extend(problems)
            continue
        entries.append(entry)
    if check_fixtures:
        kb.problems.extend(_orphan_fixtures(root, referenced))
    kb.entries = tuple(sorted(entries, key=lambda e: e.id))
    kb.problems.sort()
    return kb


def _orphan_fixtures(root: Path, referenced: set[Path]) -> list[Problem]:
    """`fixtures/<id>/<polarity>` directories that no entry file references."""
    base = root / "fixtures"
    if not base.is_dir():
        return []
    return [
        Problem(_rel(root, d), "fixture_orphan", "no KB entry references this fixture directory")
        for d in sorted(p for p in base.glob("*/*") if p.is_dir())
        if d.resolve() not in referenced
    ]


def select_entries(
    entries: Sequence[KBEntry], current: str, target: str, *, include_readiness: bool = False
) -> list[KBEntry]:
    """Entries triggered by current -> target (every minor in between), plus any_upgrade when asked.

    Retired entries never apply.
    """
    out = []
    for entry in entries:
        if entry.review_status == "retired":
            continue
        if entry.is_readiness and not include_readiness:
            continue
        try:
            if entry.applies_to(current, target):
                out.append(entry)
        except VersionError:
            continue
    return out
