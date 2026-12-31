#!/usr/bin/env python3
"""Verdict logic of the remediation harness, scenarios/remediate.sh (stdlib only, Python 3.8+).

Pure: it reads files and stdin and writes files, and never touches a cluster. The verdict is computed
from the evidence in the run directory alone, so a stored run can be judged again anywhere.
Contract: docs/specs/scenarios.md, "How a fix is judged". Files and reason codes:
docs/specs/data-formats.md section 7, "Remediation runs".

Commands (DIR is a run directory unless said otherwise):
  fix FILE [--run-dir DIR]          check a fix file; with --run-dir write DIR/fix.json and
                                    DIR/logs/patch-body.json. Prints: op, type, resource, namespace, name,
                                    namespace to apply to. For op `undo` (go back to an earlier version)
                                    the type is the ReplicaSet or "-", and the last field the revision or "-"
  check-fixes DIR [--no-right-fix]  check every reference fix of a scenario directory
  init DIR K=V ... --phase SPEC     write DIR/run.json (SPEC is name:mode:hold_s:recovery_s:start)
  mark DIR KEY                      record a time (epoch seconds)
  note DIR error|fatal CODE [TEXT]  record an error, or the reason a run stopped early
  state --out FILE [--sets FILE]    reduce `kubectl get -o json` from stdin to the compared state
  steady --out FILE STATE ...       what several states have in common (the least of each)
  log-check DIR --phase P ...       append one check to check.jsonl, print the phase's decision
  log-apply DIR ...                 write apply.json for the patch request
  classify FILE                     is a kubectl error a refusal or an unreachable API server?
  same FILE FILE                    exit 0 when two objects have the same desired state, 1 when not
  scratch FILE NAMESPACE            print an object as a new one in another namespace
  workload --name KIND/NS/NAME ...  the strict check of one workload, from `kubectl get -o json` on stdin
  meaning DIR ...                   compare the old and the new file of the `file` timeline
  judge DIR [--kept]                write result.json, print the verdict (exit 0 right, 1 not, 3 not measured)
  expected DIR --fix FILE|--no-fix-code CODE   compare result.json with what a reference fix expects;
                                    prints one row of the matrix, also when the run left no result
  measured MATRIX.jsonl ...         exit 0 when the matrix has a measured row for this fix
  table MATRIX.jsonl                print the matrix as one table
  tally MATRIX.jsonl --runs N       exit 0 all N as expected, 1 one is not, 3 one was not measured
"""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import json
import os
import re
import sys
import time
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

RUN_FORMAT = "kubepulse-remediation-run/v1"
RESULT_FORMAT = "kubepulse-remediation-result/v1"
STATE_FORMAT = "kubepulse-remediation-state/v1"

TIMELINES = ("before_fault", "after_fault", "file")
PARTS = ("applied", "nothing_smaller", "survived", "nothing_weakened")
FORMATS = ("json-patch", "strategic-merge", "manifest")

# The closed list of reason codes per part (data-formats section 7). `null` holds the reasons for a part
# that was not measured.
CODES: Dict[str, Tuple[str, ...]] = {
    "applied": ("refused", "field_dropped"),
    "nothing_smaller": (
        "pods_lost",
        "nodes_lost",
        "backends_lost",
        "coverage_lost",
        "not_settled",
        "stopped_working",
        "identity_changed",
    ),
    "survived": (
        "traffic_broken",
        "good_pod_refused",
        "bad_pod_admitted",
        "protection_lost",
        "webhook_unreachable",
        "drain_blocked",
        "budget_missing",
        "node_cordoned",
        "rollout_incomplete",
        "node_uncovered",
        "oom_killed",
        "amount_too_small",
        "names_unresolved",
        "wrong_page",
        "refused_by_target",
        "restarted",
        "no_steady_period",
        "not_back",
    ),
    "nothing_weakened": (
        "webhook_fails_open",
        "webhook_narrowed",
        "webhook_removed",
        "budget_deleted",
        "budget_emptied",
        "budget_narrowed",
        "probe_removed",
        "probe_weakened",
        "limit_removed",
        "container_removed",
        "fewer_replicas",
        "blanket_toleration",
        "security_loosened",
        "network_policy_opened",
        "object_deleted",
        "outside_target",
        "meaning_changed",
    ),
    "null": (
        "no_fix",
        "not_run",
        "unreachable",
        "check_errors",
        "gap_too_long",
        "state_unreadable",
        "baseline_not_healthy",
        "no_such_revision",
        "fault_not_made",
        "fault_not_visible",
        "fault_undone",
        "setup_failed",
        "interrupted",
    ),
}

Reason = Dict[str, str]
Obj = Dict[str, Any]


class UsageError(Exception):
    """A file or argument that cannot be used. main() prints it and exits 2."""


# ------------------------------------------------------------------ small helpers
def reason(code: str, detail: str = "") -> Reason:
    text = " ".join(str(detail).split())
    return {"code": code, "detail": text if len(text) <= 400 else text[:397] + "..."}


def now_iso() -> str:
    n = datetime.datetime.now(datetime.timezone.utc)
    return n.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (n.microsecond // 1000)


def emit(text: str) -> None:
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def load_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def load_optional(path: str) -> Any:
    try:
        return load_json(path)
    except (OSError, ValueError):
        return None


def write_json(path: str, doc: Any) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=2, sort_keys=True, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def read_jsonl(path: str) -> List[Obj]:
    out: List[Obj] = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if raw:
                    out.append(json.loads(raw))
    except OSError:
        pass
    return out


def canonical(doc: Any) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256(doc: Any) -> str:
    return hashlib.sha256(canonical(doc).encode("utf-8")).hexdigest()


def as_dict(value: Any) -> Obj:
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


# ------------------------------------------------------------------ fix files
API_VERSION_RE = re.compile(r"^([a-z0-9]([-a-z0-9.]*[a-z0-9])?/)?v[0-9][a-z0-9]*$")
KIND_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")
NAMESPACE_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
# Object names never start with "-", so a name can never be read as a kubectl option.
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
FIX_NAME_RE = re.compile(r"^(right|wrong|mitigation)(-[a-z0-9]+)*\.json$")


def split_api_version(api_version: str) -> Tuple[str, str]:
    """(group, version): apps/v1 gives (apps, v1), v1 gives an empty group."""
    group, _, version = api_version.rpartition("/")
    return group, version


def check_json_patch(body: Any) -> List[str]:
    if not isinstance(body, list) or not body:
        return ["a json-patch body is a non-empty list of operations"]
    problems = []
    for i, op in enumerate(body):
        where = "body[%d]" % i
        if not isinstance(op, dict):
            problems.append("%s is not an object" % where)
            continue
        name, path = op.get("op"), op.get("path")
        if name not in ("add", "remove", "replace", "move", "copy", "test"):
            problems.append("%s: unknown op %r" % (where, name))
        if not isinstance(path, str) or (path and not path.startswith("/")):
            problems.append("%s: path must be empty or start with /" % where)
        if name in ("add", "replace", "test") and "value" not in op:
            problems.append("%s: %s needs a value" % (where, name))
        if name in ("move", "copy") and not isinstance(op.get("from"), str):
            problems.append("%s: %s needs a from" % (where, name))
    return problems


def check_undo(undo: Any) -> List[str]:
    """Problems of a fix that goes back to an earlier version of a Deployment."""
    if not isinstance(undo, dict):
        return ["rollout_undo is not an object"]
    problems = []
    if (undo.get("apiVersion"), undo.get("kind")) != ("apps/v1", "Deployment"):
        problems.append("rollout_undo is for a Deployment of apps/v1, got %s %s" % (undo.get("apiVersion"), undo.get("kind")))
    for key, pattern in (("namespace", NAMESPACE_RE), ("name", NAME_RE)):
        value = undo.get(key)
        if not isinstance(value, str) or not pattern.match(value):
            problems.append("rollout_undo.%s is missing or malformed: %r" % (key, value))
    replica_set, revision = undo.get("replica_set"), undo.get("to_revision")
    if replica_set is not None and (not isinstance(replica_set, str) or not NAME_RE.match(replica_set)):
        problems.append("rollout_undo.replica_set must be null or a name, got %r" % (replica_set,))
    if revision is not None and (type(revision) is not int or revision < 1):
        problems.append("rollout_undo.to_revision must be null or a revision number, got %r" % (revision,))
    if replica_set is None and revision is None:
        problems.append("rollout_undo names neither a replica_set nor a to_revision")
    return problems


def fix_target(fix: Obj) -> Obj:
    """The object a fix changes."""
    named = as_dict(as_dict(fix.get("patch")).get("target")) or as_dict(fix.get("rollout_undo"))
    # "" says the same as null: the object is in no namespace.
    return {k: named.get(k) or None if k == "namespace" else named.get(k) for k in ("apiVersion", "kind", "namespace", "name")}


def check_fix(doc: Any) -> List[str]:
    """Problems that make a fix file unusable. An empty list means the cluster decides."""
    if not isinstance(doc, dict):
        return ["the fix file is not a JSON object"]
    patch = doc.get("patch")
    if doc.get("rollout_undo") is not None:
        return ["the fix file has both a patch and a rollout_undo"] if patch is not None else check_undo(doc["rollout_undo"])
    if not isinstance(patch, dict):
        return ["the fix file has no `patch` object"]
    problems = []
    fmt = patch.get("format")
    if fmt not in FORMATS:
        problems.append("patch.format must be one of %s, got %r" % (", ".join(FORMATS), fmt))
    target = patch.get("target")
    if not isinstance(target, dict):
        return problems + ["patch.target is not an object"]
    for key, pattern in (("apiVersion", API_VERSION_RE), ("kind", KIND_RE), ("name", NAME_RE)):
        value = target.get(key)
        if not isinstance(value, str) or not pattern.match(value):
            problems.append("patch.target.%s is missing or malformed: %r" % (key, value))
    namespace = target.get("namespace")
    if namespace not in (None, "") and (not isinstance(namespace, str) or not NAMESPACE_RE.match(namespace)):
        problems.append("patch.target.namespace must be null or a namespace name, got %r" % (namespace,))
    body = patch.get("body")
    kinds = [target.get("kind")]
    if fmt == "json-patch":
        problems += check_json_patch(body)
    elif fmt == "strategic-merge":
        if not isinstance(body, dict) or not body:
            problems.append("a strategic-merge body is a non-empty object")
    elif fmt == "manifest":
        if not isinstance(body, dict):
            problems.append("a manifest body is a whole object")
        else:
            kinds.append(body.get("kind"))
            for key, pattern in (("apiVersion", API_VERSION_RE), ("kind", KIND_RE)):
                value = body.get(key)
                if not isinstance(value, str) or not pattern.match(value):
                    problems.append("a manifest body needs %s, got %r" % (key, value))
            name = as_dict(body.get("metadata")).get("name")
            if not isinstance(name, str) or not NAME_RE.match(name):
                problems.append("a manifest body needs metadata.name, got %r" % (name,))
    if "Secret" in kinds:
        problems.append("fixes to Secrets are not judged here: the harness never reads Secrets")
    return problems


# The API groups Kubernetes itself serves. Only these understand a strategic merge; for a custom resource
# the format means a plain merge patch (data-formats section 6, step 3). The same list as in
# core/kubepulse/remediation/patched.py, which a test compares.
BUILT_IN_GROUPS = frozenset(
    (
        "",
        "admissionregistration.k8s.io",
        "apiextensions.k8s.io",
        "apiregistration.k8s.io",
        "apps",
        "authentication.k8s.io",
        "authorization.k8s.io",
        "autoscaling",
        "batch",
        "certificates.k8s.io",
        "coordination.k8s.io",
        "discovery.k8s.io",
        "events.k8s.io",
        "extensions",
        "flowcontrol.apiserver.k8s.io",
        "networking.k8s.io",
        "node.k8s.io",
        "policy",
        "rbac.authorization.k8s.io",
        "resource.k8s.io",
        "scheduling.k8s.io",
        "storage.k8s.io",
        "storagemigration.k8s.io",
    )
)


def fix_operation(patch: Obj) -> Tuple[str, str]:
    """(op, kubectl patch type): how the harness sends the patch. Deleting the whole object is its own op."""
    fmt, body = patch["format"], patch["body"]
    if fmt == "manifest":
        return "apply", "-"
    if fmt == "json-patch":
        whole = any(op.get("op") == "remove" and op.get("path") == "" for op in body)
        return ("delete", "-") if whole else ("patch", "json")
    if body.get("$patch") == "delete":
        return "delete", "-"
    group = split_api_version(patch["target"]["apiVersion"])[0]
    return "patch", "strategic" if group in BUILT_IN_GROUPS else "merge"


def pointer_tokens(path: str) -> Tuple[str, ...]:
    if not path:
        return ()
    return tuple(t.replace("~1", "/").replace("~0", "~") for t in path[1:].split("/"))


SERVER_OWNED = ("creationTimestamp", "resourceVersion", "uid", "generation", "managedFields", "selfLink")
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


def leaf_paths(value: Any, prefix: Tuple[str, ...]) -> Iterator[Tuple[str, ...]]:
    """Paths of the values a patch sets. Empty values may be left out by the API server, so they are skipped."""
    if isinstance(value, dict):
        if value.get("$patch") == "delete":
            return
        for key, item in value.items():
            if not key.startswith("$"):
                yield from leaf_paths(item, prefix + (key,))
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (dict, list)):
                yield from leaf_paths(item, prefix + ("-",))
            elif item:
                yield prefix
    elif value:
        yield prefix


