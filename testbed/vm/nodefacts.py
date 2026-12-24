#!/usr/bin/env python3
"""Turn the output of testbed/vm/nodefacts-remote.sh into one NodeFacts record (data-formats §2).

Usage:
  python testbed/vm/nodefacts.py build --node NAME [--collected-at TS] < bundle

Reads the KPNF1 lines on stdin and prints one JSON line to stdout: the record, redacted with the
same rules as kind and the agent (kubepulse.snapshot.nodefacts), with source "vm-ssh". Notes about
unknown facts go to stderr; they name files, never file content. Exit codes: 0 written; 1 the
bundle holds no KPNF1 line (the collection failed); 2 usage error.

The parsing lives in testbed/snapshot.py (nodefacts_from_vm_bundle), loaded here by path; that file
puts core/ on sys.path. Standard library only (Python 3.9+; PyYAML optional, as in snapshot.py).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType

_SNAPSHOT = Path(__file__).resolve().parent.parent / "snapshot.py"
_NODE_NAME = re.compile(r"^kubepulse-t2-[a-z0-9-]+$")
_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def load_snapshot_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("kubepulse_testbed_snapshot", _SNAPSHOT)
    if spec is None or spec.loader is None:
        raise SystemExit(f"nodefacts.py: cannot load {_SNAPSHOT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nodefacts.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="KPNF1 lines on stdin -> one NodeFacts JSON line")
    build.add_argument("--node", required=True, help="the node name (kubepulse-t2-*)")
    build.add_argument("--collected-at", help="UTC timestamp, e.g. 2026-12-24T10:00:00Z (default: now)")
    args = parser.parse_args(argv)
    if not _NODE_NAME.match(args.node):
        parser.error(f"--node must be a Tier 2 node name (kubepulse-t2-*), got {args.node!r}")
    if args.collected_at is not None and not _TS.match(args.collected_at):
        parser.error("--collected-at must look like 2026-12-24T10:00:00Z")

    tool = load_snapshot_tool()
    text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    collected_at = args.collected_at or tool.formats.utc_now()
    try:
        facts, notes = tool.nodefacts_from_vm_bundle(text, args.node, collected_at)
    except tool.CollectionError as exc:
        sys.stderr.write(f"nodefacts.py: {args.node}: {exc}\n")
        return 1
    for note in sorted(set(notes)):
        sys.stderr.write(f"nodefacts.py: {args.node}: {note}\n")
    line = json.dumps(facts.to_dict(), separators=(",", ":"), ensure_ascii=False)
    sys.stdout.buffer.write((line + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
