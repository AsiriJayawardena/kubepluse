#!/usr/bin/env python3
"""JSON helpers for testbed/lib.sh and the scenario scripts (stdlib only, Python 3.8+).

Every command writes UTF-8 with LF line endings to stdout, so shell callers on
Windows get no stray carriage returns. Paths are passed as arguments, never
embedded in code, because Git Bash only converts paths in arguments.

Commands:
  now                                   UTC timestamp with milliseconds, e.g. 2026-12-12T10:00:00.123Z
  event EVENT [PAIR ...]                one events.jsonl line: {"ts", "event", ...}
  object [--pretty] [--ts] [PAIR ...]   a JSON object (one line unless --pretty; --ts adds "ts" first)
  manifest [PAIR ...]                   a run manifest (docs/specs/data-formats.md section 7), pretty
  get FILE|- KEY [DEFAULT]              print a dotted key from a JSON document (strings raw)
  fields FILE|- KEY [KEY ...]           tab-separated values of several keys (null when missing)
  check-jsonl FILE|- [--require K1,K2]  exit 1 unless every non-empty line is a JSON object with those keys
  check-json FILE [--require K1,K2]     exit 1 unless FILE is a JSON object with those keys
  host-memory                           {"total_bytes", "available_bytes", "source"} of this host (doctor.sh)

PAIR is KEY=VALUE (string) or KEY:=JSON (typed: numbers, true/false, null, lists, objects).
Dotted keys nest: tool_versions.kind=v0.20.0 -> {"tool_versions": {"kind": "v0.20.0"}}.
Later pairs override earlier ones.
"""

from __future__ import annotations

import datetime
import json
import re
import sys
from typing import Any, Dict, List, Optional

# docs/specs/data-formats.md section 7: the only events a run may record.
EVENTS = (
    "setup_start",
    "warmup_start",
    "warmup_done",
    "setup_done",
    "snapshot_pre",
    "analyze_start",
    "analyze_done",
    "analyze_failed",
    "step_start",
    "step_end",
    "cp_upgraded",
    "inject",
    "detect",
    "impact",
    "no_impact",
    "recover",
    "remediation_applied",
)

# docs/specs/data-formats.md section 7: manifest.json keys (null when unknown).
MANIFEST_KEYS = (
    "git_sha",
    "git_dirty",
    "kb_tag",
    "scenario",
    "mode",
    "profile",
    "kind_version",
    "node_image",
    "cni",
    "cni_version",
    "tool_versions",
    "models",
    "seed",
    "written_at",
)

KEY_RE = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$")


class UsageError(Exception):
    pass