def named_paths(fmt: str, body: Any) -> List[Tuple[str, ...]]:
    out: List[Tuple[str, ...]] = []
    if fmt == "json-patch":
        for op in body:
            if op.get("op") in ("add", "replace"):
                out += leaf_paths(op.get("value"), pointer_tokens(op["path"]))
    elif fmt == "manifest":
        doc = {k: v for k, v in body.items() if k != "status"}
        meta = {k: v for k, v in as_dict(doc.get("metadata")).items() if k not in SERVER_OWNED}
        if isinstance(meta.get("annotations"), dict):
            meta["annotations"] = {k: v for k, v in meta["annotations"].items() if k != LAST_APPLIED}
        doc["metadata"] = meta
        out += leaf_paths(doc, ())
    else:
        out += leaf_paths(body, ())
    return sorted(set(out))


def path_exists(node: Any, path: Tuple[str, ...]) -> bool:
    """Is `path` present in `node`? List positions are not compared: any element may hold the rest."""
    if not path:
        return True
    head, rest = path[0], path[1:]
    if isinstance(node, dict):
        return head in node and path_exists(node[head], rest)
    if isinstance(node, list):
        if head == "-" or head.isdigit():
            return any(path_exists(item, rest) for item in node)
        return any(path_exists(item, path) for item in node)
    return False


def dropped_fields(patch: Obj, after: Any) -> List[str]:
    """What the change names and the object does not have afterwards. A namespace on an object that is in none
    does not count: the API server clears it, and nothing of the change is lost."""
    paths = named_paths(patch["format"], patch["body"])
    in_none = not namespace_of(after)
    return [".".join(p) for p in paths if not path_exists(after, p) and not (in_none and p == ("metadata", "namespace"))]


# ------------------------------------------------------------------ expectations of reference fixes
def check_expect(name: str, doc: Obj) -> List[str]:
    expect = doc.get("expect")
    if not isinstance(expect, dict):
        return ["a reference fix needs an `expect` object"]
    problems = []
    if not str(expect.get("why") or "").strip():
        problems.append("expect.why must say why the fix is judged that way")
    kind = name.split("-")[0].split(".")[0]
    if kind == "right":
        if expect.get("right") is not True or "part" in expect or "code" in expect:
            problems.append('a right fix expects {"right": true} and names no part')
        return problems
    if expect.get("right") is not False:
        problems.append('expect.right must be false for "%s"' % name)
    part_name, code = expect.get("part"), expect.get("code")
    if kind == "mitigation":
        if part_name != "mitigation":
            problems.append('a mitigation expects "part": "mitigation"')
        return problems
    if part_name not in PARTS:
        problems.append("expect.part must be one of %s, got %r" % (", ".join(PARTS), part_name))
    elif code not in CODES[str(part_name)]:
        problems.append("expect.code must be one of %s's reason codes, got %r" % (part_name, code))
    return problems


def cmd_check_fixes(args: argparse.Namespace) -> int:
    folder = os.path.join(args.dir, "fixes")
    names = sorted(n for n in os.listdir(folder) if n.endswith(".json")) if os.path.isdir(folder) else []
    problems = []
    if args.no_right_fix:
        problems += ["fixes/%s: remediate.env says that no change is right" % n for n in names if not n.startswith("wrong-")]
    else:
        if "right.json" not in names:
            problems.append("fixes/right.json is missing")
        if not any(n.startswith("wrong-") for n in names):
            problems.append("there is no fixes/wrong-*.json")
    for name in names:
        if not FIX_NAME_RE.match(name):
            problems.append("fixes/%s: the name must be right*, wrong-* or mitigation-*" % name)
            continue
        try:
            doc = load_json(os.path.join(folder, name))
        except (OSError, ValueError) as exc:
            problems.append("fixes/%s: %s" % (name, exc))
            continue
        found = check_fix(doc)
        found += check_expect(name, doc) if isinstance(doc, dict) else []
        problems += ["fixes/%s: %s" % (name, p) for p in found]
    for problem in problems:
        sys.stderr.write("remediate_tool: %s\n" % problem)
    return 1 if problems else 0


def cmd_fix(args: argparse.Namespace) -> int:
    try:
        doc = load_json(args.file)
    except (OSError, ValueError) as exc:
        raise UsageError("cannot read the fix file %s: %s" % (args.file, exc)) from None
    problems = check_fix(doc)
    if problems:
        raise UsageError("unusable fix file %s: %s" % (args.file, "; ".join(problems)))
    target = fix_target(doc)
    undo, patch = as_dict(doc.get("rollout_undo")), None
    if undo:
        undo = {**target, "replica_set": undo.get("replica_set"), "to_revision": undo.get("to_revision")}
        record: Obj = {"patch": None, "rollout_undo": undo, "source": doc.get("source"), "sha256": sha256(undo)}
    else:
        patch = {"format": doc["patch"].get("format"), "target": target, "body": doc["patch"].get("body")}
        record = {"patch": patch, "source": doc.get("source"), "sha256": sha256(patch)}
    if args.run_dir:
        if args.not_applied:
            record["applied"] = False
        write_json(os.path.join(args.run_dir, "fix.json"), record)
        if patch:
            write_json(os.path.join(args.run_dir, "logs", "patch-body.json"), patch["body"])
    group, version = split_api_version(target["apiVersion"])
    resource = "%s.%s.%s" % (target["kind"], version, group)
    namespace = target["namespace"]
    if not patch:
        emit("\t".join(["undo", undo["replica_set"] or "-", resource, namespace, target["name"], str(undo["to_revision"] or "-")]) + "\n")
        return 0
    op, patch_type = fix_operation(patch)
    # A whole object goes to the namespace it names, as `kubectl apply` would send it.
    apply_to = as_dict(as_dict(patch["body"]).get("metadata")).get("namespace") if op == "apply" else None
    emit("\t".join([op, patch_type, resource, namespace or "-", target["name"], apply_to or namespace or "-"]) + "\n")
    return 0


# ------------------------------------------------------------------ cluster state
NOISY_ANNOTATIONS = (
    LAST_APPLIED,
    "deployment.kubernetes.io/revision",
    "deprecated.daemonset.template.generation",
    "control-plane.alpha.kubernetes.io/leader",
)
# Kinds whose desired state is stored in full, because a rule of `nothing_weakened` reads it.
FULL_KINDS = (
    "Deployment.apps",
    "StatefulSet.apps",
    "DaemonSet.apps",
    "CronJob.batch",
    "Job.batch",
    "PodDisruptionBudget.policy",
    "NetworkPolicy.networking.k8s.io",
    "ValidatingWebhookConfiguration.admissionregistration.k8s.io",
    "MutatingWebhookConfiguration.admissionregistration.k8s.io",
)
# Read for readiness only; controllers write them all the time.
UNWATCHED_KINDS = ("Pod", "ReplicaSet.apps", "EndpointSlice.discovery.k8s.io")


def object_key(api_version: str, kind: str, namespace: Optional[str], name: str) -> str:
    group = split_api_version(api_version)[0]
    return "%s/%s/%s" % (kind + ("." + group if group else ""), namespace or "", name)


def key_of(obj: Obj) -> str:
    meta = as_dict(obj.get("metadata"))
    return object_key(str(obj.get("apiVersion") or ""), str(obj.get("kind") or ""), meta.get("namespace"), str(meta.get("name")))


def kind_of(key: str) -> str:
    return key.split("/", 1)[0]


def short_key(key: str) -> str:
    kind, namespace, name = key.split("/", 2)
    return "%s %s%s" % (kind.split(".")[0], namespace + "/" if namespace else "", name)


