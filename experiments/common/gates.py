"""Integrity gates that run before every `--final` experiment run (experiment-run skill, "Pre-registration
and gates"). A failed gate refuses the run; every result is written to the run's `gates.json`.

- `clean_tree` (all): `git status --porcelain --untracked-files=all` is empty.
- `sandbox_context` (all): the experiment has no mutating cluster steps, or the current kube context
  matches a pattern in the sandbox-contexts file under `.claude/` (read only; only the user edits it).
- `prereg_committed` (all): the experiment's `## <EXP>` section of `experiments/PREREG.md` is in HEAD,
  equals the working tree, carries no `DRAFT` or `AUTHOR: confirm` marker, and its text before
  `### Amendments` is unchanged since the first commit in which it was frozen.
- `frozen_paths` (E1): the files that decide what is measured and how it is scored (`FROZEN_PATHS`: the
  config, the kubepug database, views, analysis and normalisation) equal their content at the PREREG
  freeze commit, or the section's `### Amendments` names each changed path.
- `frozen_detectors` (E2): `experiments/e2/frozen/detectors.yaml` exists, its sha256 is written in the
  frozen E2 section, it equals the chart's `intelligence.runtime` defaults (what the runs install), and
  its fit and calibration run ids do not overlap the evaluation run ids of `experiments/e2/config.yaml`.
- `kb_tag` (E1): the pre-registered `kb-v*` tag exists, `git diff --quiet <tag> -- kb/` holds, and `kb/`
  has no untracked files.

The checks read git history, not just the files: a PREREG edited after the freeze without an amendment,
or a KB that drifted from its tag, refuses the run even when the files look right.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

PREREG_REL = "experiments/PREREG.md"
SANDBOX_FILE_REL = ".claude/sandbox-contexts"
DRAFT_MARKERS = ("DRAFT", "AUTHOR: confirm")
AMENDMENTS_HEADING = re.compile(r"^###\s+Amendments\b", re.MULTILINE)
KB_TAG_RE = re.compile(r"^kb-v\d+(?:\.\d+)*$")


class GateError(RuntimeError):
    """A gate refused the run."""


@dataclass
class GateResult:
    name: str
    passed: bool
    detail: str
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- git helpers


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run git in `repo` (no shell, text output, LF-normalised by the caller where it matters)."""
    return subprocess.run(  # noqa: S603 - fixed executable, arguments are not user input
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def head_sha(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n")


# ---------------------------------------------------------------- PREREG sections


def prereg_section(text: str, experiment: str) -> str | None:
    """The `## <EXPERIMENT>` section (heading line included) up to the next level-2 heading, or None."""
    text = _lf(text)
    heading = re.compile(rf"^##\s+{re.escape(experiment)}\b.*$", re.MULTILINE)
    match = heading.search(text)
    if not match:
        return None
    rest = text[match.end() :]
    nxt = re.search(r"^##\s+\S", rest, re.MULTILINE)
    end = match.end() + (nxt.start() if nxt else len(rest))
    return text[match.start() : end].rstrip() + "\n"


def frozen_body(section: str) -> str:
    """The part of a section that may not change after the freeze: everything before `### Amendments`."""
    match = AMENDMENTS_HEADING.search(section)
    return (section[: match.start()] if match else section).rstrip() + "\n"


def draft_markers(section: str) -> list[str]:
    return [m for m in DRAFT_MARKERS if m in section]


# ---------------------------------------------------------------- gates


def gate_clean_tree(repo: Path) -> GateResult:
    out = git(repo, "status", "--porcelain=v1", "--untracked-files=all").stdout
    dirty = [line for line in out.splitlines() if line.strip()]
    if dirty:
        return GateResult(
            "clean_tree",
            False,
            f"{len(dirty)} uncommitted or untracked paths; commit or remove them first",
            {"paths": dirty[:50], "count": len(dirty)},
        )
    return GateResult("clean_tree", True, "working tree clean", {"head": head_sha(repo)})


def load_sandbox_patterns(repo: Path) -> list[str]:
    path = repo / SANDBOX_FILE_REL
    if not path.is_file():
        return []
    patterns = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            patterns.append(line)
    return patterns


def _current_context() -> str | None:
    try:
        out = subprocess.run(
            ["kubectl", "config", "current-context"],  # noqa: S607 - read-only kubectl call
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = out.stdout.strip()
    return value or None


def gate_sandbox_context(
    repo: Path,
    *,
    mutating: bool,
    context: str | None = None,
    current_context: Callable[[], str | None] = _current_context,
) -> GateResult:
    """Mutating steps need a sandbox context. An experiment without them never contacts a cluster here."""
    if not mutating:
        return GateResult(
            "sandbox_context",
            True,
            "no mutating cluster steps in this experiment; no cluster was contacted",
            {"mutating": False},
        )
    ctx = context or current_context()
    patterns = load_sandbox_patterns(repo)
    if not ctx:
        return GateResult("sandbox_context", False, "no kube context to check", {"mutating": True})
    ok = any(fnmatch.fnmatchcase(ctx, p) for p in patterns)
    detail = f"context {ctx!r} {'matches' if ok else 'matches none of'} {patterns}"
    return GateResult("sandbox_context", ok, detail, {"mutating": True, "context": ctx, "patterns": patterns})


def _commits_touching(repo: Path, rel: str) -> list[tuple[str, str]]:
    out = git(repo, "log", "--reverse", "--format=%H %cI", "--", rel, check=False).stdout
    commits = []
    for line in out.splitlines():
        sha, _, date = line.partition(" ")
        if sha:
            commits.append((sha, date))
    return commits


def _blob(repo: Path, rev: str, rel: str) -> str | None:
    res = git(repo, "show", f"{rev}:{rel}", check=False)
    return _lf(res.stdout) if res.returncode == 0 else None


def gate_prereg_committed(repo: Path, experiment: str, prereg_rel: str = PREREG_REL) -> GateResult:
    name = "prereg_committed"
    committed = _blob(repo, "HEAD", prereg_rel)
    if committed is None:
        return GateResult(name, False, f"{prereg_rel} is not committed in HEAD")
    section = prereg_section(committed, experiment)
    if section is None:
        return GateResult(name, False, f"HEAD:{prereg_rel} has no '## {experiment}' section")
    path = repo / prereg_rel
    if not path.is_file() or _lf(path.read_text(encoding="utf-8")) != committed:
        return GateResult(name, False, f"{prereg_rel} in the working tree differs from HEAD; commit it first")
    markers = draft_markers(section)
    if markers:
        return GateResult(
            name,
            False,
            f"the committed {experiment} section still carries {markers}: the author must resolve them",
            {"markers": markers},
        )
    # The freeze commit: the first commit where the section exists without draft markers.
    freeze_sha = freeze_date = None
    freeze_body = None
    for sha, date in _commits_touching(repo, prereg_rel):
        text = _blob(repo, sha, prereg_rel)
        sec = prereg_section(text, experiment) if text is not None else None
        if sec is not None and not draft_markers(sec):
            freeze_sha, freeze_date, freeze_body = sha, date, frozen_body(sec)
            break
    if freeze_sha is None or freeze_body is None:  # pragma: no cover - HEAD itself qualifies
        return GateResult(name, False, "no commit with a frozen section found in history")
    head_body = frozen_body(section)
    data = {
        "freeze_commit": freeze_sha,
        "freeze_date": freeze_date,
        "section_sha256": _sha256_text(section),
        "frozen_body_sha256": _sha256_text(head_body),
        "has_amendments": bool(AMENDMENTS_HEADING.search(section)),
    }
    if head_body != freeze_body:
        return GateResult(
            name,
            False,
            f"the {experiment} section changed after its freeze in {freeze_sha[:12]} "
            "outside '### Amendments'",
            data,
        )
    return GateResult(name, True, f"{experiment} section frozen in {freeze_sha[:12]} ({freeze_date})", data)


def gate_kb_tag(repo: Path, tag: str) -> GateResult:
    name = "kb_tag"
    if not KB_TAG_RE.match(tag):
        return GateResult(name, False, f"{tag!r} is not a kb-v* tag")
    res = git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}", check=False)
    if res.returncode != 0:
        return GateResult(name, False, f"tag {tag} does not exist")
    tag_commit = res.stdout.strip()
    tags = [t for t in git(repo, "tag", "-l", "kb-v*", "--sort=-v:refname").stdout.split() if t]
    diff = git(repo, "diff", "--quiet", tag, "--", "kb/", check=False)
    untracked = git(repo, "ls-files", "--others", "--exclude-standard", "--", "kb/").stdout.split()
    data = {"tag": tag, "tag_commit": tag_commit, "kb_tags": tags, "newest_kb_tag": tags[0] if tags else None}
    if diff.returncode != 0:
        return GateResult(name, False, f"kb/ differs from {tag} (git diff --quiet {tag} -- kb/)", data)
    if untracked:
        data["untracked"] = untracked[:50]
        return GateResult(name, False, f"kb/ has {len(untracked)} untracked files", data)
    return GateResult(name, True, f"kb/ equals {tag} ({tag_commit[:12]})", data)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Files that decide what an experiment measures and how it is scored. After the PREREG freeze they may
# change only with an amendment that names them (otherwise a scoring rule could be tuned on results).
FROZEN_PATHS = {
    "E1": (
        "experiments/e1/config.yaml",
        "experiments/e1/baselines",
        "experiments/e1/views.py",
        "experiments/e1/analyze.py",
        "experiments/common/normalize.py",
    ),
    # E2 measures the product itself: its code, chart and scenarios are frozen with the plan.
    "E2": (
        "experiments/e2/config.yaml",
        "experiments/e2/frozen",
        "experiments/e2/analyze.py",
        "experiments/e2/run.py",
        "core/kubepulse",
        "core/pyproject.toml",
        "core/uv.lock",
        "core/Dockerfile",
        "agent",
        "charts/kubepulse",
        "hack/images.sh",
        "hack/install.sh",
        "testbed",
        "scenarios/run.sh",
        "scenarios/lib",
        "scenarios/S1-reddit-rr",
        "scenarios/S4-cni-mtu-mismatch",
        "scenarios/S5-coredns-misconfig",
        "scenarios/S7-memory-oom",
        "scenarios/S8-bad-app-rollout",
    ),
}
E2_CONFIG_REL = "experiments/e2/config.yaml"
E2_DETECTORS_REL = "experiments/e2/frozen/detectors.yaml"
E2_CHART_VALUES_REL = "charts/kubepulse/values.yaml"


def gate_frozen_paths(
    repo: Path, experiment: str, prereg: GateResult, paths: Sequence[str] | None = None
) -> GateResult:
    """Each path equals its content at the PREREG freeze commit, or the section's amendments name it."""
    name = "frozen_paths"
    paths = tuple(paths if paths is not None else FROZEN_PATHS.get(experiment, ()))
    freeze = prereg.data.get("freeze_commit")
    if not prereg.passed or not freeze:
        return GateResult(
            name, False, "needs a frozen PREREG section (see prereg_committed)", {"paths": paths}
        )
    committed = _blob(repo, "HEAD", PREREG_REL) or ""
    section = prereg_section(committed, experiment) or ""
    match = AMENDMENTS_HEADING.search(section)
    amendments = section[match.end() :] if match else ""
    changed = [p for p in paths if git(repo, "diff", "--quiet", freeze, "--", p, check=False).returncode != 0]
    uncovered = [p for p in changed if p not in amendments]
    data = {"freeze_commit": freeze, "paths": list(paths), "changed": changed, "uncovered": uncovered}
    if uncovered:
        return GateResult(
            name,
            False,
            f"changed since the freeze ({freeze[:12]}) without an amendment naming them: {uncovered}",
            data,
        )
    detail = "unchanged since the freeze" if not changed else f"changed with amendments: {changed}"
    return GateResult(name, True, detail, data)


def e2_run_ids(config: dict[str, Any]) -> list[str]:
    """The evaluation run ids of the frozen schedule, in slot order."""
    return [str(run["id"]) for slot in config["schedule"] for run in slot["runs"]]


def gate_frozen_detectors(repo: Path) -> GateResult:
    """E2's detector settings are the ones the PREREG names, the ones the chart installs, and fitted on
    no evaluation run (experiment-run skill, "Pre-registration and gates")."""
    name = "frozen_detectors"
    path = repo / E2_DETECTORS_REL
    if not path.is_file():
        return GateResult(name, False, f"{E2_DETECTORS_REL} does not exist")
    text = _lf(path.read_text(encoding="utf-8"))
    digest = _sha256_text(text)
    data: dict[str, Any] = {"path": E2_DETECTORS_REL, "sha256": digest}
    section = prereg_section(_blob(repo, "HEAD", PREREG_REL) or "", "E2") or ""
    if digest not in section:
        return GateResult(name, False, f"the committed E2 section does not name sha256 {digest}", data)
    frozen = yaml.safe_load(text) or {}
    chart = yaml.safe_load((repo / E2_CHART_VALUES_REL).read_text(encoding="utf-8"))
    if frozen.get("runtime") != chart["intelligence"]["runtime"]:
        return GateResult(name, False, f"differs from intelligence.runtime in {E2_CHART_VALUES_REL}", data)
    config = yaml.safe_load((repo / E2_CONFIG_REL).read_text(encoding="utf-8"))
    used = {str(r) for key in ("fit_run_ids", "calibration_run_ids") for r in frozen.get(key) or []}
    overlap = sorted(used & set(e2_run_ids(config)))
    data["fit_and_calibration_runs"] = sorted(used)
    if overlap:
        return GateResult(name, False, f"fitted or calibrated on evaluation runs: {overlap}", data)
    return GateResult(name, True, f"sha256 {digest[:12]} as pre-registered; equals the chart defaults", data)


# ---------------------------------------------------------------- entry point


def run_gates(
    repo: Path,
    experiment: str,
    *,
    mutating: bool,
    kb_tag: str | None = None,
    context: str | None = None,
    current_context: Callable[[], str | None] = _current_context,
) -> list[GateResult]:
    """Every gate for `experiment`; never raises for a failed gate (see `require`)."""
    prereg = gate_prereg_committed(repo, experiment)
    results = [
        gate_clean_tree(repo),
        gate_sandbox_context(repo, mutating=mutating, context=context, current_context=current_context),
        prereg,
    ]
    if experiment in FROZEN_PATHS:
        results.append(gate_frozen_paths(repo, experiment, prereg))
    if experiment == "E1":
        if kb_tag is None:
            results.append(GateResult("kb_tag", False, "E1 needs a pre-registered kb-v* tag"))
        else:
            results.append(gate_kb_tag(repo, kb_tag))
    if experiment == "E2":
        results.append(gate_frozen_detectors(repo))
    return results


def require(results: Sequence[GateResult]) -> None:
    failed = [r for r in results if not r.passed]
    if failed:
        raise GateError("; ".join(f"{r.name}: {r.detail}" for r in failed))


def write_gates_json(path: Path, results: Sequence[GateResult], *, mode: str) -> None:
    doc = {
        "mode": mode,
        "passed": all(r.passed for r in results) if mode == "final" else None,
        "gates": [r.to_dict() for r in results],
    }
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