def now() -> str:
    n = datetime.datetime.now(datetime.timezone.utc)
    return n.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (n.microsecond // 1000)


def emit(text: str) -> None:
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def set_dotted(obj: Dict[str, Any], key: str, value: Any) -> None:
    parts = key.split(".")
    cur = obj
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    cur[parts[-1]] = value


def parse_pairs(args: List[str], into: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    obj: Dict[str, Any] = into if into is not None else {}
    for arg in args:
        if "=" not in arg:
            raise UsageError("expected KEY=VALUE or KEY:=JSON, got %r" % arg)
        key, value = arg.split("=", 1)
        typed = key.endswith(":")
        if typed:
            key = key[:-1]
        if not KEY_RE.match(key):
            raise UsageError("invalid key %r" % key)
        if typed:
            try:
                parsed: Any = json.loads(value)
            except ValueError as exc:
                raise UsageError("invalid JSON for %s: %s" % (key, exc)) from None
            set_dotted(obj, key, parsed)
        else:
            set_dotted(obj, key, value)
    return obj


def dumps(obj: Any, pretty: bool) -> str:
    if pretty:
        return json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n"


def load_json(path: str) -> Any:
    if path == "-":
        return json.loads(sys.stdin.buffer.read().decode("utf-8"))
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def lookup(doc: Any, key: str) -> Any:
    cur = doc
    for part in key.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise KeyError(key)
    return cur


def parse_require(args: List[str]) -> List[str]:
    if not args:
        return []
    if len(args) != 2 or args[0] != "--require":
        raise UsageError("expected --require K1,K2")
    return [k for k in args[1].split(",") if k]


def cmd_event(args: List[str]) -> int:
    if not args:
        raise UsageError("event EVENT [PAIR ...]")
    name = args[0]
    if name not in EVENTS:
        sys.stderr.write("kpjson: unknown event %r (allowed: %s)\n" % (name, ", ".join(EVENTS)))
        return 2
    obj: Dict[str, Any] = {"ts": now(), "event": name}
    parse_pairs(args[1:], obj)
    obj["event"] = name  # a pair cannot rename the event
    emit(dumps(obj, pretty=False))
    return 0


def cmd_object(args: List[str]) -> int:
    pretty = False
    obj: Dict[str, Any] = {}
    while args and args[0] in ("--pretty", "--ts"):
        if args[0] == "--pretty":
            pretty = True
        else:
            obj["ts"] = now()
        args = args[1:]
    emit(dumps(parse_pairs(args, obj), pretty))
    return 0


def cmd_manifest(args: List[str]) -> int:
    obj: Dict[str, Any] = {k: None for k in MANIFEST_KEYS}
    obj["tool_versions"] = {}
    obj["models"] = {}
    obj["format"] = "kubepulse-run-manifest/v1"
    parse_pairs(args, obj)
    obj["written_at"] = now()
    emit(dumps(obj, pretty=True))
    return 0


def cmd_get(args: List[str]) -> int:
    if len(args) not in (2, 3):
        raise UsageError("get FILE|- KEY [DEFAULT]")
    try:
        value = lookup(load_json(args[0]), args[1])
    except (KeyError, OSError, ValueError):
        if len(args) == 3:
            emit(args[2] + "\n")
            return 0
        return 3
    if isinstance(value, str):
        emit(value + "\n")
    else:
        emit(json.dumps(value, separators=(",", ":"), ensure_ascii=False) + "\n")
    return 0


def cmd_fields(args: List[str]) -> int:
    """fields FILE|- K1 [K2 ...]: tab-separated values of dotted keys.

    Missing keys and empty strings print as null, so no field is empty (shell `read` with a
    tab IFS collapses empty fields).
    """
    if len(args) < 2:
        raise UsageError("fields FILE|- KEY [KEY ...]")
    try:
        doc = load_json(args[0])
    except (OSError, ValueError):
        doc = {}
    values = []
    for key in args[1:]:
        try:
            value = lookup(doc, key)
        except KeyError:
            value = None
        if not isinstance(value, str):
            value = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
        values.append(value.replace("\t", " ").replace("\n", " ") or "null")
    emit("\t".join(values) + "\n")
    return 0


def check_object(obj: Any, required: List[str], where: str) -> Optional[str]:
    if not isinstance(obj, dict):
        return "%s: not a JSON object" % where
    missing = [k for k in required if k not in obj]
    if missing:
        return "%s: missing keys %s" % (where, ",".join(missing))
    return None


def cmd_check_jsonl(args: List[str]) -> int:
    if not args:
        raise UsageError("check-jsonl FILE|- [--require K1,K2]")
    required = parse_require(args[1:])
    errors = []
    count = 0
    if args[0] == "-":
        raw_lines = sys.stdin.buffer.read().splitlines(keepends=True)
    else:
        with open(args[0], "rb") as fh:
            raw_lines = fh.readlines()
    for n, raw in enumerate(raw_lines, 1):
        if b"\r" in raw:
            errors.append("line %d: carriage return" % n)
        line = raw.decode("utf-8").strip()
        if not line:
            continue
        count += 1
        try:
            err = check_object(json.loads(line), required, "line %d" % n)
        except ValueError as exc:
            err = "line %d: invalid JSON: %s" % (n, exc)
        if err:
            errors.append(err)
    for e in errors:
        sys.stderr.write("kpjson: %s: %s\n" % (args[0], e))
    if not errors and count == 0:
        sys.stderr.write("kpjson: %s: no records\n" % args[0])
        return 1
    return 1 if errors else 0


def cmd_check_json(args: List[str]) -> int:
    if not args:
        raise UsageError("check-json FILE [--require K1,K2]")
    required = parse_require(args[1:])
    try:
        err = check_object(load_json(args[0]), required, args[0])
    except (OSError, ValueError) as exc:
        err = "%s: %s" % (args[0], exc)
    if err:
        sys.stderr.write("kpjson: %s\n" % err)
        return 1
    return 0


def host_memory() -> Dict[str, Any]:
    """Total and available physical memory of this host, or nulls when unknown."""
    result: Dict[str, Any] = {"total_bytes": None, "available_bytes": None, "source": None}
    if sys.platform.startswith("win"):
        import ctypes

        class MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatusEx()
        status.dwLength = ctypes.sizeof(MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
            result.update(
                total_bytes=int(status.ullTotalPhys),
                available_bytes=int(status.ullAvailPhys),
                source="GlobalMemoryStatusEx",
            )
    elif sys.platform == "darwin":
        import subprocess

        try:
            total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout)
            vm = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
            page = int(re.search(r"page size of (\d+) bytes", vm).group(1))  # type: ignore[union-attr]
            pages = 0
            for key in ("Pages free", "Pages inactive", "Pages speculative"):
                m = re.search(key + r":\s+(\d+)", vm)
                if m:
                    pages += int(m.group(1))
            result.update(total_bytes=total, available_bytes=pages * page, source="vm_stat")
        except (OSError, ValueError, AttributeError):
            pass
    else:
        try:
            with open("/proc/meminfo", "r", encoding="ascii") as fh:
                info = dict(line.split(":", 1) for line in fh if ":" in line)
            result.update(
                total_bytes=int(info["MemTotal"].split()[0]) * 1024,
                available_bytes=int(info["MemAvailable"].split()[0]) * 1024,
                source="/proc/meminfo",
            )
        except (OSError, KeyError, ValueError):
            pass
    return result


def cmd_host_memory(args: List[str]) -> int:
    emit(dumps(host_memory(), pretty=False))
    return 0


COMMANDS = {
    "host-memory": cmd_host_memory,
    "event": cmd_event,
    "object": cmd_object,
    "manifest": cmd_manifest,
    "get": cmd_get,
    "fields": cmd_fields,
    "check-jsonl": cmd_check_jsonl,
    "check-json": cmd_check_json,
}


def main(argv: List[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        emit(__doc__ or "")
        return 0 if argv else 2
    cmd, args = argv[0], argv[1:]
    if cmd == "now":
        emit(now() + "\n")
        return 0
    fn = COMMANDS.get(cmd)
    if fn is None:
        sys.stderr.write("kpjson: unknown command %r\n" % cmd)
        return 2
    try:
        return fn(args)
    except UsageError as exc:
        sys.stderr.write("kpjson: %s\n" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