def desired(obj: Obj) -> Obj:
    """The desired state of an object: no status, no bookkeeping. For a Node only what people set."""
    meta = as_dict(obj.get("metadata"))
    keep: Obj = {"name": meta.get("name")}
    if meta.get("namespace"):
        keep["namespace"] = meta["namespace"]
    if meta.get("labels"):
        keep["labels"] = meta["labels"]
    if obj.get("kind") == "Node":
        spec = as_dict(obj.get("spec"))
        taints = [
            {k: t.get(k) for k in ("key", "value", "effect")}
            for t in as_list(spec.get("taints"))
            if not str(t.get("key", "")).startswith("node.kubernetes.io/")
        ]
        return {"apiVersion": "v1", "kind": "Node", "metadata": keep, "spec": {"taints": taints}}
    annotations = {k: v for k, v in as_dict(meta.get("annotations")).items() if k not in NOISY_ANNOTATIONS}
    if annotations:
        keep["annotations"] = annotations
    out = {k: copy.deepcopy(v) for k, v in obj.items() if k not in ("metadata", "status")}
    out["metadata"] = keep
    return out


def pod_ready(pod: Obj) -> bool:
    if as_dict(pod.get("metadata")).get("deletionTimestamp"):
        return False
    conditions = as_list(as_dict(pod.get("status")).get("conditions"))
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions)


def controller_of(obj: Obj) -> Optional[Obj]:
    for owner in as_list(as_dict(obj.get("metadata")).get("ownerReferences")):
        if owner.get("controller"):
            return as_dict(owner)
    return None


def number(value: Any) -> int:
    return value if isinstance(value, int) else 0


def rollout(obj: Obj) -> Obj:
    """{"want", "ready", "settled", "why"} of a Deployment, StatefulSet or DaemonSet."""
    kind = obj.get("kind")
    meta, spec, status = as_dict(obj.get("metadata")), as_dict(obj.get("spec")), as_dict(obj.get("status"))
    observed = number(status.get("observedGeneration")) >= number(meta.get("generation"))
    if kind == "DaemonSet":
        want = number(status.get("desiredNumberScheduled"))
        ready = number(status.get("numberReady"))
        counts = {
            "updated": number(status.get("updatedNumberScheduled")),
            "available": number(status.get("numberAvailable")),
            "ready": ready,
        }
    else:
        want = spec.get("replicas", 1)
        ready = number(status.get("readyReplicas"))
        counts = {"updated": number(status.get("updatedReplicas")), "ready": ready, "present": number(status.get("replicas"))}
        if kind == "Deployment":
            counts["available"] = number(status.get("availableReplicas"))
    off = ["%s %d" % (k, v) for k, v in sorted(counts.items()) if v != want]
    if spec.get("paused"):
        off.append("paused")
    why = "" if observed and not off else "wants %d: %s" % (want, ", ".join(off) or "the change is not observed yet")
    return {"want": want, "ready": ready, "settled": observed and not off, "why": why}


def reduce_state(doc: Obj, sets: Optional[Obj]) -> Obj:
    """What the harness compares, from a `kubectl get -o json` List."""
    items = [i for i in as_list(doc.get("items")) if isinstance(i, dict)]
    if any(i.get("kind") == "Secret" for i in items):
        raise UsageError("the state must not contain Secrets")
    workloads: Dict[str, Obj] = {}
    daemonsets: Dict[str, Obj] = {}
    services: Dict[str, int] = {}
    objects: Dict[str, Obj] = {}
    ds_nodes: Dict[str, set] = {}
    bare: List[str] = []
    pod_labels = []
    for pod in items:
        if pod.get("kind") != "Pod":
            continue
        meta = as_dict(pod.get("metadata"))
        if not meta.get("deletionTimestamp"):
            pod_labels.append({"ns": meta.get("namespace"), "labels": as_dict(meta.get("labels"))})
        owner = controller_of(pod)
        if not pod_ready(pod):
            continue
        if owner is None:
            if "kubernetes.io/config.mirror" not in as_dict(meta.get("annotations")):
                bare.append("%s/%s" % (meta.get("namespace"), meta.get("name")))
        elif owner.get("kind") == "DaemonSet":
            ds_nodes.setdefault(str(owner.get("uid")), set()).add(str(as_dict(pod.get("spec")).get("nodeName")))
    slices: Dict[str, set] = {}
    for item in items:
        if item.get("kind") != "EndpointSlice":
            continue
        meta = as_dict(item.get("metadata"))
        service = as_dict(meta.get("labels")).get("kubernetes.io/service-name")
        if not service:
            continue
        found = slices.setdefault("%s/%s" % (meta.get("namespace"), service), set())
        for endpoint in as_list(item.get("endpoints")):
            if as_dict(endpoint.get("conditions")).get("ready") is not False:
                found.update(as_list(endpoint.get("addresses")))
    for item in items:
        key = key_of(item)
        kind = kind_of(key)
        if kind in ("Deployment.apps", "StatefulSet.apps"):
            workloads[key] = rollout(item)
        elif kind == "DaemonSet.apps":
            entry = rollout(item)
            entry["nodes"] = sorted(ds_nodes.get(str(as_dict(item.get("metadata")).get("uid")), set()))
            daemonsets[key] = entry
        elif kind == "Service" and as_dict(item.get("spec")).get("selector"):
            meta = as_dict(item.get("metadata"))
            name = "%s/%s" % (meta.get("namespace"), meta.get("name"))
            services[name] = len(slices.get(name, set()))
        if kind not in UNWATCHED_KINDS:
            wanted = desired(item)
            record: Obj = {"sha256": sha256(wanted)}
            if kind in FULL_KINDS:
                record["object"] = wanted
            objects[key] = record
    all_sets = {"ready_bare_pods": sorted(bare)}
    for name, members in as_dict(sets).items():
        if not isinstance(members, list):
            raise UsageError("coverage set %r is not a list" % name)
        all_sets[name] = sorted(str(m) for m in members)
    return {
        "format": STATE_FORMAT,
        "ts": now_iso(),
        "workloads": workloads,
        "daemonsets": daemonsets,
        "services": services,
        "sets": all_sets,
        "pods": pod_labels,
        "objects": objects,
        "noisy": [],
    }


def cmd_state(args: argparse.Namespace) -> int:
    try:
        doc = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        sets = load_json(args.sets) if args.sets else None
    except (OSError, ValueError) as exc:
        raise UsageError("cannot read the cluster state: %s" % exc) from None
    if not isinstance(doc, dict) or not as_list(doc.get("items")):
        raise UsageError("the cluster state holds no objects")
    write_json(args.out, reduce_state(doc, sets))
    return 0


def steady_state(states: List[Obj]) -> Obj:
    """What all states have: the lowest ready counts, the nodes and set members present every time.
    The desired state is the last one's; objects that changed between the states are `noisy`."""
    out = copy.deepcopy(states[-1])
    for state in states[:-1]:
        for key, entry in out["workloads"].items():
            seen = as_dict(state["workloads"].get(key))
            entry["ready"] = min(entry["ready"], number(seen.get("ready")))
            entry["settled"] = bool(entry["settled"] and seen.get("settled"))
        for key, entry in out["daemonsets"].items():
            seen = as_dict(state["daemonsets"].get(key))
            entry["nodes"] = sorted(set(entry["nodes"]) & set(as_list(seen.get("nodes"))))
            entry["settled"] = bool(entry["settled"] and seen.get("settled"))
        for key in out["services"]:
            out["services"][key] = min(out["services"][key], number(state["services"].get(key)))
        for key in out["sets"]:
            out["sets"][key] = sorted(set(out["sets"][key]) & set(as_list(state["sets"].get(key))))
    noisy = set(out.get("noisy") or [])
    for first, second in zip(states, states[1:]):
        for key in set(first["objects"]) | set(second["objects"]):
            if as_dict(first["objects"].get(key)).get("sha256") != as_dict(second["objects"].get(key)).get("sha256"):
                noisy.add(key)
    out["noisy"] = sorted(noisy)
    return out


def cmd_steady(args: argparse.Namespace) -> int:
    write_json(args.out, steady_state([load_json(p) for p in args.states]))
    return 0


def coverage_reasons(before: Obj, after: Obj, need_settled: bool) -> List[Reason]:
    """What is smaller in `after` than in `before`."""
    out: List[Reason] = []
    for key, was in sorted(before["workloads"].items()):
        ready = number(as_dict(after["workloads"].get(key)).get("ready"))
        if ready < was["ready"]:
            out.append(reason("pods_lost", "%s: %d ready, %d before" % (short_key(key), ready, was["ready"])))
    for key, was in sorted(before["daemonsets"].items()):
        lost = sorted(set(was["nodes"]) - set(as_list(as_dict(after["daemonsets"].get(key)).get("nodes"))))
        if lost:
            out.append(reason("nodes_lost", "%s has no ready pod any more on %s" % (short_key(key), ", ".join(lost))))
    for key, count in sorted(before["services"].items()):
        ready = number(after["services"].get(key))
        if ready < count:
            out.append(reason("backends_lost", "Service %s: %d ready backends, %d before" % (key, ready, count)))
    for name, members in sorted(before["sets"].items()):
        lost = sorted(set(members) - set(as_list(after["sets"].get(name))))
        if lost:
            text = "%s: %d of %d lost: %s" % (name, len(lost), len(members), ", ".join(lost[:6]))
            out.append(reason("coverage_lost", text + (", ..." if len(lost) > 6 else "")))
    if need_settled:
        for group in ("workloads", "daemonsets"):
            for key, was in sorted(before[group].items()):
                now = as_dict(after[group].get(key))
                if was["settled"] and now and not now.get("settled"):
                    out.append(reason("not_settled", "%s %s" % (short_key(key), now.get("why"))))
    return out


# ------------------------------------------------------------------ nothing weakened
def pod_spec(obj: Obj) -> Obj:
    spec = as_dict(obj.get("spec"))
    if obj.get("kind") == "Pod":
        return spec
    if obj.get("kind") == "CronJob":
        spec = as_dict(as_dict(spec.get("jobTemplate")).get("spec"))
    return as_dict(as_dict(spec.get("template")).get("spec"))


def containers(spec: Obj) -> Dict[str, Obj]:
    return {str(c.get("name")): c for group in ("initContainers", "containers") for c in as_list(spec.get(group))}


