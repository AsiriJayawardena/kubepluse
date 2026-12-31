"""A stand-in OpenAI-compatible provider for sandbox demos of "Suggest a fix". It is not a model.

Core speaks the OpenAI-compatible chat-completions API (docs/specs/config.md, remediation.provider).
This server answers that API with a fixed rule over the grounding pack core sends, so the whole
remediation flow (redaction, the HTTP call, validation, the audit log, SSE and the dashboard) can be
exercised on kind without a hosted API key or a local model:

- For the drain-blocking PDB demo finding (KB id `readiness-pdb-blocks-drain`), when the pack holds the
  protected Deployment or StatefulSet, it proposes scaling that workload up by one replica, citing F1,
  K1 and the pack items it used. Every token in the patch comes from the pack, so the evidence check can
  pass honestly.
- For every other finding it answers `insufficient_context` with no patch.
- For an incident analysis ("Explain with AI", the `incident.v1` prompt, recognised by its I1 item):
  when the pack is the S14 bad-image case (an `image_pull` incident with a linked change record of a
  container image whose rollback is possible), it names that change as the trigger and answers a
  `rollback` action that references the change by id only (KubePulse computes the patch from the
  change record), plus a `manual` check of the registry. It cites I1, the C item and the status or
  event items that show the pull failure. Every other incident gets `insufficient_context`.

- For the pick of a fix (`choose.v1`, recognised by the ids that the answer may name) it takes the first
  listed change whose text matches KP_STUB_PICK, a regular expression, and says "none of these" without
  one. So a test can plant a wrong pick and see whether KubePulse undoes it (experiments/e3/live.py).

Every answer says, in its summary or probable cause, that it comes from this stand-in, and the model
name it reports is `kubepulse-llm-stub-not-a-model`, so the audit log and the dashboard never present
it as an AI answer.

Standard library only (it runs on the kubepulse-core image, which has Python 3.12). Usage:

    python server.py [--port 8080]

Endpoints: POST /v1/chat/completions, GET /v1/models, GET /healthz.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODEL = "kubepulse-llm-stub-not-a-model"
LABEL = "[Stand-in provider, not an AI model]"
MAX_BODY = 4 * 1024 * 1024
ITEM_RE = re.compile(r'<item id="([FKGR]\d{1,3})" kind="([\w-]+)" source="([^"]*)">\n(.*?)\n</item>', re.S)
INCIDENT_ITEM_RE = re.compile(
    r'<item id="([IESCLDGK]\d{1,3})" kind="([\w-]+)" source="([^"]*)">\n(.*?)\n</item>', re.S
)
ACTION_RE = re.compile(r'<action id="([A-Z]\d{1,2})">\n(.*?)\n</action>', re.S)
SCALABLE = ("apps/Deployment/", "apps/StatefulSet/")
CHANGE_ID_RE = re.compile(r"^id: (c_[0-9a-f]{16})$", re.M)
PULL_FAILURE = ("ErrImagePull", "ImagePullBackOff", "not found", "manifest unknown")


def _text(messages: list[dict[str, Any]]) -> str:
    return "\n".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))


def _items(messages: list[dict[str, Any]]) -> list[tuple[str, str, str, str]]:
    return ITEM_RE.findall(_text(messages))


def _incident_items(messages: list[dict[str, Any]]) -> list[tuple[str, str, str, str]]:
    return INCIDENT_ITEM_RE.findall(_text(messages))


def _no_explanation(why: str) -> dict[str, Any]:
    return {
        "insufficient_context": True,
        "probable_cause": f"{LABEL} No canned explanation for this incident: {why}",
        "confidence": 0.0,
        "citations": ["I1"],
        "actions": [],
    }


def explain(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """The canned incident analysis (incident.v1 schema) for the S14 bad-image pack, else none."""
    items = _incident_items(messages)
    i1 = next((i for i in items if i[0] == "I1"), None)
    if i1 is None or not re.search(r"^type: image_pull$", i1[3], re.M):
        return _no_explanation("only the S14 bad-image (image_pull) demo is scripted.")
    change = None
    for item in items:
        if item[1] != "change":
            continue
        found = CHANGE_ID_RE.search(item[3])
        rollback_ok = re.search(r"^rollback:\n  possible: true$", item[3], re.M)
        image_change = re.search(r"image \S+: ", item[3])
        if found and rollback_ok and image_change:
            change = (item[0], found.group(1))
            break
    if change is None:
        return _no_explanation("the pack holds no image change record that can be rolled back.")
    evidence = [i[0] for i in items if i[1] in ("status", "event") and any(p in i[3] for p in PULL_FAILURE)]
    item_id, change_id = change
    cited = ["I1", item_id, *evidence[:3]]
    shown = f" ({', '.join(evidence[:3])})" if evidence else ""
    return {
        "insufficient_context": False,
        "probable_cause": (
            f"{LABEL} The pods cannot pull the container image{shown}. The incident started after change "
            f"{change_id} ({item_id}) set a new image, so that change is the likely trigger."
        ),
        "confidence": 0.5,
        "citations": cited,
        "actions": [
            {
                "kind": "rollback",
                "description": f"{LABEL} Roll back change {change_id} to the image used before it.",
                "change_id": change_id,
                "patch": None,
                "risk": "The workload runs the previous image again, without the new image's changes.",
                "undo": f"Re-apply change {change_id}.",
                "citations": ["I1", item_id],
            },
            {
                "kind": "manual",
                "description": f"{LABEL} Check that the new image tag exists in the registry, then push it.",
                "change_id": None,
                "patch": None,
                "risk": "None: this only checks the registry.",
                "undo": "Nothing to undo.",
                "citations": [item_id, *evidence[:1]],
            },
        ],
    }


def _replicas(yaml_text: str) -> int | None:
    # The pack's YAML is core's own rendering of the object; spec.replicas is a top-level spec key.
    in_spec = False
    for line in yaml_text.splitlines():
        if re.match(r"^spec:\s*$", line):
            in_spec = True
            continue
        if in_spec and re.match(r"^\S", line):
            in_spec = False
        m = re.match(r"^\s{2}replicas:\s*(\d+)\s*$", line) if in_spec else None
        if m:
            return int(m.group(1))
    return None


def _insufficient(cited: list[str], why: str) -> dict[str, Any]:
    return {
        "status": "insufficient_context",
        "summary": f"{LABEL} No canned answer for this finding: {why}",
        "probable_cause": "",
        "patch": None,
        "risk_of_applying": "",
        "rollback": "",
        "confidence": 0.0,
        "assumptions": ["This stand-in only answers the drain-blocking PDB demo finding."],
        "citations": cited,
    }


def suggest(messages: list[dict[str, Any]]) -> dict[str, Any]:
    items = _items(messages)
    ids = {i[0] for i in items}
    f1 = next((i for i in items if i[0] == "F1"), None)
    cited = [x for x in ("F1",) if x in ids]
    if f1 is None:
        return _insufficient(cited, "the request held no F1 finding item.")
    if "readiness-pdb-blocks-drain" not in f1[3]:
        return _insufficient(cited, "only the readiness-pdb-blocks-drain demo is scripted.")
    pdb = next((i for i in items if i[0].startswith("G") and "/PodDisruptionBudget/" in i[2]), None)
    work = next((i for i in items if i[0].startswith("G") and any(s in i[2] for s in SCALABLE)), None)
    if work is None:
        return _insufficient(cited, "the pack holds no Deployment or StatefulSet behind the PDB.")
    key = work[2].removeprefix("object ")
    parts = key.split("/")  # group/Kind/namespace/name
    if len(parts) != 4:
        return _insufficient(cited, "the workload item's source was not an object key.")
    group, kind, namespace, name = parts
    replicas = _replicas(work[3])
    if replicas is None:
        return _insufficient(cited, "the workload YAML has no spec.replicas to raise.")
    citations = [x for x in ("F1", "K1") if x in ids] + [work[0]] + ([pdb[0]] if pdb else [])
    return {
        "status": "ok",
        "summary": (
            f"{LABEL} Scale {kind} {namespace}/{name} from {replicas} to {replicas + 1} replicas so the "
            "PodDisruptionBudget can allow one eviction during a node drain."
        ),
        "probable_cause": (
            f"The PodDisruptionBudget keeps every replica of {kind} {namespace}/{name} available "
            f"({replicas} running), so it allows zero disruptions and a drain cannot evict the pod."
        ),
        "patch": {
            "format": "json-patch",
            "target": {"apiVersion": f"{group}/v1", "kind": kind, "namespace": namespace, "name": name},
            "body": [{"op": "replace", "path": "/spec/replicas", "value": replicas + 1}],
        },
        "risk_of_applying": "One more replica uses more CPU and memory; nothing else changes.",
        "rollback": f"Set spec.replicas of {kind} {namespace}/{name} back to {replicas}.",
        "confidence": 0.5,
        "assumptions": [
            "The workload can run more than one replica at a time.",
            "Answer produced by a fixed rule in testbed/llm-stub, not by a model.",
        ],
        "citations": citations,
    }


def allowed_picks(request: dict[str, Any]) -> list[str]:
    """The ids that the answer may name, when the request is about the pick of a fix; else an empty list."""
    schema = ((request.get("response_format") or {}).get("json_schema") or {}).get("schema") or {}
    return list(((schema.get("properties") or {}).get("choice") or {}).get("enum") or [])


def pick(messages: list[dict[str, Any]], allowed: list[str], wanted: str) -> dict[str, Any]:
    """The first listed change that `wanted` matches, else "none"."""
    text = _text(messages)
    listed = [(i, t) for i, t in ACTION_RE.findall(text) if i in allowed]
    chosen = next((i for i, t in listed if wanted and re.search(wanted, t)), "none" if "none" in allowed else "")
    items = re.findall(r'<item id="([A-Z]\d{1,3})"', text)
    return {
        "reason": f"{LABEL} Picked by the expression {wanted!r}, not by a model.",
        "choice": chosen or (allowed[-1] if allowed else ""),
        "citations": items[:1],
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "kubepulse-llm-stub/1"

    def _send(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._send(200, {"ok": True})
        elif self.path.rstrip("/") == "/v1/models":
            model = {"id": MODEL, "object": "model", "owned_by": "testbed"}
            self._send(200, {"object": "list", "data": [model]})
        else:
            self._send(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        if self.path.rstrip("/") != "/v1/chat/completions":
            self._send(404, {"error": {"message": "not found"}})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            self._send(413 if length > MAX_BODY else 400, {"error": {"message": "bad body size"}})
            return
        try:
            req = json.loads(self.rfile.read(length))
            messages = req["messages"]
        except (ValueError, KeyError, TypeError):
            self._send(400, {"error": {"message": "expected a JSON chat-completions request"}})
            return
        if allowed := allowed_picks(req):
            answer = pick(messages, allowed, os.environ.get("KP_STUB_PICK", ""))
        elif any(i[0] == "I1" for i in _incident_items(messages)):
            answer = explain(messages)
        else:
            answer = suggest(messages)
        content = json.dumps(answer)
        prompt_chars = sum(len(str(m.get("content") or "")) for m in messages if isinstance(m, dict))
        choice = {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
        self._send(
            200,
            {
                "id": f"chatcmpl-stub-{int(time.time() * 1000)}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": MODEL,
                "choices": [choice],
                "usage": {
                    "prompt_tokens": prompt_chars // 4,
                    "completion_tokens": len(content) // 4,
                    "total_tokens": prompt_chars // 4 + len(content) // 4,
                },
            },
        )

    def log_message(self, fmt: str, *args: Any) -> None:
        # One line per request without its body: the prompt is redacted by core, but there is no reason
        # for a stand-in to copy it into its log.
        status = args[1] if len(args) > 1 else ""
        sys.stderr.write(f"{self.address_string()} {self.command} {self.path} -> {status}\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    # All interfaces: it runs in a pod and is reached through its Service.
    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)  # noqa: S104
    sys.stderr.write(f"kubepulse-llm-stub listening on :{args.port} (model {MODEL})\n")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
