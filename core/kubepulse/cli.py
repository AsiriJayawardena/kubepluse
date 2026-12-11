"""The `kubepulse` command-line interface.

Phase 0 implements `version` and `snapshot validate`. The other commands are registered so that
`kubepulse --help` shows the full surface, and exit with code 2 until their phase lands.

Exit codes: 0 success; 2 usage or input error (including "not implemented yet").
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

from kubepulse import __version__
from kubepulse.snapshot.formats import FORMAT, NODEFACTS_FORMAT, SnapshotError
from kubepulse.snapshot.reader import load_snapshot

EXIT_OK = 0
EXIT_USAGE = 2

# Commands that exist in the CLI contract but land in a later phase (docs/roadmap.md).
_NOT_YET: dict[str, tuple[int, str]] = {
    "analyze": (1, "Analyze a snapshot against a target Kubernetes version"),
    "diff": (1, "Diff two snapshots"),
    "kb": (1, "Knowledge-base tools"),
    "serve": (2, "Run the kubepulse-core service"),
    "remediate": (3, "Suggest remediations for findings"),
}


def _cmd_version(_: argparse.Namespace) -> int:
    print(f"kubepulse {__version__}")
    print(f"formats: {FORMAT}, {NODEFACTS_FORMAT}")
    return EXIT_OK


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


def _not_yet(command: str) -> Any:
    phase = _NOT_YET[command][0]

    def run(_: argparse.Namespace) -> int:
        print(f"kubepulse {command}: not implemented until Phase {phase}", file=sys.stderr)
        return EXIT_USAGE

    return run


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

    for name, (phase, help_text) in _NOT_YET.items():
        # add_help=False and parse_known_args: any arguments reach the "not implemented" message.
        stub = commands.add_parser(name, help=f"{help_text} (Phase {phase})", add_help=False)
        stub.set_defaults(func=_not_yet(name))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    if extra and args.command not in _NOT_YET:
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