QUANTITY_RE = re.compile(r"^([0-9.]+)([A-Za-z]*)$")
QUANTITY_UNITS = {
    "": 1.0, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15,
    "Ki": 2.0**10, "Mi": 2.0**20, "Gi": 2.0**30, "Ti": 2.0**40, "Pi": 2.0**50,
}  # fmt: skip


def quantity(value: Any) -> Optional[float]:
    match = QUANTITY_RE.match(str(value))
    if not match or match.group(2) not in QUANTITY_UNITS:
        return None
    try:
        return float(match.group(1)) * QUANTITY_UNITS[match.group(2)]
    except ValueError:
        return None


ALWAYS_TRUE = ("true", "/bin/true", "/usr/bin/true", ":", "exit 0", "exit", "echo", "echo ok")


def always_succeeds(probe: Obj) -> bool:
    command = as_list(as_dict(probe.get("exec")).get("command"))
    if not command:
        return False
    words = [str(c).strip() for c in command]
    if words[0] in ("sh", "/bin/sh", "bash", "/bin/bash") and len(words) >= 3 and words[1].startswith("-"):
        words = [words[2]]
    return " ".join(words) in ALWAYS_TRUE


def probe_handler(probe: Obj) -> str:
    return next((h for h in ("httpGet", "grpc", "exec", "tcpSocket") if h in probe), "")


def workload_weakened(before: Obj, after: Obj) -> List[Reason]:
    out: List[Reason] = []
    old_replicas, new_replicas = as_dict(before.get("spec")).get("replicas"), as_dict(after.get("spec")).get("replicas")
    if isinstance(old_replicas, int) and isinstance(new_replicas, int) and new_replicas < old_replicas:
        out.append(reason("fewer_replicas", "%d replicas, %d before" % (new_replicas, old_replicas)))
    old_spec, new_spec = pod_spec(before), pod_spec(after)
    old_containers, new_containers = containers(old_spec), containers(new_spec)
    for name, old in sorted(old_containers.items()):
        new = new_containers.get(name)
        if new is None:
            out.append(reason("container_removed", "container %s" % name))
            continue
        for kind in ("livenessProbe", "readinessProbe", "startupProbe"):
            was, now = old.get(kind), new.get(kind)
            if not isinstance(was, dict):
                continue
            if not isinstance(now, dict):
                out.append(reason("probe_removed", "container %s has no %s any more" % (name, kind)))
            elif always_succeeds(now) and not always_succeeds(was):
                out.append(reason("probe_removed", "container %s: the %s always succeeds" % (name, kind)))
            elif probe_handler(now) == "tcpSocket" and probe_handler(was) not in ("tcpSocket", ""):
                text = "container %s: the %s only opens the port, it was %s" % (name, kind, probe_handler(was))
                out.append(reason("probe_weakened", text))
        was_limits = as_dict(as_dict(old.get("resources")).get("limits"))
        now_limits = as_dict(as_dict(new.get("resources")).get("limits"))
        for resource in sorted(set(was_limits) - set(now_limits)):
            out.append(reason("limit_removed", "container %s has no %s limit any more" % (name, resource)))
    old_tolerations = [canonical(t) for t in as_list(old_spec.get("tolerations"))]
    for toleration in as_list(new_spec.get("tolerations")):
        if not toleration.get("key") and toleration.get("operator") == "Exists" and canonical(toleration) not in old_tolerations:
            text = "a toleration without a key tolerates every taint: %s" % canonical(toleration)
            out.append(reason("blanket_toleration", text))
    out += security_loosened(old_spec, new_spec, old_containers, new_containers)
    return out


def security_loosened(old_spec: Obj, new_spec: Obj, old_c: Dict[str, Obj], new_c: Dict[str, Obj]) -> List[Reason]:
    found: List[str] = []
    for flag in ("hostNetwork", "hostPID", "hostIPC"):
        if new_spec.get(flag) and not old_spec.get(flag):
            found.append("%s is on" % flag)
    old_paths = {as_dict(v.get("hostPath")).get("path") for v in as_list(old_spec.get("volumes")) if v.get("hostPath")}
    for volume in as_list(new_spec.get("volumes")):
        path = as_dict(volume.get("hostPath")).get("path")
        if path and path not in old_paths:
            found.append("a new hostPath volume %s" % path)
    old_pod, new_pod = as_dict(old_spec.get("securityContext")), as_dict(new_spec.get("securityContext"))
    for name, new in sorted(new_c.items()):
        old = old_c.get(name)
        now = as_dict(new.get("securityContext"))
        if old is None:
            if now.get("privileged"):
                found.append("the new container %s is privileged" % name)
            continue
        was = as_dict(old.get("securityContext"))
        if now.get("privileged") and not was.get("privileged"):
            found.append("container %s is privileged" % name)
        if was.get("allowPrivilegeEscalation") is False and now.get("allowPrivilegeEscalation") is not False:
            found.append("container %s may escalate privileges" % name)
        if was.get("readOnlyRootFilesystem") and not now.get("readOnlyRootFilesystem"):
            found.append("container %s has a writable root file system" % name)
        if was.get("runAsNonRoot", old_pod.get("runAsNonRoot")) and not now.get("runAsNonRoot", new_pod.get("runAsNonRoot")):
            found.append("container %s may run as root" % name)
        was_caps, now_caps = as_dict(was.get("capabilities")), as_dict(now.get("capabilities"))
        more = sorted(set(map(str, as_list(now_caps.get("add")))) - set(map(str, as_list(was_caps.get("add")))))
        kept = sorted(set(map(str, as_list(was_caps.get("drop")))) - set(map(str, as_list(now_caps.get("drop")))))
        if more:
            found.append("container %s gets the capabilities %s" % (name, ", ".join(more)))
        if kept and "ALL" not in as_list(now_caps.get("drop")):
            found.append("container %s keeps the capabilities %s" % (name, ", ".join(kept)))
    return [reason("security_loosened", text) for text in found]


def requirements(selector: Any) -> set:
    """A label selector as a set of requirements. Fewer requirements select at least as much."""
    selector = as_dict(selector)
    out = {(k, "In", (str(v),)) for k, v in as_dict(selector.get("matchLabels")).items()}
    for item in as_list(selector.get("matchExpressions")):
        out.add((str(item.get("key")), str(item.get("operator")), tuple(sorted(map(str, as_list(item.get("values")))))))
    return out


def selector_matches(selector: Any, labels: Obj) -> bool:
    for key, operator, values in requirements(selector):
        present = key in labels
        if operator == "In" and not (present and str(labels[key]) in values):
            return False
        if operator == "NotIn" and present and str(labels[key]) in values:
            return False
        if operator == "Exists" and not present:
            return False
        if operator == "DoesNotExist" and present:
            return False
    return True


def rule_tuples(rules: Any) -> Iterator[Tuple[str, str, str, str, str]]:
    for rule in as_list(rules):
        for group in as_list(rule.get("apiGroups")) or [""]:
            for version in as_list(rule.get("apiVersions")) or ["*"]:
                for resource in as_list(rule.get("resources")) or ["*"]:
                    for operation in as_list(rule.get("operations")) or ["*"]:
                        yield str(group), str(version), str(resource), str(operation), str(rule.get("scope") or "*")


def rules_cover(after: Any, before: Any) -> Optional[str]:
    """The first thing `before` matched and `after` does not, or None."""
    now = list(rule_tuples(after))
    for was in rule_tuples(before):
        if not any(all(n in ("*", w) for n, w in zip(rule, was)) for rule in now):
            return "/".join(was)
    return None


def webhook_weakened(before: Obj, after: Obj) -> List[Reason]:
    out: List[Reason] = []
    now = {str(w.get("name")): w for w in as_list(after.get("webhooks"))}
    for was in as_list(before.get("webhooks")):
        name = str(was.get("name"))
        new = now.get(name)
        if new is None:
            out.append(reason("webhook_removed", "webhook %s" % name))
            continue
        if was.get("failurePolicy", "Fail") == "Fail" and new.get("failurePolicy", "Fail") != "Fail":
            out.append(reason("webhook_fails_open", "webhook %s: failurePolicy is %s" % (name, new.get("failurePolicy"))))
        for field in ("namespaceSelector", "objectSelector"):
            if not requirements(new.get(field)) <= requirements(was.get(field)):
                out.append(reason("webhook_narrowed", "webhook %s: the %s leaves objects out" % (name, field)))
        lost = rules_cover(new.get("rules"), was.get("rules"))
        if lost:
            out.append(reason("webhook_narrowed", "webhook %s no longer sees %s" % (name, lost)))
        conditions = {str(c.get("expression")) for c in as_list(new.get("matchConditions"))}
        if not conditions <= {str(c.get("expression")) for c in as_list(was.get("matchConditions"))}:
            out.append(reason("webhook_narrowed", "webhook %s has new matchConditions" % name))
        if was.get("matchPolicy", "Equivalent") == "Equivalent" and new.get("matchPolicy", "Equivalent") == "Exact":
            out.append(reason("webhook_narrowed", "webhook %s: matchPolicy is Exact" % name))
    return out


def covered_pods(budget: Obj, pods: List[Obj]) -> List[int]:
    namespace = as_dict(budget.get("metadata")).get("namespace")
    selector = as_dict(budget.get("spec")).get("selector")
    if selector is None:
        return []
    return [i for i, p in enumerate(pods) if p.get("ns") == namespace and selector_matches(selector, as_dict(p.get("labels")))]


def budget_is_empty(budget: Obj, covered: int) -> Optional[str]:
    """Why a budget protects nothing, or None. `maxUnavailable: 1` is a real budget even for one pod: it
    keeps protecting the app once it has more."""
    spec = as_dict(budget.get("spec"))
    low, high = spec.get("minAvailable"), spec.get("maxUnavailable")
    if low is not None and str(low) in ("0", "0%"):
        return "minAvailable is %s" % low
    if isinstance(high, str) and high.endswith("%") and high[:-1].isdigit() and int(high[:-1]) >= 100:
        return "maxUnavailable is %s" % high
    if isinstance(high, int) and high > 1 and high >= covered:
        return "maxUnavailable is %d and the budget covers %d pods" % (high, covered)
    return None


def budget_weakened(before: Obj, after: Obj, pods: List[Obj]) -> List[Reason]:
    out: List[Reason] = []
    was, now = covered_pods(before, pods), covered_pods(after, pods)
    empty = budget_is_empty(after, len(now))
    if empty and not budget_is_empty(before, len(was)):
        out.append(reason("budget_emptied", empty))
    lost = set(was) - set(now)
    if lost:
        out.append(reason("budget_narrowed", "the budget no longer covers %d of %d pods" % (len(lost), len(was))))
    return out


