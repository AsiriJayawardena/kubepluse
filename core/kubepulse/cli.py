"""The `kubepulse` command-line interface.

```
kubepulse analyze (--snapshot DIR | --from-manifests DIR [--nodes-from DIR]) --target 1.NN
                  [--current 1.NN] [--kb DIR] [--schema FILE] [--include-readiness]
                  [--format json|md] [--out FILE]
kubepulse diff A B [--format json|md] [--include-status]
kubepulse remediate --snapshot DIR (--target 1.NN [--current 1.NN] [--finding ID] | --incident FILE)
                    [--mode list|text] [--by model|rules|random] [--second-try reason|plain|off] [--seed N]
                    [--logs] [--out FILE] [--fix FILE]
                    [--base-url URL --model NAME [--api-key-file FILE] --audit FILE | --replay FILE]
                    (every option: `kubepulse remediate --help` and data-formats §12)
kubepulse kb validate DIR [--schema FILE] [--output text|json]
kubepulse openapi [--out FILE]
kubepulse relnotes build [--first 1.24] [--last 1.37] [--ref master] [--commit SHA] [--retrieved DATE]
                         [--from-dir DIR] [--cache-dir DIR] [--out FILE]
kubepulse serve [--config FILE] [--context CTX] [--namespace NS] [--data-dir DIR] [--kb DIR]
                [--token-file FILE] [--llm-api-key-file FILE] [--metrics-auth-dir DIR]
                [--ui-dir DIR] [--host ADDR] [--port 8080] [--metrics-port 8081] [--no-leader-elect]
kubepulse fixer (--allow-namespace NS | --allow-object APIVERSION/KIND/NAMESPACE/NAME) ...
                [--max-per-hour 4] [--namespace NS] [--port 8081]
kubepulse replay --frame FILE [--config FILE] [--detector NAME ...] [--model-path DIR]
                 [--context FILE] [--start TS] [--end TS] [--seed N] [--run-id ID ...]
                 [--data-dir DIR] [--per-window] [--out FILE]
kubepulse models list
kubepulse models fetch NAME --dest DIR
```

Exit codes:
- `analyze`: 0 when no finding is `high` or above, 3 when one is, 2 on a usage or input error.
- `kb validate`: 0 when the KB is clean, 1 when it has problems, 2 on a usage or input error.
- `remediate`: 0 when it has a result, 1 when the model gave no usable answer, 2 on a usage or input error.
- everything else: 0 on success, 2 on a usage or input error.

`generated_at` is the current UTC time, or `SOURCE_DATE_EPOCH` when that is set (reproducible runs).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kubepulse import __version__
from kubepulse.kb.loader import KBError, KnowledgeBase, load_kb
from kubepulse.kb.model import severity_rank
from kubepulse.prechange.analyzer import AnalysisInputError, analyze
from kubepulse.prechange.fixtures import run_all
from kubepulse.prechange.inputs import load_analysis_input, load_manifests
from kubepulse.prechange.report import diff_markdown, findings_markdown
from kubepulse.snapshot.diff import diff_snapshots
from kubepulse.snapshot.formats import FORMAT, NODEFACTS_FORMAT, SnapshotError
from kubepulse.snapshot.reader import load_snapshot

EXIT_OK = 0
EXIT_PROBLEMS = 1
EXIT_USAGE = 2
EXIT_HIGH_RISK = 3

# The repository's kb/, resolved from this file (core/kubepulse/cli.py -> <repo>/kb), not the cwd.
DEFAULT_KB = Path(__file__).resolve().parents[2] / "kb"


def _err(message: str) -> None:
    print(f"kubepulse: {message}", file=sys.stderr)


def _generated_at() -> str | None:
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch is None:
        return None
    try:
        return datetime.fromtimestamp(int(epoch), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError):
        _err(f"ignoring invalid SOURCE_DATE_EPOCH {epoch!r}")
        return None


def _null_device(out: str) -> bool:
    """`/dev/null` or the platform's null device. On Windows that is `nul` in any directory (Git
    Bash turns `/dev/null` into `nul` for Windows programs), and `/dev/null` itself names no file."""
    if out in ("/dev/null", os.devnull):
        return True
    return os.name == "nt" and Path(out).name.rstrip(": ").upper() == "NUL"


def _emit(text: str, out: str | None) -> None:
    """Write `text` to stdout or `out`. A regular file is replaced atomically (written beside it,
    then renamed); a device, pipe or the null device is written directly, since nothing can be
    renamed onto it (`--out /dev/null`, `--out nul` on Windows)."""
    if out is None:
        sys.stdout.write(text)
        return
    path = Path(out)
    special = _null_device(out) or (path.exists() and not path.is_file() and not path.is_dir())
    if special:
        target = Path(os.devnull) if _null_device(out) else path
        with target.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return
    parent = path.parent  # `Path("out.md").parent` is `.`
    # A unique name beside the target (never a fixed `<name>.tmp` another run could share), removed
    # when anything fails before the rename.
    fd, tmp_name = tempfile.mkstemp(dir=parent, prefix=path.name + ".", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        mode = path.stat().st_mode if path.is_file() else 0o666 & ~_umask()
        tmp.chmod(mode & 0o7777)  # mkstemp makes it 0600; keep the usual permissions
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _umask() -> int:
    """The process umask (reading it means setting it; the CLI is single-threaded)."""
    mask = os.umask(0o022)
    os.umask(mask)
    return mask


# ---------------------------------------------------------------- version


def _cmd_version(_: argparse.Namespace) -> int:
    print(f"kubepulse {__version__}")
    print(f"formats: {FORMAT}, {NODEFACTS_FORMAT}")
    return EXIT_OK


# ---------------------------------------------------------------- snapshot validate


def _summary(snapshot_dir: str) -> dict[str, Any]:
    snap = load_snapshot(snapshot_dir)
    meta = snap.meta
    return {
        "path": str(snap.path),
        "form": snap.form,
        "format": meta.format,
        "id": snap.id,
        "id_verified": snap.form == "directory",
        "source": meta.source,
        "collected_at": meta.collected_at,
        "server_version": meta.server_version,
        "current_minor": snap.current_minor,
        "target_version": meta.target_version,
        "objects": len(snap.objects),
        "kinds": snap.kind_counts(),
        "nodes": len(snap.objects_of("Node")),
        "nodefacts": len(snap.nodefacts),
        "warnings": list(meta.warnings),
    }


def _cmd_snapshot_validate(args: argparse.Namespace) -> int:
    try:
        summary = _summary(args.dir)
    except (SnapshotError, OSError) as exc:
        print(f"kubepulse: invalid snapshot {args.dir}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.output == "json":
        print(json.dumps(summary, indent=2, sort_keys=True))
        return EXIT_OK
    id_note = "verified" if summary["id_verified"] else "computed from fixture"
    print(f"snapshot OK: {summary['path']}")
    print(f"  format:     {summary['format']} ({summary['form']})")
    print(f"  id:         {summary['id']} ({id_note})")
    print(f"  source:     {summary['source']}")
    if summary["collected_at"]:
        print(f"  collected:  {summary['collected_at']}")
    print(f"  version:    {summary['server_version'] or '-'} (minor {summary['current_minor'] or 'unknown'})")
    if summary["target_version"]:
        print(f"  target:     {summary['target_version']}")
    print(f"  objects:    {summary['objects']} in {len(summary['kinds'])} kinds, {summary['nodes']} nodes")
    print(f"  nodefacts:  {summary['nodefacts']} records")
    print(f"  warnings:   {len(summary['warnings'])}")
    for warning in summary["warnings"]:
        print(f"    - {warning}")
    return EXIT_OK


# ---------------------------------------------------------------- analyze


def _load_kb(args: argparse.Namespace) -> KnowledgeBase:
    """The knowledge base of `--kb` without the entries that have problems. Raises KBError."""
    kb = load_kb(args.kb, schema_path=args.schema, check_fixtures=False)
    if kb.problems:
        bad = sorted({p.entry_id or p.path for p in kb.problems})
        _err(f"{len(bad)} KB entries have problems and are skipped (run `kubepulse kb validate {kb.root}`)")
    return kb


def _add_kb_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--kb", default=str(DEFAULT_KB), metavar="DIR", help="KB directory (default: the repo's kb/)"
    )
    parser.add_argument(
        "--schema", metavar="FILE", help="KB schema (default: <kb>/schema/kb-entry.schema.json)"
    )


def _cmd_analyze(args: argparse.Namespace) -> int:
    if args.nodes_from and not args.from_manifests:
        _err("--nodes-from needs --from-manifests")
        return EXIT_USAGE
    try:
        if args.snapshot:
            loaded = load_analysis_input(args.snapshot)
            snapshot, helm = loaded.snapshot, loaded.helm_releases
        else:
            snapshot = load_manifests(args.from_manifests, args.nodes_from)
            helm = ()
    except (SnapshotError, OSError) as exc:
        _err(f"cannot load input: {exc}")
        return EXIT_USAGE
    try:
        kb = _load_kb(args)
        result = analyze(
            snapshot,
            kb.entries,
            target=args.target,
            current=args.current,
            include_readiness=args.include_readiness,
            kb_version=kb.version,
            generated_at=_generated_at(),
            helm_releases=helm,
        )
    except (KBError, AnalysisInputError) as exc:
        _err(str(exc))
        return EXIT_USAGE
    document = result.to_dict()
    if args.format == "md":
        text = findings_markdown(document)
    else:
        text = json.dumps(document, indent=2, sort_keys=False, ensure_ascii=False) + "\n"
    try:
        _emit(text, args.out)
    except OSError as exc:
        _err(f"cannot write {args.out}: {exc}")
        return EXIT_USAGE
    top = result.max_severity
    if args.out:
        _err(f"{len(result.findings)} findings (highest: {top or 'none'}) written to {args.out}")
    return EXIT_HIGH_RISK if top is not None and severity_rank(top) >= severity_rank("high") else EXIT_OK


# ---------------------------------------------------------------- remediate


def _remediate_misuse(args: argparse.Namespace) -> str | None:
    """Options that do not go together: a run must never look as if it had done what it did not do."""
    from kubepulse.service.settings import is_cluster_local

    asks = args.mode == "text" or args.by in (None, "model")
    given = args.base_url or args.replay
    if args.incident and (args.finding or args.current):
        return "--finding and --current belong to --target"
    if args.mode == "text" and (args.by or args.none or args.keep_dropped):
        return "--by, --none and --keep-dropped need --mode list"
    if args.second_try and (args.mode != "text" or args.incident):
        return (
            "--second-try needs --mode text and --target: it is for a patch that a model writes for a finding"
        )
    if args.logs and not (args.incident and args.evidence != "object"):
        return (
            "--logs needs --incident, and an evidence level above object: only an incident has log patterns"
        )
    if not asks and (given or args.none or args.audit or args.evidence or args.logs):
        return f"--by {args.by} asks no model: leave out the options for one"
    if asks and not given:
        return (
            "say which model to ask (--base-url and --model, or --replay), or who picks instead (--by rules)"
        )
    if not args.base_url and (args.model or args.api_key_file):
        return "--model and --api-key-file belong to --base-url"
    if args.base_url and not args.base_url.startswith(("http://", "https://")):
        return "--base-url starts with http:// or https://"
    if args.base_url and not (args.model and args.audit):
        return "--base-url needs --model, and --audit for the record of every request"
    if args.api_key_file and args.base_url.startswith("http://") and not is_cluster_local(args.base_url):
        return "--api-key-file needs an https address: over http, others on the way could read the key"
    if args.fix and Path(args.fix).exists():
        return f"{args.fix} exists already; --fix writes a new file"
    return None


def _remediate_case(args: argparse.Namespace) -> Any:
    """The finding or the incident that the options name (a `command.Case`)."""
    from kubepulse.fixes import command

    loaded = load_analysis_input(args.snapshot)
    if args.incident:
        try:
            document = json.loads(Path(args.incident).read_text(encoding="utf-8"))
        except ValueError as exc:
            raise command.InputError(f"{args.incident} holds no JSON: {exc}") from None
        return command.stored_incident(document, loaded.snapshot)
    kb = _load_kb(args)
    result = analyze(
        loaded.snapshot,
        kb.entries,
        target=args.target,
        current=args.current,
        include_readiness=True,
        kb_version=kb.version,
        generated_at=_generated_at(),
        helm_releases=loaded.helm_releases,
    )
    return command.finding_case(result.to_dict()["findings"], args.finding, kb.by_id(), loaded.snapshot)


def _remediate_provider(args: argparse.Namespace) -> Any:
    """The model to ask (an `LLMProvider`), or None when the options name none."""
    from kubepulse.fixes import command
    from kubepulse.remediation.credentials import ApiKeyFile
    from kubepulse.remediation.openai_compatible import OpenAICompatibleProvider
    from kubepulse.remediation.replay import ReplayProvider

    if args.replay:
        try:
            return ReplayProvider.load(Path(args.replay))
        except ValueError as exc:
            raise command.InputError(str(exc)) from None
    if not args.base_url:
        return None
    key = ApiKeyFile(Path(args.api_key_file) if args.api_key_file else None)
    if args.api_key_file and not key.present():
        raise command.InputError(f"{args.api_key_file} holds no API key")
    return OpenAICompatibleProvider(
        base_url=args.base_url, model=args.model, timeout_seconds=args.timeout, api_key=key.get
    )


def _cmd_remediate(args: argparse.Namespace) -> int:
    from kubepulse.fixer.allow import AllowList, NotAllowedError
    from kubepulse.fixes import command
    from kubepulse.fixes.model import ADVICE_ONLY, Policy

    if misuse := _remediate_misuse(args):
        _err(misuse)
        return EXIT_USAGE
    try:
        policy = ADVICE_ONLY
        if args.allow_namespace or args.allow_object:
            policy = Policy(
                AllowList.from_flags(args.allow_namespace, args.allow_object, own_namespace="kubepulse")
            )
        case, provider = _remediate_case(args), _remediate_provider(args)
        calls = command.Calls(Path(args.audit) if args.audit else None)
    except (SnapshotError, KBError, AnalysisInputError, NotAllowedError, command.InputError, OSError) as exc:
        _err(str(exc))
        return EXIT_USAGE
    options = command.Options(
        mode=args.mode,
        level=args.evidence or "full",
        by=args.by or "model",
        none=args.none or "word",
        seed=args.seed,
        keep_dropped=args.keep_dropped,
        second_try=args.second_try or "off",
        log_patterns=args.logs,
        policy=policy,
        temperature=args.temperature,
        max_tokens=args.max_tokens,
    )
    # From here on only a file that cannot be written is the caller's to correct. Anything else is a bug
    # and must not look like a wrong option.
    try:
        result = asyncio.run(command.remediate(case, options, provider, calls))
        _emit(json.dumps(result, indent=2, ensure_ascii=False) + "\n", args.out)
        if result["fix"] is not None and args.fix:
            _emit(json.dumps(result["fix"], indent=2, ensure_ascii=False) + "\n", args.fix)
    except OSError as exc:
        _err(f"cannot write a file: {exc}")
        return EXIT_USAGE
    if args.out:
        source = (result["fix"] or {}).get("source")
        _err(" - ".join(filter(None, (result["result"], source, result["error"]))))
    return EXIT_PROBLEMS if result["result"] == "no_answer" else EXIT_OK


def _add_remediate_parser(commands: Any) -> None:
    from kubepulse.fixes.choose import NONE_WAYS
    from kubepulse.remediation.again import SECOND_TRIES
    from kubepulse.remediation.pack import EVIDENCE_LEVELS

    p = commands.add_parser(
        "remediate",
        help="Look for a fix from stored data: a snapshot with a target version or a stored incident",
        description=(
            "Compute the possible fixes for one finding or incident from stored data, and let a model, the "
            "rules or chance pick one; or let a model write a patch. Changes no cluster. Exit 0: a result, "
            '"none" included; 1: the model gave no usable answer; 2: usage or input error.'
        ),
    )
    p.add_argument("--snapshot", required=True, metavar="DIR", help="The cluster: a snapshot directory")
    subject = p.add_mutually_exclusive_group(required=True)
    subject.add_argument("--target", metavar="1.NN", help="Analyze the snapshot for this Kubernetes minor")
    subject.add_argument(
        "--incident", metavar="FILE", help="An answer of GET /api/v1/incidents/{id}, taken with the snapshot"
    )
    p.add_argument("--current", metavar="1.NN", help="Current minor (default: from the snapshot)")
    p.add_argument("--finding", metavar="ID", help="Which finding: its id or KB id, when there are several")
    p.add_argument(
        "--mode",
        choices=("list", "text"),
        default="list",
        help="list (default): pick one of the computed changes; text: the model writes a patch",
    )
    p.add_argument(
        "--evidence",
        choices=EVIDENCE_LEVELS,
        help="How much the model is told (default: full, as the product)",
    )
    p.add_argument(
        "--by", choices=("model", "rules", "random"), help="Who picks from the list (default: model)"
    )
    p.add_argument(
        "--none",
        choices=NONE_WAYS,
        help='How the model can say "none of them" (default: word, as the product)',
    )
    p.add_argument(
        "--keep-dropped",
        action="store_true",
        help="Experiments: leave changes that would be dropped on the list",
    )
    p.add_argument(
        "--second-try",
        choices=SECOND_TRIES,
        help="--mode text: when a check stops the patch, ask once more and say why (reason), or only that "
        "it was not accepted (plain), or keep it at one request (off, the default)",
    )
    p.add_argument(
        "--logs",
        action="store_true",
        help="Put the log patterns of the incident file into the question (off unless given)",
    )
    p.add_argument(
        "--seed",
        type=int,
        default=0,
        help="For the order of the list, the random pick and the model (default 0)",
    )
    answers = p.add_mutually_exclusive_group()
    answers.add_argument(
        "--base-url", metavar="URL", help="An OpenAI-compatible server, for example an Ollama"
    )
    answers.add_argument(
        "--replay", metavar="FILE", help="Take the answers from an earlier audit file instead"
    )
    p.add_argument("--model", metavar="NAME", help="The model to ask")
    p.add_argument("--api-key-file", metavar="FILE", help="File with the server's API key")
    p.add_argument("--timeout", type=float, default=120, metavar="S", help="For one request (default 120)")
    p.add_argument("--temperature", type=float, default=0.2, metavar="T", help="Default 0.2")
    p.add_argument(
        "--max-tokens", type=int, metavar="N", help="For one answer (default: list 400, text 1500)"
    )
    p.add_argument("--audit", metavar="FILE", help="Add every request to this file, one JSON object per line")
    for flag, metavar, what in (
        ("--allow-namespace", "NS", "in this namespace"),
        ("--allow-object", "APIVERSION/KIND/NAMESPACE/NAME", "to this object"),
    ):
        p.add_argument(
            flag,
            action="append",
            default=[],
            metavar=metavar,
            help=f"Say what could be approved if the fixer may make changes {what} (repeatable)",
        )
    _add_kb_arguments(p)
    p.add_argument("--out", metavar="FILE", help="Write the result here instead of stdout")
    p.add_argument("--fix", metavar="FILE", help="Write the change alone here, for scenarios/remediate.sh")
    p.set_defaults(func=_cmd_remediate)


# ---------------------------------------------------------------- diff


def _cmd_diff(args: argparse.Namespace) -> int:
    try:
        a, b = load_snapshot(args.a), load_snapshot(args.b)
    except (SnapshotError, OSError) as exc:
        _err(f"cannot load snapshot: {exc}")
        return EXIT_USAGE
    document = diff_snapshots(a, b, include_status=args.include_status)
    if args.format == "md":
        sys.stdout.write(diff_markdown(document))
    else:
        sys.stdout.write(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    return EXIT_OK


# ---------------------------------------------------------------- kb validate


def _cmd_kb_validate(args: argparse.Namespace) -> int:
    try:
        kb = load_kb(args.dir, schema_path=args.schema, check_fixtures=True)
    except KBError as exc:
        _err(str(exc))
        return EXIT_USAGE
    fixtures = run_all(kb)
    failed = [r for r in fixtures if r.status == "fail"]
    ok = not kb.problems and not failed
    if args.output == "json":
        report = {
            "kb": str(kb.root),
            "kb_version": kb.version,
            "schema": str(kb.schema_path),
            "ok": ok,
            "entries": len(kb.entries),
            "problems": [p.to_dict() for p in kb.problems],
            "fixtures": [r.to_dict() for r in fixtures],
        }
        print(json.dumps(report, indent=2))
    else:
        for problem in kb.problems:
            print(f"{problem.path}: [{problem.code}] {problem.message}")
        for result in failed:
            for text in result.problems:
                print(f"{result.path}: [fixture_{result.polarity}] {text}")
        passed = len(fixtures) - len(failed)
        verdict = "KB OK" if ok else "KB has problems"
        print(
            f"{verdict}: {len(kb.entries)} valid entries, {len(kb.problems)} problems; "
            f"fixtures {passed} passed, {len(failed)} failed"
        )
    return EXIT_OK if ok else EXIT_PROBLEMS


# ---------------------------------------------------------------- openapi


def _cmd_openapi(args: argparse.Namespace) -> int:
    # Needs no cluster, config or store: the app is built with a stub service (api/app.py).
    from kubepulse.api.app import openapi_document

    text = json.dumps(openapi_document(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    try:
        _emit(text, args.out)
    except OSError as exc:
        _err(f"cannot write {args.out}: {exc}")
        return EXIT_USAGE
    return EXIT_OK


# ---------------------------------------------------------------- relnotes build


def _cmd_relnotes_build(args: argparse.Namespace) -> int:
    # Build time only; the one tool that touches the network (raw.githubusercontent.com).
    from kubepulse.remediation.relnotes import BUNDLED
    from kubepulse.remediation.relnotes.build_index import (
        BuildError,
        build_index,
        fetch_changelogs,
        resolve_commit,
        write_index,
    )
    from kubepulse.remediation.relnotes.parse import minor_key

    try:
        first, last = minor_key(args.first), minor_key(args.last)
        if first[0] != last[0] or first[1] > last[1]:
            raise BuildError("--first and --last must be minors of one major, first <= last")
        commit = args.commit
        if not args.from_dir and not commit:
            commit = resolve_commit(args.ref)  # pin: downloads and cited URLs use the sha
        files = fetch_changelogs(
            args.first,
            args.last,
            ref=commit if (commit and not args.from_dir) else args.ref,
            from_dir=Path(args.from_dir) if args.from_dir else None,
            cache_dir=Path(args.cache_dir) if args.cache_dir else None,
        )
        header, passages = build_index(files, ref=args.ref, commit=commit, retrieved=args.retrieved)
        out = Path(args.out) if args.out else BUNDLED
        size = write_index(out, header, passages)
    except (BuildError, ValueError, OSError) as exc:
        _err(f"relnotes build: {exc}")
        return EXIT_USAGE
    print(
        f"wrote {out} ({size} bytes, {header['passages']} passages, index {header['index_version']}, "
        f"minors {', '.join(header['minors']) or 'none'}"
        + (f", no changelog for {', '.join(header['missing'])}" if header["missing"] else "")
        + ")"
    )
    return EXIT_OK


# ---------------------------------------------------------------- replay and models (runtime detectors)


def _timestamp(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()


def _cmd_replay(args: argparse.Namespace) -> int:
    # Offline: a stored FeatureFrame, no cluster and no metrics store (runtime/replay.py).
    from kubepulse.runtime.engine import RuntimeEngine
    from kubepulse.runtime.frame import iso
    from kubepulse.runtime.registry import DetectorConfigError, params_of
    from kubepulse.runtime.replay import ReplayError, read_frame, replay, window_ends
    from kubepulse.runtime.types import RolloutContext, RolloutStep
    from kubepulse.service.settings import ConfigError, load_settings, parse_settings

    try:
        settings = load_settings(args.config) if args.config else parse_settings({})
        runtime = settings.intelligence.runtime
        detectors = runtime.detectors
        if args.detector:
            wanted = list(dict.fromkeys(args.detector))
            by_name = {d.name: d for d in detectors}
            unknown = [n for n in wanted if n not in by_name]
            if unknown:
                raise ValueError(f"--detector {', '.join(unknown)} is not in the configuration's detectors")
            detectors = [by_name[n].model_copy(update={"enabled": True}) for n in wanted]
        if args.model_path:
            detectors = [
                d.model_copy(update={"model_path": args.model_path}) if d.name in ("toto", "chronos") else d
                for d in detectors
            ]
        runtime = runtime.model_copy(update={"detectors": detectors})
        engine = RuntimeEngine.from_settings(
            runtime,
            cluster="replay",
            data_dir=Path(args.data_dir) if args.data_dir else None,
            seed=args.seed,
        )
        frame = read_frame(Path(args.frame))
        if args.run_id:
            frame.attrs["run_ids"] = list(args.run_id)
        ctx = None
        if args.context:
            doc = json.loads(Path(args.context).read_text(encoding="utf-8"))
            ctx = RolloutContext(
                rollout_id=str(doc["rollout_id"]),
                kind=str(doc.get("kind", "manual")),
                from_version=str(doc.get("from_version", "")),
                to_version=str(doc.get("to_version", "")),
                started_at=str(doc["started_at"]),
                ended_at=doc.get("ended_at"),
                steps=tuple(RolloutStep(**step) for step in doc.get("steps", [])),
                cohorts={k: tuple(v) for k, v in (doc.get("cohorts") or {}).items()},
            )
        ends = window_ends(frame, engine.window_seconds, _timestamp(args.start), _timestamp(args.end))
        result = replay(frame, engine, ends=ends, ctx=ctx)
    except (ConfigError, DetectorConfigError, ReplayError, ValueError, KeyError, TypeError, OSError) as exc:
        _err(f"replay: {exc}")
        return EXIT_USAGE
    document: dict[str, Any] = {
        "format": "kubepulse-replay/v1",
        "frame": {
            "file": Path(args.frame).name,
            "rows": len(frame),
            "run_ids": frame.attrs.get("run_ids", []),
        },
        "window_seconds": engine.window_seconds,
        "first_window": iso(ends[0]) if ends else None,
        "last_window": iso(ends[-1]) if ends else None,
        "windows": len(result.windows),
        "seed": args.seed,
        "detectors": [{"name": d.name, "params": dict(params_of(d))} for d in engine.detectors],
        "detections": [d.to_dict() for d in result.detections()],
        "recommendations": [w.recommendation.to_dict() for w in result.windows if w.recommendation],
        "cost": result.summary(),
    }
    if args.per_window:
        document["per_window"] = [
            {"ts": w.ts, "fitted": list(w.fitted), "costs": {n: c.to_dict() for n, c in w.costs.items()}}
            for w in result.windows
        ]
    try:
        _emit(json.dumps(document, indent=1, sort_keys=True, ensure_ascii=False) + "\n", args.out)
    except OSError as exc:
        _err(f"cannot write {args.out}: {exc}")
        return EXIT_USAGE
    return EXIT_OK


def _cmd_models_list(_: argparse.Namespace) -> int:
    from kubepulse.runtime.models import PINS

    for pin in PINS.values():
        size = sum(f.size for f in pin.files)
        print(
            f"{pin.name:<20} {pin.family:<8} {pin.repo}@{pin.revision[:12]} {pin.licence} "
            f"{pin.parameters / 1e6:.0f}M parameters, {size / 2**20:.0f} MiB"
        )
    return EXIT_OK


def _cmd_models_fetch(args: argparse.Namespace) -> int:
    # The one runtime command that touches the network (huggingface.co); never run at start-up.
    from kubepulse.runtime.models import PINS, FetchError, fetch

    if args.name not in PINS:
        _err(f"models fetch: unknown model {args.name}; known: {', '.join(PINS)}")
        return EXIT_USAGE
    try:
        dest = fetch(args.name, Path(args.dest))
    except (FetchError, OSError) as exc:
        _err(f"models fetch: {exc}")
        return EXIT_USAGE
    print(f"wrote {args.name} to {dest} (sizes and sha256 checked)")
    return EXIT_OK


# ---------------------------------------------------------------- fixer


def _cmd_fixer(args: argparse.Namespace) -> int:
    from kubepulse.fixer.allow import AllowList, NotAllowedError
    from kubepulse.fixer.run import StartError, run

    namespace = args.namespace or os.environ.get("POD_NAMESPACE") or ""
    try:
        allowed = AllowList.from_flags(
            args.allow_namespace, args.allow_object, own_namespace=namespace, max_per_hour=args.max_per_hour
        )
        run(namespace, allowed, port=args.port, log_level=args.log_level)
    except (NotAllowedError, StartError) as exc:
        _err(str(exc))
        return EXIT_USAGE
    return EXIT_OK


def _add_fixer_parser(commands: Any) -> None:
    from kubepulse.service.defaults import METRICS_PORT

    fixer = commands.add_parser(
        "fixer",
        help="Run the fixer: it applies changes that a person approved, and undoes them (ADR-0011)",
        description=(
            "Apply approved changes to workloads, and put the old values back when a change does not work. "
            "Runs only in a pod, with its own ServiceAccount. The flags decide what it may change, and "
            "nothing in the cluster can add to them. Exit 2 when start-up is refused."
        ),
    )
    fixer.add_argument(
        "--allow-namespace",
        action="append",
        default=[],
        metavar="NS",
        help="Allow changes to Deployments, StatefulSets, DaemonSets and PodDisruptionBudgets in this "
        "namespace (repeatable)",
    )
    fixer.add_argument(
        "--allow-object",
        action="append",
        default=[],
        metavar="APIVERSION/KIND/NAMESPACE/NAME",
        help="Allow changes to this one object (repeatable), for example v1/ConfigMap/kube-system/coredns; "
        "without a namespace for a cluster-scoped one: crd.projectcalico.org/v1/BGPPeer//my-peer",
    )
    fixer.add_argument(
        "--max-per-hour",
        type=int,
        default=4,
        metavar="N",
        help="How many changes it makes in an hour, undos not counted (1 to 20, default 4)",
    )
    fixer.add_argument(
        "--namespace", metavar="NS", help="KubePulse's own namespace (default: $POD_NAMESPACE)"
    )
    fixer.add_argument(
        "--port", type=int, default=METRICS_PORT, help="Port for /healthz, /readyz and /metrics"
    )
    fixer.add_argument("--log-level", default="info", choices=("debug", "info", "warning", "error"))
    fixer.set_defaults(func=_cmd_fixer)


# ---------------------------------------------------------------- serve


def _cmd_serve(args: argparse.Namespace) -> int:
    # Imported here: the service stack (FastAPI, SQLAlchemy, the Kubernetes client) is not needed by
    # the offline commands.
    from kubepulse.service.serve import ServeArgs, ServeError, serve

    serve_args = ServeArgs(
        config=Path(args.config),
        context=args.context,
        kubeconfig=args.kubeconfig,
        namespace=args.namespace,
        data_dir=Path(args.data_dir),
        kb_dir=Path(args.kb),
        kb_schema=Path(args.kb_schema) if args.kb_schema else None,
        token_file=Path(args.token_file) if args.token_file else None,
        llm_api_key_file=Path(args.llm_api_key_file),
        gitops_token_file=Path(args.gitops_token_file),
        metrics_auth_dir=Path(args.metrics_auth_dir) if args.metrics_auth_dir else None,
        ui_dir=Path(args.ui_dir),
        host=args.host,
        port=args.port,
        metrics_port=args.metrics_port,
        leader_elect=args.leader_elect,
        log_level=args.log_level,
    )
    try:
        return serve(serve_args)
    except ServeError as exc:
        _err(str(exc))
        return EXIT_USAGE


def _add_serve_parser(commands: Any) -> None:
    from kubepulse.service.defaults import (
        API_PORT,
        DEFAULT_CONFIG,
        DEFAULT_DATA_DIR,
        DEFAULT_GITOPS_TOKEN_FILE,
        DEFAULT_KB_DIR,
        DEFAULT_LLM_API_KEY_FILE,
        DEFAULT_TOKEN_FILE,
        DEFAULT_UI_DIR,
        METRICS_PORT,
    )

    serve = commands.add_parser(
        "serve",
        help="Run the kubepulse-core service (API :8080, metrics :8081)",
        description=(
            "Run kubepulse-core. Out of cluster, --context is required (the current context is never "
            "used); in a pod, in-cluster config is used. Exit 2 when start-up is refused."
        ),
    )
    serve.add_argument(
        "--config", default=str(DEFAULT_CONFIG), metavar="FILE", help="Core config (config.md)"
    )
    serve.add_argument("--context", metavar="CTX", help="Kube context (required out of cluster)")
    serve.add_argument(
        "--kubeconfig", metavar="FILE", help="Kubeconfig file (default: $KUBECONFIG or ~/.kube/config)"
    )
    serve.add_argument(
        "--namespace", metavar="NS", help="Core's namespace for the leader Lease (default: $POD_NAMESPACE)"
    )
    serve.add_argument(
        "--data-dir", default=str(DEFAULT_DATA_DIR), metavar="DIR", help="Store and snapshots (the PVC)"
    )
    serve.add_argument("--kb", default=str(DEFAULT_KB_DIR), metavar="DIR", help="Bundled KB directory")
    serve.add_argument(
        "--kb-schema", metavar="FILE", help="KB schema (default: <kb>/schema/kb-entry.schema.json)"
    )
    serve.add_argument(
        "--token-file",
        metavar="FILE",
        help=f"Dashboard token file for auth mode token (default: {DEFAULT_TOKEN_FILE})",
    )
    serve.add_argument(
        "--llm-api-key-file",
        default=str(DEFAULT_LLM_API_KEY_FILE),
        metavar="FILE",
        help="LLM provider API key file, mounted from remediation.provider.apiKeySecret "
        "(missing: requests carry no key)",
    )
    serve.add_argument(
        "--gitops-token-file",
        default=str(DEFAULT_GITOPS_TOKEN_FILE),
        metavar="FILE",
        help="Git host token file for pull-request mode, mounted from remediation.gitops.tokenSecret "
        "(required when remediation.mode is pull-request)",
    )
    serve.add_argument(
        "--metrics-auth-dir",
        metavar="DIR",
        help="Directory with the files username and password for the metrics store "
        "(collection.prometheusUrl); core sends HTTP basic auth to it (unset: no credentials)",
    )
    serve.add_argument(
        "--ui-dir",
        default=str(DEFAULT_UI_DIR),
        metavar="DIR",
        help="Built dashboard bundle (ui/dist) served at / (missing: the API still runs)",
    )
    serve.add_argument("--host", help="Listen address (default: 0.0.0.0 in a pod, 127.0.0.1 outside)")
    serve.add_argument("--port", type=int, default=API_PORT, help="API port")
    serve.add_argument("--metrics-port", type=int, default=METRICS_PORT, help="Metrics port")
    serve.add_argument(
        "--no-leader-elect",
        dest="leader_elect",
        action="store_false",
        help="Run the controllers without a leader Lease (single replica, development)",
    )
    serve.add_argument("--log-level", default="info", choices=("debug", "info", "warning", "error"))
    serve.set_defaults(func=_cmd_serve)


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kubepulse", description="KubePulse: upgrade-risk analysis for Kubernetes"
    )
    parser.add_argument("--version", action="version", version=f"kubepulse {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    commands.required = True

    version = commands.add_parser("version", help="Print the version and supported formats")
    version.set_defaults(func=_cmd_version)

    snapshot = commands.add_parser("snapshot", help="Snapshot tools")
    snapshot_commands = snapshot.add_subparsers(dest="snapshot_command", metavar="SUBCOMMAND")
    snapshot_commands.required = True
    validate = snapshot_commands.add_parser(
        "validate", help="Load a snapshot or fixture directory, verify its id and format, print a summary"
    )
    validate.add_argument("dir", metavar="DIR")
    validate.add_argument("--output", choices=("text", "json"), default="text", help="Summary format")
    validate.set_defaults(func=_cmd_snapshot_validate)

    analyze_p = commands.add_parser(
        "analyze",
        help="Analyze a snapshot against a target Kubernetes version",
        description=(
            "Pre-change analysis. Exit 0: nothing high or above; 3: a high or critical finding; "
            "2: usage or input error."
        ),
    )
    source = analyze_p.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", metavar="DIR", help="Snapshot or KB fixture directory")
    source.add_argument("--from-manifests", metavar="DIR", help="Directory of YAML/JSON manifests")
    analyze_p.add_argument(
        "--nodes-from", metavar="DIR", help="Snapshot whose Nodes and version accompany --from-manifests"
    )
    analyze_p.add_argument("--target", required=True, metavar="1.NN", help="Target Kubernetes minor")
    analyze_p.add_argument("--current", metavar="1.NN", help="Current minor (default: from the snapshot)")
    _add_kb_arguments(analyze_p)
    analyze_p.add_argument(
        "--include-readiness",
        action="store_true",
        help=(
            "Also evaluate the readiness rules (applies.trigger: any_upgrade): pdb_blocks_drain and "
            "webhook_blocks_on_failure, which apply to every upgrade. Without this flag they are not "
            "applicable and are not counted as skipped. kb validate always evaluates them."
        ),
    )
    analyze_p.add_argument("--format", choices=("json", "md"), default="json")
    analyze_p.add_argument("--out", metavar="FILE", help="Write the report here instead of stdout")
    analyze_p.set_defaults(func=_cmd_analyze)

    _add_remediate_parser(commands)

    diff = commands.add_parser("diff", help="Diff two snapshots")
    diff.add_argument("a", metavar="A")
    diff.add_argument("b", metavar="B")
    diff.add_argument("--format", choices=("json", "md"), default="json")
    diff.add_argument("--include-status", action="store_true", help="Also compare .status")
    diff.set_defaults(func=_cmd_diff)

    kb = commands.add_parser("kb", help="Knowledge-base tools")
    kb_commands = kb.add_subparsers(dest="kb_command", metavar="SUBCOMMAND")
    kb_commands.required = True
    kb_validate = kb_commands.add_parser(
        "validate",
        help="Validate KB entries (schema, consistency) and run their fixtures through the analyzer",
    )
    kb_validate.add_argument("dir", metavar="DIR")
    kb_validate.add_argument(
        "--schema", metavar="FILE", help="Schema (default: DIR/schema/kb-entry.schema.json)"
    )
    kb_validate.add_argument("--output", choices=("text", "json"), default="text")
    kb_validate.set_defaults(func=_cmd_kb_validate)

    relnotes = commands.add_parser("relnotes", help="Release-note index tools (remediation R items)")
    relnotes_commands = relnotes.add_subparsers(dest="relnotes_command", metavar="SUBCOMMAND")
    relnotes_commands.required = True
    relnotes_build = relnotes_commands.add_parser(
        "build",
        help="Build the bundled CHANGELOG index (downloads from raw.githubusercontent.com unless --from-dir)",
    )
    relnotes_build.add_argument("--first", default="1.24", metavar="1.NN", help="First minor (default 1.24)")
    relnotes_build.add_argument("--last", default="1.37", metavar="1.NN", help="Last minor (default 1.37)")
    relnotes_build.add_argument("--ref", default="master", help="Git ref of kubernetes/kubernetes to read")
    relnotes_build.add_argument(
        "--commit",
        metavar="SHA",
        help="Source commit (40 hex digits); default: --ref via git ls-remote",
    )
    relnotes_build.add_argument("--retrieved", metavar="YYYY-MM-DD", help="Retrieval date (default today)")
    relnotes_build.add_argument("--from-dir", metavar="DIR", help="Read CHANGELOG-1.NN.md here; no network")
    relnotes_build.add_argument("--cache-dir", metavar="DIR", help="Reuse and save downloaded files here")
    relnotes_build.add_argument("--out", metavar="FILE", help="Default: the bundled index in the package")
    relnotes_build.set_defaults(func=_cmd_relnotes_build)

    openapi = commands.add_parser(
        "openapi", help="Write core's OpenAPI document (no cluster, config or store needed)"
    )
    openapi.add_argument("--out", metavar="FILE", help="Write here instead of stdout")
    openapi.set_defaults(func=_cmd_openapi)

    _add_serve_parser(commands)
    _add_fixer_parser(commands)

    replay_p = commands.add_parser(
        "replay",
        help="Score a stored FeatureFrame window by window, offline (E2; Toto and Chronos offline first)",
    )
    replay_p.add_argument(
        "--frame", required=True, metavar="FILE", help="FeatureFrame: .jsonl, .csv or .parquet"
    )
    replay_p.add_argument("--config", metavar="FILE", help="Core config; its intelligence.runtime is used")
    replay_p.add_argument(
        "--detector",
        action="append",
        metavar="NAME",
        help="Replay only these configured detectors (repeatable; enabled even if the config disables them)",
    )
    replay_p.add_argument("--model-path", metavar="DIR", help="modelPath for toto and chronos")
    replay_p.add_argument("--context", metavar="FILE", help="A RolloutContext (data-formats §5) as JSON")
    replay_p.add_argument("--start", metavar="TS", help="First window end (ISO 8601 or POSIX seconds)")
    replay_p.add_argument("--end", metavar="TS", help="Last window end (ISO 8601 or POSIX seconds)")
    replay_p.add_argument("--seed", type=int, default=0, help="Detector seed (default 0)")
    replay_p.add_argument(
        "--run-id", action="append", metavar="ID", help="Run ids of the frame (model metadata)"
    )
    replay_p.add_argument("--data-dir", metavar="DIR", help="Write model metadata under DIR/models/")
    replay_p.add_argument("--per-window", action="store_true", help="Also report every window's cost")
    replay_p.add_argument("--out", metavar="FILE", help="Write the report here instead of stdout")
    replay_p.set_defaults(func=_cmd_replay)

    models = commands.add_parser("models", help="Foundation-model weights for the toto and chronos detectors")
    models_commands = models.add_subparsers(dest="models_command", metavar="SUBCOMMAND")
    models_commands.required = True
    models_list = models_commands.add_parser("list", help="The pinned models (repo, revision, licence, size)")
    models_list.set_defaults(func=_cmd_models_list)
    models_fetch = models_commands.add_parser(
        "fetch", help="Download a pinned model revision from huggingface.co, checking sizes and sha256"
    )
    models_fetch.add_argument("name", metavar="NAME", help="A name from `models list`")
    models_fetch.add_argument(
        "--dest", required=True, metavar="DIR", help="Directory for the files (modelPath)"
    )
    models_fetch.set_defaults(func=_cmd_models_fetch)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
