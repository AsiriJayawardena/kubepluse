"""Markdown rendering of analysis results and snapshot diffs (`--format md`)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any


def _cell(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return text.replace("|", "\\|").replace("\n", " ")


def _object(obj: Mapping[str, Any]) -> str:
    ns = obj.get("namespace")
    return f"{obj.get('kind')}/{ns + '/' if ns else ''}{obj.get('name')}"


def findings_markdown(doc: Mapping[str, Any]) -> str:
    lines = [
        f"# KubePulse pre-change analysis: {doc['current_version']} -> {doc['target_version']}",
        "",
        f"- Snapshot: `{doc['snapshot']['id']}` ({doc['snapshot']['source']})",
        f"- KB: `{doc['kb_version']}`",
        f"- Generated: {doc['generated_at']}",
    ]
    coverage = doc["coverage"]
    lines.append(
        f"- Coverage: {coverage['applicable_entries']} applicable entries, "
        f"{coverage['evaluated_entries']} evaluated, {coverage['fired_entries']} fired, "
        f"{coverage['manual_entries']} manual, {coverage['skipped_entries']} skipped, "
        f"{len(coverage.get('not_applicable') or [])} not applicable"
    )
    findings = doc["findings"]
    lines += ["", f"## Findings ({len(findings)})", ""]
    if findings:
        lines += ["| Severity | KB entry | Object | Field | Detail |", "|---|---|---|---|---|"]
        for f in findings:
            obj, field = _cell(_object(f["object"])), _cell(f["field"] or "")
            detail = _cell(f["evidence"].get("detail", ""))
            lines.append(f"| {f['severity']} | `{f['kb_id']}` | {obj} | {field} | {detail} |")
        for f in findings:
            lines += [
                "",
                f"### {f['severity'].upper()}: {_object(f['object'])} (`{f['id']}`)",
                "",
                f["message"],
                "",
            ]
            for key, value in f["evidence"].items():
                lines.append(f"- {key}: `{_cell(value)}`")
            if f.get("remediation_hint"):
                lines += ["", f"Fix: {f['remediation_hint']}"]
            if f["sources"]:
                lines += ["", "Sources: " + ", ".join(f["sources"])]
    else:
        lines.append("No findings.")
    if doc["errors"]:
        lines += ["", f"## Errors ({len(doc['errors'])})", ""]
        for e in doc["errors"]:
            where = _object(e["object"]) if e["object"] else "-"
            lines.append(f"- `{e['error']}` {where} {e.get('field') or ''}: {e['detail']}")
    not_evaluated = coverage.get("not_evaluated") or []
    if not_evaluated:
        lines += ["", f"## Not evaluated ({len(not_evaluated)})", ""]
        for item in not_evaluated:
            lines.append(
                f"- `{item['kb_id']}` {_object(item['object'])} {item.get('field') or ''}: {item['reason']}"
            )
    not_applicable = coverage.get("not_applicable") or []
    if not_applicable:
        lines += ["", f"## Not applicable ({len(not_applicable)})", ""]
        for item in not_applicable:
            lines.append(f"- `{item['kb_id']}`: {item['reason']}")
    if doc["skipped_kinds"]:
        lines += ["", "## Skipped check kinds (no evaluator)", ""]
        for kind, ids in doc["skipped_kinds"].items():
            lines.append(f"- `{kind}`: {', '.join(ids)}")
    return "\n".join(lines) + "\n"


def diff_markdown(doc: Mapping[str, Any]) -> str:
    lines = [f"# Snapshot diff `{doc['from']}` -> `{doc['to']}`", ""]
    for title, keys in (("Added", doc["added"]), ("Removed", doc["removed"])):
        lines += [f"## {title} ({len(keys)})", ""]
        lines += [f"- `{k}`" for k in keys] or ["None."]
        lines.append("")
    lines += [f"## Changed ({len(doc['changed'])})", ""]
    if not doc["changed"]:
        lines.append("None.")
    for change in doc["changed"]:
        lines += [f"### `{change['key']}`", ""]
        for op in change["patch"]:
            value = f" `{_cell(op['value'])}`" if "value" in op else ""
            lines.append(f"- {op['op']} `{op['path']}`{value}")
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"