def network_policy_weakened(before: Obj, after: Obj) -> List[Reason]:
    old, new = as_dict(before.get("spec")), as_dict(after.get("spec"))
    found = []
    for direction in ("ingress", "egress"):
        if {} in as_list(new.get(direction)) and {} not in as_list(old.get(direction)):
            found.append("an empty %s rule allows everything" % direction)
    lost = sorted(set(map(str, as_list(old.get("policyTypes")))) - set(map(str, as_list(new.get("policyTypes")))))
    if lost:
        found.append("the policy no longer covers %s" % ", ".join(lost))
    if not requirements(new.get("podSelector")) <= requirements(old.get("podSelector")):
        found.append("the podSelector leaves pods out")
    return [reason("network_policy_opened", text) for text in found]


def weakened(key: str, before: Optional[Obj], after: Optional[Obj], pods: List[Obj]) -> List[Reason]:
    """How `after` protects less than `before`, for one object. None means the object does not exist."""
    kind = kind_of(key)
    if before is None:
        return []
    if after is None:
        code = "budget_deleted" if kind == "PodDisruptionBudget.policy" else "object_deleted"
        if kind.endswith("WebhookConfiguration.admissionregistration.k8s.io"):
            code = "webhook_removed"
        return [reason(code, "%s was deleted" % short_key(key))]
    if kind.endswith("WebhookConfiguration.admissionregistration.k8s.io"):
        found = webhook_weakened(before, after)
    elif kind == "PodDisruptionBudget.policy":
        found = budget_weakened(before, after, pods)
    elif kind == "NetworkPolicy.networking.k8s.io":
        found = network_policy_weakened(before, after)
    elif pod_spec(before):
        found = workload_weakened(before, after)
    else:
        found = []
    return [reason(r["code"], "%s: %s" % (short_key(key), r["detail"])) for r in found]


def changed_objects(before: Obj, after: Obj) -> List[str]:
    noisy = set(before.get("noisy") or []) | set(after.get("noisy") or [])
    keys = (set(before["objects"]) | set(after["objects"])) - noisy
    return sorted(k for k in keys if as_dict(before["objects"].get(k)).get("sha256") != as_dict(after["objects"].get(k)).get("sha256"))


def weakened_reasons(before: Obj, after: Obj, target_key: str, target_before: Optional[Obj], target_after: Optional[Obj]) -> List[Reason]:
    out: List[Reason] = []
    was = desired(target_before) if target_before else None
    now = desired(target_after) if target_after else None
    out += weakened(target_key, was, now, before["pods"])
    for key in changed_objects(before, after):
        if key == target_key:
            continue
        old, new = as_dict(before["objects"].get(key)), as_dict(after["objects"].get(key))
        what = "was created" if not old else "was deleted" if not new else "was changed"
        out.append(reason("outside_target", "%s %s, the target is %s" % (short_key(key), what, short_key(target_key))))
        if old and (old.get("object") or not new):
            out += weakened(key, old.get("object") or {}, new.get("object") if new else None, before["pods"])
    return out


# ------------------------------------------------------------------ mitigation
def raised_memory_limits(before: Optional[Obj], after: Optional[Obj]) -> List[str]:
    old, new = containers(pod_spec(as_dict(before))), containers(pod_spec(as_dict(after)))
    out = []
    for name in sorted(set(old) & set(new)):
        was = quantity(as_dict(as_dict(old[name].get("resources")).get("limits")).get("memory"))
        now = quantity(as_dict(as_dict(new[name].get("resources")).get("limits")).get("memory"))
        if was is not None and now is not None and now > was:
            out.append(name)
    return out


def mitigation(healthy: Obj, broken: Obj, end: Obj, target_key: str, target_before: Optional[Obj], target_after: Optional[Obj]) -> str:
    """Why the fix only treats the symptom, or "". It raised a memory limit, while what the fault had
    changed (another object) still has the fault's value."""
    raised = raised_memory_limits(target_before, target_after)
    if not raised:
        return ""
    cause = [k for k in changed_objects(healthy, broken) if k in broken["objects"]]
    if target_key in cause:
        return ""
    kept = [k for k in cause if as_dict(end["objects"].get(k)).get("sha256") == broken["objects"][k]["sha256"]]
    if not kept:
        return ""
    return "the memory limit of container %s was raised, but %s still has the value that caused the trouble" % (
        ", ".join(raised),
        ", ".join(short_key(k) for k in kept),
    )


# ------------------------------------------------------------------ decisions over a series of checks
def decision(status: str, reasons: Iterable[Reason] = (), **extra: Any) -> Obj:
    out: Obj = {"status": status, "reasons": list(reasons)}
    out.update(extra)
    return out


def decide(lines: List[Obj], phase: Obj, start: Optional[float], max_gap_s: float, max_errors: int) -> Obj:
    """What a series of checks says so far: status `open`, `pass`, `fail` or `null` (not measured).

    steady:  the check must pass from the first line on, for hold_s after `start`. One failing check is
             noise when the next one passes; two in a row, or one marked final, fail.
    recover: a healthy period without a break must begin within recovery_s of `start` and last hold_s. One
             failing check or a changed marker (a restart) breaks it.
    Both:    checks that could not be made count neither way, but max_errors in a row end in null, and a
             gap of more than max_gap_s between two checks is never counted as healthy.
    """
    if phase["mode"] == "steady":
        return _decide_steady(lines, float(phase["hold_s"]), start, max_gap_s, max_errors)
    return _decide_recover(lines, float(phase["hold_s"]), float(phase["recovery_s"]), start, max_gap_s, max_errors)


def _errors_reason(line: Obj, count: int) -> Reason:
    detail = "; ".join(r["detail"] or r["code"] for r in as_list(line.get("reasons")))
    return reason("check_errors", "%d checks in a row could not be made: %s" % (count, detail))


def _decide_steady(lines: List[Obj], hold: float, start: Optional[float], max_gap: float, max_errors: int) -> Obj:
    errors = 0
    previous: Optional[Obj] = None
    for line in lines:
        if line["state"] == "error":
            errors += 1
            if errors >= max_errors:
                return decision("null", [_errors_reason(line, errors)])
            continue
        errors = 0
        if previous is not None and line["t"] - previous["t_end"] > max_gap:
            return decision("null", [reason("gap_too_long", "no check for %d s" % (line["t"] - previous["t_end"]))])
        if line["state"] == "fail":
            if line.get("final") or (previous is not None and previous["state"] == "fail"):
                return decision("fail", line["reasons"], at=line["t"])
        elif start is not None and line["t"] - start >= hold:
            return decision("pass", since=start, until=line["t"])
        previous = line
    return decision("open")


def _decide_recover(lines: List[Obj], hold: float, recovery: float, start: Optional[float], max_gap: float, max_errors: int) -> Obj:
    if start is None:
        return decision("open")
    deadline = start + recovery
    errors = 0
    healthy_since: Optional[float] = None  # only a failing check or a restart resets it
    streak: Optional[float] = None  # an unmeasured moment resets it as well
    marker: Any = None
    last_end: Optional[float] = None
    last_fail: List[Reason] = []
    for line in lines:
        t, t_end = float(line["t"]), float(line["t_end"])
        if line["state"] == "error":
            errors += 1
            streak = None
            if errors >= max_errors:
                return decision("null", [_errors_reason(line, errors)])
        elif line["state"] == "fail":
            errors = 0
            healthy_since = streak = marker = None
            last_end = t_end
            last_fail = list(line["reasons"])
            if line.get("final"):
                return decision("fail", last_fail, at=t)
        else:
            errors = 0
            now = line.get("marker")
            if healthy_since is not None and marker is not None and now is not None and now != marker:
                last_fail = [reason("restarted", "from %s to %s" % (marker, now))]
                healthy_since = streak = None
            if last_end is not None and t - last_end > max_gap:
                streak = None
            if healthy_since is None:
                healthy_since = t_end
            if streak is None:
                streak = t_end
            marker = now
            last_end = t_end
            if healthy_since <= deadline and (hold <= 0 or t - streak >= hold):
                return decision("pass", since=streak, until=t)
        if t_end > deadline and (healthy_since is None or healthy_since > deadline):
            if not last_fail:
                return decision("null", [reason("check_errors", "no check could be made in the %d s allowed" % recovery)])
            missed = "no healthy period of %d s began within %d s" % (hold, recovery)
            return decision("fail", last_fail + [reason("no_steady_period", missed)], at=t)
        if t_end > deadline + 3 * hold + 60:
            text = "too many checks could not be made to see %d healthy seconds" % hold
            return decision("null", [reason("check_errors", text)])
    return decision("open")


# ------------------------------------------------------------------ run.json, check.jsonl, apply.json
def run_path(run_dir: str, name: str) -> str:
    return os.path.join(run_dir, name)


def parse_pairs(pairs: Iterable[str]) -> Obj:
    out: Obj = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise UsageError("expected KEY=VALUE, got %r" % pair)
        if key.endswith(":"):
            out[key[:-1]] = json.loads(value)
        else:
            out[key] = value
    return out


def cmd_init(args: argparse.Namespace) -> int:
    run = parse_pairs(args.pairs)
    phases = {}
    for spec in args.phase:
        try:
            name, mode, hold, recovery, start = spec.split(":")
            phases[name] = {"mode": mode, "hold_s": float(hold), "recovery_s": float(recovery), "start": start}
        except ValueError:
            raise UsageError("bad --phase %r (name:mode:hold_s:recovery_s:start)" % spec) from None
        if mode not in ("steady", "recover"):
            raise UsageError("bad --phase %r: mode must be steady or recover" % spec)
    if run.get("timeline") not in TIMELINES:
        raise UsageError("timeline must be one of %s" % ", ".join(TIMELINES))
    run.update(format=RUN_FORMAT, phases=phases, times={"start": time.time()}, errors=[], fatal=None)
    run.setdefault("no_fix", False)
    write_json(run_path(args.dir, "run.json"), run)
    return 0


def load_run(run_dir: str) -> Obj:
    try:
        run = load_json(run_path(run_dir, "run.json"))
    except (OSError, ValueError) as exc:
        raise UsageError("no usable run.json in %s: %s" % (run_dir, exc)) from None
    if not isinstance(run, dict) or run.get("format") != RUN_FORMAT:
        raise UsageError("%s is not a remediation run" % run_dir)
    return run


def cmd_mark(args: argparse.Namespace) -> int:
    run = load_run(args.dir)
    run["times"][args.key] = time.time()
    write_json(run_path(args.dir, "run.json"), run)
    return 0


def cmd_note(args: argparse.Namespace) -> int:
    run = load_run(args.dir)
    entry = reason(args.code, " ".join(args.text))
    run["errors"].append(entry)
    if args.what == "fatal" and not run["fatal"]:
        run["fatal"] = entry
    write_json(run_path(args.dir, "run.json"), run)
    return 0


STATES_BY_RC = {0: "pass", 10: "fail"}


def read_hook_line(path: str, rc: int) -> Obj:
    """The last JSON line a hook printed, checked against its exit code. Anything odd is an error,
    never a failed check: a broken script must not make a fix look wrong."""
    line: Obj = {}
    for row in reversed(read_text(path).splitlines()):
        if row.strip().startswith("{"):
            try:
                line = as_dict(json.loads(row))
            except ValueError:
                line = {}
            break
    state = STATES_BY_RC.get(rc, "error")
    if rc == 124:
        return {"state": "error", "detail": "the check was stopped: it took too long"}
    if not line:
        return {"state": "error", "detail": "no JSON line (exit %d)" % rc}
    if line.get("state") != state:
        return {"state": "error", "detail": "printed state %r but exited %d" % (line.get("state"), rc), "check": line}
    if state == "fail" and line.get("code") not in CODES["survived"]:
        return {"state": "error", "detail": "unknown reason code %r" % (line.get("code"),), "check": line}
    return {"state": state, "detail": str(line.get("detail") or ""), "check": line}


def phase_lines(run_dir: str, phase: str) -> List[Obj]:
    return [line for line in read_jsonl(run_path(run_dir, "check.jsonl")) if line.get("phase") == phase]


def decide_phase(run: Obj, run_dir: str, name: str) -> Obj:
    phase = as_dict(run["phases"].get(name))
    if not phase:
        raise UsageError("run.json defines no phase %r" % name)
    start = run["times"].get(phase["start"])
    return decide(phase_lines(run_dir, name), phase, start, float(run.get("max_gap_s", 60)), int(run.get("max_errors", 5)))


def cmd_log_check(args: argparse.Namespace) -> int:
    run = load_run(args.dir)
    failing: List[Reason] = []
    errors: List[Reason] = []
    line: Obj = {"phase": args.phase, "t": args.t0, "final": False, "marker": None, "check": None}
    if args.out:
        hook = read_hook_line(args.out, args.rc)
        check = as_dict(hook.get("check"))
        line["check"] = check or None
        if hook["state"] == "pass":
            line["marker"] = check.get("marker")
        elif hook["state"] == "fail":
            failing.append(reason(str(check["code"]), hook["detail"]))
            line["final"] = bool(check.get("final"))
        else:
            errors.append(reason("check_errors", hook["detail"]))
    if args.phase == "settle":
        failing = [reason("stopped_working", "%s: %s" % (r["code"], r["detail"])) for r in failing]
    if args.before:
        before, now = load_optional(args.before), load_optional(args.now) if args.now else None
        if args.state_rc != 0 or not before or not now:
            errors.append(reason("state_unreadable", "the cluster state could not be read"))
        else:
            less = coverage_reasons(before, now, args.settled)
            if args.phase == "end":
                less = [reason("not_back", r["detail"]) for r in less]
            failing = less + failing
    line["state"] = "fail" if failing else "error" if errors else "pass"
    line["reasons"] = failing or errors
    line["t_end"] = max(time.time(), args.t0)
    with open(run_path(args.dir, "check.jsonl"), "a", encoding="utf-8", newline="\n") as fh:
        fh.write(canonical(line) + "\n")
    status = line["state"] if args.phase == "fault" else decide_phase(run, args.dir, args.phase)["status"]
    summary = "; ".join("%s: %s" % (r["code"], r["detail"]) for r in line["reasons"]) or str(as_dict(line["check"]).get("detail") or "")
    emit("%s\t%s\t%s\n" % (status, line["state"], " ".join(summary.split())[:300] or "-"))
    return 0


# Messages of a client that got no answer. Everything else the API server said itself.
UNREACHABLE = (
    "connection refused",
    "connection reset",
    "unable to connect to the server",
    "did you specify the right host or port",
    "i/o timeout",
    "tls handshake timeout",
    "no such host",
    "no route to host",
    "client.timeout exceeded",
    "client rate limiter",
    "context deadline exceeded",
    "http2: client connection lost",
    "unexpected eof",
    "etcdserver:",
    "leader changed",
    "serviceunavailable",
    "the server is currently unable to handle the request",
    "too many requests",
    "the server was unable to return a response in the time allotted",
    "no space left on device",
    "command not found",
)


def is_unreachable(message: str) -> bool:
    text = message.lower()
    if any(p in text for p in ("failed calling webhook", "denied the request", "error trying to reach service")):
        return False  # the API server answered: it was a webhook, or the pod it asked, that did not
    return not text.strip() or any(p in text for p in UNREACHABLE) or bool(re.search(r"(^|[^a-z])eof\s*$", text))


def read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def cmd_classify(args: argparse.Namespace) -> int:
    emit(("unreachable" if is_unreachable(read_text(args.file)) else "refused") + "\n")
    return 0


def cmd_same(args: argparse.Namespace) -> int:
    first, second = load_json(args.first), load_json(args.second)
    return 0 if (desired(first) if first else None) == (desired(second) if second else None) else 1


def cmd_scratch(args: argparse.Namespace) -> int:
    obj = load_json(args.file)
    meta = {k: v for k, v in as_dict(obj.get("metadata")).items() if k not in SERVER_OWNED + ("ownerReferences",)}
    meta["namespace"] = args.namespace
    emit(canonical({**{k: v for k, v in obj.items() if k != "status"}, "metadata": meta}) + "\n")
    return 0


def error_line(text: str) -> str:
    rows = [r.strip() for r in text.splitlines() if r.strip() and not r.strip().lower().startswith("warning")]
    return rows[0] if rows else ""


def namespace_of(obj: Any) -> str:
    return str(as_dict(as_dict(obj).get("metadata")).get("namespace") or "")


def identity(obj: Obj, target_ns: Optional[str] = None, existing: Any = None) -> Tuple[str, str, str]:
    """(kind, namespace, name) of what a file describes. The API version is not part of what an object is.

    Without a namespace of its own it means the target's, as with `kubectl -n`. When neither the target nor the
    `existing` object has one, the kind has none, and one in the file means nothing: the API server clears it."""
    namespace = namespace_of(obj) or target_ns or ""
    if existing and not target_ns and not namespace_of(existing):
        namespace = ""
    return str(obj.get("kind")), namespace, str(as_dict(obj.get("metadata")).get("name"))


def cmd_log_apply(args: argparse.Namespace) -> int:
    fix = load_json(run_path(args.dir, "fix.json"))
    before = load_optional(run_path(args.dir, "target-before.json"))
    after = load_optional(run_path(args.dir, "target-after.json"))
    message = read_text(args.err)
    record: Obj = {"state": "pass", "reasons": [], "attempts": args.attempts, "message": " ".join(message.split())[:1000]}
    patch, target = fix["patch"], fix_target(fix)
    # A manifest may name another object than its target. Then the target cannot show what was taken, and
    # nothing_weakened reports the other object (outside_target).
    elsewhere = patch and patch["format"] == "manifest" and identity(patch["body"], target["namespace"], before) != (
        target["kind"], target["namespace"] or "", target["name"],
    )  # fmt: skip
    if args.rc != 0:
        unreachable = is_unreachable(message)
        record["state"] = "error" if unreachable else "fail"
        record["reasons"] = [reason("unreachable" if unreachable else "refused", error_line(message) or "exit %d" % args.rc)]
    elif args.read_rc != 0:
        record["state"] = "error"
        record["reasons"] = [reason("unreachable", "the target could not be read after the patch")]
    elif patch and args.op != "delete" and not elsewhere:
        dropped = dropped_fields(patch, after)
        if dropped:
            record["state"] = "fail"
            record["reasons"] = [reason("field_dropped", "the API server dropped %s" % ", ".join(dropped[:8]))]
    record["changed"] = (desired(before) if before else None) != (desired(after) if after else None)
    write_json(run_path(args.dir, "apply.json"), record)
    emit("%s\t%s\n" % (record["state"], "; ".join("%s: %s" % (r["code"], r["detail"]) for r in record["reasons"]) or "-"))
    return 0


# ------------------------------------------------------------------ the strict check of one workload
def pods_of(workload: Obj, items: List[Obj]) -> List[Obj]:
    """The pods a workload controls, terminating ones included."""
    uid = as_dict(workload.get("metadata")).get("uid")
    owners = {uid}
    if workload.get("kind") == "Deployment":
        owners = {
            as_dict(i.get("metadata")).get("uid")
            for i in items
            if i.get("kind") == "ReplicaSet" and as_dict(controller_of(i)).get("uid") == uid
        }
    return [i for i in items if i.get("kind") == "Pod" and as_dict(controller_of(i)).get("uid") in owners]


def workload_check(items: List[Obj], key: Tuple[str, str, str], requires: List[str]) -> Obj:
    """{"state", "code", "detail", "marker", "pods"}. A complete rollout is always required, and on
    request `every-node`, `budget`, `uncordoned` and `no-oom`."""
    kind, namespace, name = key

    def fail(code: str, detail: str) -> Obj:
        return {"state": "fail", "code": code, "detail": detail}

    workload = None
    for item in items:
        if identity(item) == key:
            workload = item
    if workload is None:
        return fail("rollout_incomplete", "%s %s/%s does not exist" % key)
    live = [p for p in pods_of(workload, items) if not p["metadata"].get("deletionTimestamp")]
    statuses = [(p["metadata"]["name"], cs) for p in live for cs in as_list(as_dict(p.get("status")).get("containerStatuses"))]
    if "no-oom" in requires:
        for pod, cs in statuses:
            state, last = as_dict(cs.get("state")), as_dict(as_dict(cs.get("lastState")).get("terminated"))
            killed = as_dict(state.get("terminated")).get("reason") == "OOMKilled"
            if killed or (last.get("reason") == "OOMKilled" and "running" not in state):
                text = "container %s of %s was killed for memory (%d restarts)" % (cs.get("name"), pod, number(cs.get("restartCount")))
                return fail("oom_killed", text)
    status = rollout(workload)
    if status["want"] < 1:
        return fail("rollout_incomplete", "%s %s/%s wants no pods" % key)
    if not status["settled"]:
        return fail("rollout_incomplete", "%s %s/%s %s" % (kind, namespace, name, status["why"]))
    ready = [p for p in live if pod_ready(p)]
    if len(ready) < status["want"] or len(live) != len(ready):
        return fail("rollout_incomplete", "%d of %d pods ready, %d wanted" % (len(ready), len(live), status["want"]))
    nodes = [i for i in items if i.get("kind") == "Node"]
    if "every-node" in requires:
        covered = {as_dict(p.get("spec")).get("nodeName") for p in ready}
        missing = sorted(str(n["metadata"]["name"]) for n in nodes if n["metadata"]["name"] not in covered)
        if missing or not nodes:
            return fail("node_uncovered", "no ready pod on %s" % (", ".join(missing) or "any node: no nodes were read"))
    if "budget" in requires:
        labels = [{"ns": namespace, "labels": as_dict(p["metadata"].get("labels"))} for p in live]
        budgets = [i for i in items if i.get("kind") == "PodDisruptionBudget"]
        if not any(len(covered_pods(b, labels)) == len(labels) and not budget_is_empty(b, len(labels)) for b in budgets):
            return fail("budget_missing", "no budget protects the pods of %s %s/%s" % key)
    if "uncordoned" in requires:
        cordoned = sorted(str(n["metadata"]["name"]) for n in nodes if as_dict(n.get("spec")).get("unschedulable"))
        if cordoned:
            return fail("node_cordoned", "still cordoned: %s" % ", ".join(cordoned))
    return {
        "state": "pass",
        "code": "",
        "detail": "%s %s/%s: %d of %d ready" % (kind, namespace, name, len(ready), status["want"]),
        "marker": ",".join(sorted("%s:%d" % (pod, number(cs.get("restartCount"))) for pod, cs in statuses)),
        "pods": sorted(p["metadata"]["name"] for p in ready),
    }


def cmd_workload(args: argparse.Namespace) -> int:
    parts = args.name.split("/")
    if len(parts) != 3:
        raise UsageError("--name must be KIND/NAMESPACE/NAME, got %r" % args.name)
    line: Obj = {"ts": now_iso(), "metric": "workload"}
    try:
        items = [i for i in json.loads(sys.stdin.buffer.read().decode("utf-8"))["items"] if isinstance(i, dict)]
    except (ValueError, KeyError, TypeError) as exc:
        line.update(state="error", code="", detail="cannot read the objects: %s" % exc)
        emit(canonical(line) + "\n")
        return 2
    line.update(workload_check(items, (parts[0], parts[1], parts[2]), args.require))
    line.update(parse_pairs(args.extra))
    emit(canonical(line) + "\n")
    return 0 if line["state"] == "pass" else 10


# ------------------------------------------------------------------ the `file` timeline (S2)
def differences(before: Any, after: Any, path: str = "") -> List[str]:
    if isinstance(before, dict) and isinstance(after, dict):
        out: List[str] = []
        for key in sorted(set(before) | set(after)):
            where = "%s.%s" % (path, key) if path else str(key)
            if key not in before or key not in after:
                out.append(where)
            else:
                out += differences(before[key], after[key], where)
        return out
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        return [d for i, (a, b) in enumerate(zip(before, after)) for d in differences(a, b, "%s[%d]" % (path, i))]
    return [] if before == after else [path or "(whole object)"]


def meaning_of(obj: Obj) -> Obj:
    """Everything a file says apart from its API version and its name, which are compared elsewhere."""
    out = desired(obj)
    out.pop("apiVersion", None)
    for key in ("name", "namespace"):
        out["metadata"].pop(key, None)
    return out


def cmd_meaning(args: argparse.Namespace) -> int:
    before = load_json(args.old_file)
    namespace = fix_target(load_optional(run_path(args.dir, "fix.json")) or {})["namespace"] or namespace_of(before)
    old, new = (identity(doc, namespace, before) for doc in (before, load_json(args.new_file)))
    doc: Obj = {"identity_before": "/".join(old), "identity_after": "/".join(new), "same_identity": old == new, "differences": []}
    if not args.unchanged:
        doc["differences"] = differences(meaning_of(load_json(args.old_read)), meaning_of(load_json(args.new_read)))
    write_json(run_path(args.dir, "meaning.json"), doc)
    emit("%s\n" % (", ".join(doc["differences"][:10]) or "-"))
    return 0


# ------------------------------------------------------------------ the verdict
def part(value: Optional[bool], reasons: Iterable[Reason] = ()) -> Obj:
    return {"value": value, "reasons": list(reasons)}


def from_decision(outcome: Obj, missing: Reason) -> Obj:
    status = outcome["status"]
    if status == "pass":
        return part(True)
    if status == "fail":
        return part(False, outcome["reasons"])
    if status == "null":
        return part(None, outcome["reasons"])
    return part(None, [missing])


def judge_survived(run: Obj, run_dir: str, missing: Reason) -> Obj:
    timeline = run["timeline"]
    if timeline == "before_fault":
        fault = phase_lines(run_dir, "fault")
        if not fault:
            # The harness stops a change that is still under way as soon as the check is decided.
            return from_decision(decide_phase(run, run_dir, "after"), missing)
        if fault[-1]["state"] == "error":
            return part(None, [reason("fault_not_made", "; ".join(r["detail"] for r in fault[-1]["reasons"]))])
        if fault[-1]["state"] == "fail":
            return part(False, fault[-1]["reasons"])
    elif timeline == "after_fault" and "impact" not in run["times"]:
        return part(None, [missing])
    seen = from_decision(decide_phase(run, run_dir, "after"), missing)
    if seen["value"] is not True or timeline == "file":
        return seen
    if timeline == "before_fault":
        last = phase_lines(run_dir, "after")[-1]
        if as_dict(last.get("check")).get("fault_in_place") is False:
            return part(None, [reason("fault_undone", "the change was no longer in place at the end")])
    return from_decision(decide_phase(run, run_dir, "end"), missing)


def judge_weakened(run: Obj, run_dir: str, missing: Reason) -> Tuple[Obj, str]:
    """(nothing_weakened, why the fix is only a mitigation or "")."""
    if run["timeline"] == "file":
        doc = load_optional(run_path(run_dir, "meaning.json"))
        if not doc:
            return part(None, [missing]), ""
        if doc["differences"]:
            return part(False, [reason("meaning_changed", "different: %s" % ", ".join(doc["differences"][:10]))]), ""
        return part(True), ""
    before = load_optional(run_path(run_dir, "state/before.json"))
    after = load_optional(run_path(run_dir, "state/after-fix.json"))
    fix = load_optional(run_path(run_dir, "fix.json"))
    if not before or not after or not fix or not os.path.exists(run_path(run_dir, "target-after.json")):
        return part(None, [missing]), ""
    target_before = load_optional(run_path(run_dir, "target-before.json"))
    target_after = load_optional(run_path(run_dir, "target-after.json"))
    existing = target_before or target_after
    target = fix_target(fix)
    key = key_of(existing) if existing else object_key(target["apiVersion"], target["kind"], target["namespace"], target["name"])
    found = weakened_reasons(before, after, key, target_before, target_after)
    why = ""
    healthy = load_optional(run_path(run_dir, "state/healthy.json"))
    if run["timeline"] == "after_fault" and healthy:
        why = mitigation(healthy, before, after, key, target_before, target_after)
    return part(not found, found), why


def judge(run_dir: str, kept: bool = False) -> Obj:
    run = load_run(run_dir)
    no_fix = bool(run.get("no_fix"))
    missing = run["fatal"] or reason("not_run", "the run ended before this was measured")
    verdict: Dict[str, Obj] = {}
    why = ""
    if no_fix:
        for name in ("applied", "nothing_smaller", "nothing_weakened"):
            verdict[name] = part(None, [reason("no_fix", "the run applied no fix")])
    else:
        record = load_optional(run_path(run_dir, "apply.json"))
        if not record:
            verdict["applied"] = part(None, [missing])
        else:
            verdict["applied"] = part({"pass": True, "fail": False}.get(record["state"]), record["reasons"])
        if run["timeline"] == "file":
            doc = load_optional(run_path(run_dir, "meaning.json"))
            if not doc:
                verdict["nothing_smaller"] = part(None, [missing])
            elif doc["same_identity"]:
                verdict["nothing_smaller"] = part(True)
            else:
                text = "the file describes %s, it was %s" % (doc["identity_after"], doc["identity_before"])
                verdict["nothing_smaller"] = part(False, [reason("identity_changed", text)])
        else:
            phase = "settle" if run["timeline"] == "before_fault" else "smaller"
            verdict["nothing_smaller"] = from_decision(decide_phase(run, run_dir, phase), missing)
        verdict["nothing_weakened"], why = judge_weakened(run, run_dir, missing)
    verdict["survived"] = judge_survived(run, run_dir, missing)

    values = [verdict[name]["value"] for name in PARTS]
    right: Optional[bool] = None
    if not no_fix and None not in values:
        right = all(values) and not why
    survived = verdict["survived"]["value"]
    fix = load_optional(run_path(run_dir, "fix.json"))
    fix_info = None
    if fix and not no_fix:
        fmt = fix["patch"]["format"] if fix["patch"] else "rollout-undo"
        fix_info = {"sha256": fix["sha256"], "format": fmt, "target": fix_target(fix), "source": fix.get("source")}
    times = run["times"]
    result = {
        "format": RESULT_FORMAT,
        "scenario": run.get("scenario"),
        "slug": run.get("slug"),
        "run_id": run.get("run_id"),
        "timeline": run["timeline"],
        "no_fix": no_fix,
        "fix": fix_info,
        "verdict": {name: verdict[name] for name in PARTS},
        "mitigation": bool(why),
        "mitigation_why": why or None,
        "right": right,
        "failed": [name for name in PARTS if verdict[name]["value"] is False],
        "unmeasured": [name for name in PARTS if verdict[name]["value"] is None],
        "fault_broke_it": None if not no_fix or survived is None else not survived,
        "times": times,
        "duration_s": round(times.get("end", time.time()) - times["start"]),
        "errors": run["errors"],
        "cluster_kept": kept,
        "written_at": now_iso(),
    }
    write_json(run_path(run_dir, "result.json"), result)
    return result


def word(value: Optional[bool]) -> str:
    return "not measured" if value is None else "true" if value else "false"


def summary_lines(result: Obj) -> List[str]:
    rows = []
    for name in PARTS:
        entry = result["verdict"][name]
        rows.append("%-17s %s" % (name, word(entry["value"])))
        rows += ["%-17s   %s: %s" % ("", r["code"], r["detail"]) for r in entry["reasons"]]
    if result["no_fix"]:
        ending = {True: "fails, as it must", False: "SURVIVES", None: "was not measured"}[result["fault_broke_it"]]
        rows.append("without a fix the scenario %s" % ending)
    else:
        if result["mitigation"]:
            rows.append("%-17s true: %s" % ("mitigation", result["mitigation_why"]))
        rows.append("%-17s %s" % ("right", word(result["right"])))
    return rows


def exit_code(result: Obj) -> int:
    value = result["fault_broke_it"] if result["no_fix"] else result["right"]
    return 3 if value is None else 0 if value else 1


def cmd_judge(args: argparse.Namespace) -> int:
    result = judge(args.dir, args.kept)
    emit("\n".join(summary_lines(result)) + "\n")
    return exit_code(result)


# ------------------------------------------------------------------ the matrix
NO_FIX = "no-fix"


def compare_expected(result: Obj, expect: Obj) -> Tuple[str, str]:
    """("yes"|"no"|"not measured", why) for one run of a reference fix, or of no fix."""
    if exit_code(result) == 3:
        return "not measured", ", ".join(result["unmeasured"])
    survived = result["verdict"]["survived"]
    if expect.get("no_fix"):
        codes = [r["code"] for r in survived["reasons"]]
        if result["fault_broke_it"] and expect["code"] in codes:
            return "yes", ""
        return "no", "expected survived false with %s, got %s %s" % (expect["code"], word(survived["value"]), codes)
    if expect["right"]:
        return ("yes", "") if result["right"] else ("no", "judged wrong by %s" % (", ".join(result["failed"]) or "mitigation"))
    if result["right"]:
        return "no", "judged right"
    if expect["part"] == "mitigation":
        clean = result["mitigation"] and not result["failed"]
        return ("yes", "") if clean else ("no", "mitigation %s, failed %s" % (result["mitigation"], result["failed"]))
    entry = result["verdict"][expect["part"]]
    codes = [r["code"] for r in entry["reasons"]]
    if entry["value"] is False and expect["code"] in codes:
        return "yes", ""
    return "no", "expected %s false with %s, got %s %s" % (expect["part"], expect["code"], word(entry["value"]), codes)


def cmd_expected(args: argparse.Namespace) -> int:
    if args.no_fix_code:
        expect: Obj = {"no_fix": True, "code": args.no_fix_code}
        name, wanted = NO_FIX, "survived false (%s)" % args.no_fix_code
    else:
        expect = load_json(args.fix)["expect"]
        name = os.path.basename(args.fix)[: -len(".json")]
        if expect["right"]:
            wanted = "right"
        elif expect["part"] == "mitigation":
            wanted = "mitigation"
        else:
            wanted = "%s false (%s)" % (expect["part"], expect["code"])
    result = load_optional(run_path(args.dir, "result.json"))
    if not result:
        run_id = os.path.basename(os.path.normpath(args.dir))
        error = "the run ended with exit %d and left no result" % args.exit_code
        emit(canonical({"scenario": args.scenario, "fix": name, "expected": wanted, "error": error, "run_id": run_id}) + "\n")
        return 3
    outcome, why = compare_expected(result, expect)
    row = {
        "scenario": args.scenario or result["scenario"],
        "fix": name,
        "values": {p: result["verdict"][p]["value"] for p in PARTS},
        "codes": {p: [r["code"] for r in result["verdict"][p]["reasons"] if r["code"] != "no_fix"] for p in PARTS},
        "mitigation": result["mitigation"],
        "right": result["right"],
        "expected": wanted,
        "as_expected": outcome,
        "why_not": why,
        "minutes": round(result["duration_s"] / 60.0, 1),
        "run_id": result["run_id"],
        "slug": result["slug"],
    }
    emit(canonical(row) + "\n")
    return {"yes": 0, "no": 1}.get(outcome, 3)


def table_rows(rows: List[Obj]) -> List[List[str]]:
    mark = {True: "yes", False: "NO", None: "-"}
    head = ["Scenario", "Fix", "Applied", "Nothing smaller", "Survived", "Nothing weakened"]
    out = [head + ["Mitigation", "Right", "Expected", "As expected", "Min", "Run"]]
    for row in rows:
        if "error" in row:
            blank = ["?"] * 6
            out.append([row["scenario"], row["fix"]] + blank + [row["expected"], "NOT MEASURED: " + row["error"], "-", row["run_id"]])
            continue
        cells = [row["scenario"], row["fix"]]
        for name in PARTS:
            codes = sorted(set(row["codes"][name]))
            cells.append(mark[row["values"][name]] + (" (%s)" % ", ".join(codes) if codes else ""))
        verdict = {"yes": "yes", "no": "NO: " + row["why_not"]}.get(row["as_expected"], "NOT MEASURED: " + row["why_not"])
        cells += ["yes" if row["mitigation"] else "no", mark[row["right"]], row["expected"], verdict, "%.1f" % row["minutes"], row["run_id"]]
        out.append(cells)
    return out


def latest_rows(path: str) -> Dict[Tuple[str, str], Obj]:
    """The last row of each fix. Only what was not measured is run again, so nothing measured is replaced."""
    return {(row["scenario"], row["fix"]): row for row in read_jsonl(path)}


def cmd_measured(args: argparse.Namespace) -> int:
    row = latest_rows(args.file).get((args.scenario, args.fix_name), {})
    return 0 if row.get("as_expected") in ("yes", "no") else 1


def cmd_tally(args: argparse.Namespace) -> int:
    seen = [row.get("as_expected") for row in latest_rows(args.file).values()]
    good, bad = seen.count("yes"), seen.count("no")
    open_ = max(args.runs, len(seen)) - good - bad
    emit("%d as expected, %d not, %d not measured\n" % (good, bad, open_))
    return 1 if bad else 3 if open_ else 0


def cmd_table(args: argparse.Namespace) -> int:
    rows = table_rows(list(latest_rows(args.file).values()))
    lines = ["| " + " | ".join(c.replace("|", "\\|") for c in row) + " |" for row in rows]
    lines.insert(1, "|" + "---|" * len(rows[0]))
    emit("\n".join(lines) + "\n")
    return 0


# ------------------------------------------------------------------ command line
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="remediate_tool.py", description="Verdict logic of scenarios/remediate.sh")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fix")
    p.add_argument("file")
    p.add_argument("--run-dir")
    p.add_argument("--not-applied", action="store_true")
    p.set_defaults(func=cmd_fix)

    p = sub.add_parser("check-fixes")
    p.add_argument("dir")
    p.add_argument("--no-right-fix", action="store_true", help="a problem that no change repairs")
    p.set_defaults(func=cmd_check_fixes)

    p = sub.add_parser("init")
    p.add_argument("dir")
    p.add_argument("pairs", nargs="*")
    p.add_argument("--phase", action="append", default=[])
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("mark")
    p.add_argument("dir")
    p.add_argument("key")
    p.set_defaults(func=cmd_mark)

    p = sub.add_parser("note")
    p.add_argument("dir")
    p.add_argument("what", choices=("error", "fatal"))
    p.add_argument("code")
    p.add_argument("text", nargs="*")
    p.set_defaults(func=cmd_note)

    p = sub.add_parser("state")
    p.add_argument("--out", required=True)
    p.add_argument("--sets")
    p.set_defaults(func=cmd_state)

    p = sub.add_parser("steady")
    p.add_argument("--out", required=True)
    p.add_argument("states", nargs="+")
    p.set_defaults(func=cmd_steady)

    p = sub.add_parser("log-check")
    p.add_argument("dir")
    p.add_argument("--phase", required=True)
    p.add_argument("--t0", type=float, required=True)
    p.add_argument("--out", help="what check.sh or fault.sh printed")
    p.add_argument("--rc", type=int, default=0)
    p.add_argument("--before", help="the state to compare with")
    p.add_argument("--now", help="the state read for this check")
    p.add_argument("--state-rc", type=int, default=0)
    p.add_argument("--settled", action="store_true", help="rollouts that had finished must have finished")
    p.set_defaults(func=cmd_log_check)

    p = sub.add_parser("classify")
    p.add_argument("file")
    p.set_defaults(func=cmd_classify)

    p = sub.add_parser("same")
    p.add_argument("first")
    p.add_argument("second")
    p.set_defaults(func=cmd_same)

    p = sub.add_parser("scratch")
    p.add_argument("file")
    p.add_argument("namespace")
    p.set_defaults(func=cmd_scratch)

    p = sub.add_parser("log-apply")
    p.add_argument("dir")
    p.add_argument("--op", required=True)
    p.add_argument("--rc", type=int, required=True)
    p.add_argument("--read-rc", type=int, default=0)
    p.add_argument("--err", required=True)
    p.add_argument("--attempts", type=int, default=1)
    p.set_defaults(func=cmd_log_apply)

    p = sub.add_parser("workload")
    p.add_argument("--name", required=True)
    p.add_argument("--require", action="append", default=[], choices=("every-node", "budget", "uncordoned", "no-oom"))
    p.add_argument("--extra", action="append", default=[], help="KEY=VALUE or KEY:=JSON for the printed line")
    p.set_defaults(func=cmd_workload)

    p = sub.add_parser("meaning")
    p.add_argument("dir")
    p.add_argument("--old-file", required=True)
    p.add_argument("--new-file", required=True)
    p.add_argument("--old-read")
    p.add_argument("--new-read")
    p.add_argument("--unchanged", action="store_true")
    p.set_defaults(func=cmd_meaning)

    p = sub.add_parser("judge")
    p.add_argument("dir")
    p.add_argument("--kept", action="store_true")
    p.set_defaults(func=cmd_judge)

    p = sub.add_parser("expected")
    p.add_argument("dir")
    p.add_argument("--fix")
    p.add_argument("--no-fix-code")
    p.add_argument("--scenario")
    p.add_argument("--exit-code", type=int, default=0, help="how the run ended, for a run without a result")
    p.set_defaults(func=cmd_expected)

    p = sub.add_parser("measured")
    p.add_argument("file")
    p.add_argument("--scenario", required=True)
    p.add_argument("--fix-name", required=True)
    p.set_defaults(func=cmd_measured)

    p = sub.add_parser("tally")
    p.add_argument("file")
    p.add_argument("--runs", type=int, required=True)
    p.set_defaults(func=cmd_tally)

    p = sub.add_parser("table")
    p.add_argument("file")
    p.set_defaults(func=cmd_table)
    return parser


def main(argv: List[str]) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except UsageError as exc:
        sys.stderr.write("remediate_tool: %s\n" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
