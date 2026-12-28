"""A fake API server and clock for the fixer's tests, and a bench that plays core's part.

`FixerServer` adds to `kubefake` what the fixer relies on:
- JSON patches that name a resourceVersion (409 when the object has another one), dry runs, `managedFields`;
- what a typed API does to an object: nulls and empty maps and lists disappear, `1024Mi` becomes `1Gi`;
- admission webhooks, permissions that are taken away, an API server that is away;
- `hooks`, called before and after each request: to lose an answer, to stop the process at that point, or
  to let someone else change an object just then.

Every stored RemediationFix is checked against the CRD's schema, and every request against the rules in
`kubepulse.fixer.api`.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import jsonschema

from kubepulse.fixer.allow import AllowList
from kubepulse.fixer.api import GUARD_CHECK, FixerApi
from kubepulse.fixer.loop import Fixer
from kubepulse.fixer.metrics import FixerMetrics
from kubepulse.fixer.model import format_time, parse_candidates, plan_hash
from kubepulse.remediation.gitops.jsonpatch import PatchError, apply_one, parse_pointer, resolve
from kubepulse.service.discovery import ApiResource
from kubepulse.service.kube import KubeApiError

from conftest import REPO_ROOT
from kubefake import KNOWN_KINDS, LISTWATCH, FakeKubeClient

NAMESPACE = "kubepulse-system"
START = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
SCHEMA = REPO_ROOT / "charts" / "kubepulse" / "schemas" / "remediationfix_v1alpha1.json"
VALIDATOR = jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text("utf-8")))

KNOWN_KINDS.setdefault(("kubepulse.example.io", "RemediationFix"), ("remediationfixes", True))
KNOWN_KINDS.setdefault(("apps", "ReplicaSet"), ("replicasets", True))
SERVED = (
    ApiResource("kubepulse.example.io", "v1alpha1", "remediationfixes", "RemediationFix", True, LISTWATCH),
    ApiResource("apps", "v1", "deployments", "Deployment", True, LISTWATCH),
    ApiResource("apps", "v1", "replicasets", "ReplicaSet", True, LISTWATCH),
    ApiResource("policy", "v1", "poddisruptionbudgets", "PodDisruptionBudget", True, LISTWATCH),
    ApiResource("crd.projectcalico.org", "v1", "bgppeers", "BGPPeer", False, LISTWATCH),
)


class Stopped(BaseException):
    """The fixer's process ends here. No Exception, so nothing in the fixer can catch it."""


class Clock:
    def __init__(self) -> None:
        self.seconds = 0.0

    def monotonic(self) -> float:
        return 5000.0 + self.seconds

    def wall(self) -> datetime:
        return START + timedelta(seconds=self.seconds)


@dataclass(frozen=True)
class Call:
    number: int
    method: str
    path: str
    query: Mapping[str, str]
    body: Any

    @property
    def dry_run(self) -> bool:
        return self.query.get("dryRun") == "All"

    @property
    def status(self) -> bool:
        return self.path.endswith("/status")

    @property
    def write(self) -> bool:
        """A real change of a target."""
        return self.method == "PATCH" and not self.status and not self.dry_run

    @property
    def proof(self) -> bool:
        """The question that only the admission policy `kubepulse-fixer-guard` answers with a no."""
        return self.method == "POST" and self.body["metadata"]["name"] == GUARD_CHECK


Hook = Callable[[Call, str], None]  # the call, and "before" or "after"
Webhook = Callable[[dict[str, Any], bool], None]  # the new object, to change or refuse; and a dry run?


def no(status: int, reason: str, message: str) -> KubeApiError:
    return KubeApiError(status, reason, message=message)


def denied_by(policy: str) -> KubeApiError:
    """What a ValidatingAdmissionPolicy answers, as an API server of version 1.31 words it."""
    text = (
        f'leases.coordination.k8s.io "{GUARD_CHECK}" is forbidden: ValidatingAdmissionPolicy \'{policy}\' '
        f"with binding '{policy}' denied request: KubePulse's fixer may only update what remediation.fix lists."
    )
    return no(422, "Invalid", text)


def _typed(value: Any, key: str = "") -> Any:
    """An object as a typed API stores it."""
    if isinstance(value, dict):
        kept = {k: _typed(v, k) for k, v in value.items()}
        return {k: v for k, v in kept.items() if v not in (None, {}, []) or k == "emptyDir"}
    if isinstance(value, list):
        return [_typed(v) for v in value]
    if key == "memory" and isinstance(value, str) and value.endswith("Mi") and int(value[:-2]) % 1024 == 0:
        return f"{int(value[:-2]) // 1024}Gi"
    return value


def _patched(obj: dict[str, Any], operations: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    out: Any = copy.deepcopy(obj)
    for operation in operations:
        *parent, key = parse_pointer(str(operation["path"]))
        absent = operation["op"] == "test" and operation.get("value") is None
        if not (absent and key not in resolve(out, parent)):
            out = apply_one(out, operation)
    assert isinstance(out, dict)
    return out


class FixerServer(FakeKubeClient):
    def __init__(self, clock: Clock, objects: Iterable[Mapping[str, Any]] = ()) -> None:
        super().__init__(objects, extra_resources=SERVED)
        self.clock = clock
        self.away = False
        self.denied: set[tuple[str, str]] = set()  # (verb, plural)
        self.unknown = ""  # a part of status.applied that this cluster's older CRD does not have...
        self.strict = True  # ... and whether the API server says so, or drops it without a word
        # What the API server says to the proof of the guard. None: there is no policy, and it passes.
        self.guard: KubeApiError | None = denied_by("kubepulse-fixer-guard")
        self.webhooks: list[Webhook] = []
        self.hooks: list[Hook] = []
        self.calls: list[Call] = []
        self.owners: dict[str, dict[tuple[str, ...], tuple[str, str]]] = {}  # uid -> path -> who, when

    # ------------------------------------------------------------ what a test arranges

    def lose(self, wanted: Callable[[Call], bool], when: str, *, times: int = 1) -> None:
        """The connection breaks at the next requests like this: `before` they arrive, or `after`."""
        left = [times]

        def hook(call: Call, now: str) -> None:
            if now == when and left[0] and wanted(call):
                left[0] -= 1
                raise KubeApiError(0, "unreachable (ProtocolError)")

        self.hooks.append(hook)

    def edit(self, plural: str, name: str, *operations: dict[str, Any], by: str = "kubectl") -> None:
        """Another program changes an object."""
        coll = next(c for c in self.collections.values() if c.resource.plural == plural)
        current = next(o for (_, n), o in coll.objects.items() if n == name)
        self._store(current, _typed(_patched(current, operations)), operations, by)

    # ------------------------------------------------------------ the server

    def request(self, method: str, path: str, **options: Any) -> Any:
        assert options.get("retry") is False, "the fixer sends everything once"
        assert options["timeout"] <= 40
        call = Call(len(self.calls), method, path, options.get("query") or {}, options.get("body"))
        self.calls.append(call)
        if self.away:
            raise KubeApiError(0, "unreachable (NewConnectionError)")
        for hook in list(self.hooks):
            hook(call, "before")
        answer = self._answer(call, options)
        for hook in list(self.hooks):
            hook(call, "after")
        return copy.deepcopy(answer)

    def _answer(self, call: Call, options: dict[str, Any]) -> Any:
        if "/namespaces/" in call.path:
            coll, _, name, _ = self._parse(call.path)
            verb = "patch" if call.method == "PATCH" else "list" if name is None else "get"
            if (verb, coll.resource.plural) in self.denied:
                user = f"system:serviceaccount:{NAMESPACE}:kubepulse-fixer"
                text = f'{coll.resource.plural} "{name}" is forbidden: User "{user}" cannot {verb} it'
                raise no(403, "Forbidden", text)
        if call.proof:
            assert call.dry_run, "a Lease nobody needs must never be created"
            assert call.path == f"/apis/coordination.k8s.io/v1/namespaces/{NAMESPACE}/leases"
            if self.guard is not None:
                raise self.guard
            return call.body
        if call.method != "PATCH":
            assert call.method == "GET" or "/leases" in call.path
            return super().request(call.method, call.path, **options)
        assert options["content_type"] == "application/json-patch+json"
        return self._json_patch(call)

    def _json_patch(self, call: Call) -> dict[str, Any]:
        assert call.query["fieldManager"] == "kubepulse-fixer"
        assert call.query["fieldValidation"] == "Strict"
        coll, namespace, name, status = self._parse(call.path)
        plural = coll.resource.plural
        assert status == (plural == "remediationfixes"), "it changes targets, and the status of a fix"
        current = coll.objects.get((namespace or "", name or ""))
        if current is None:
            raise no(404, "NotFound", f'{plural} "{name}" not found')
        operations = json.loads(json.dumps(call.body))
        assert operations[0]["path"] == "/metadata/resourceVersion"
        assert not any(operation["op"] == "test" for operation in operations)
        try:
            new = _patched(current, operations)
        except PatchError as exc:
            raise no(422, "Invalid", f"the server rejected our request due to an error: {exc}") from None
        if new["metadata"]["resourceVersion"] != current["metadata"]["resourceVersion"]:
            text = "the object has been modified; please apply your changes to the latest version"
            raise no(409, "Conflict", f'Operation cannot be fulfilled on {plural} "{name}": {text}')
        if status:
            self.check(new)
            applied = new["status"].get("applied", {})
            if self.unknown in applied and self.strict:
                text = f'strict decoding error: unknown field "status.applied.{self.unknown}"'
                raise no(400, "BadRequest", text)
            applied.pop(self.unknown, None)
            return self.update({**current, "status": new["status"]})
        new = _typed(new)
        for webhook in self.webhooks:
            webhook(new, call.dry_run)
        return new if call.dry_run else self._store(current, new, operations[1:], "kubepulse-fixer")

    @staticmethod
    def check(fix: Mapping[str, Any]) -> None:
        """What the CRD's schema says about a RemediationFix."""
        errors = [e.message for e in VALIDATOR.iter_errors({**fix, "metadata": {"name": "fx-1"}})]
        assert not errors, errors

    def _store(
        self, current: dict[str, Any], new: dict[str, Any], operations: Iterable[Mapping[str, Any]], by: str
    ) -> dict[str, Any]:
        if new == current:
            return current
        owned = self.owners.setdefault(new["metadata"]["uid"], {})
        for operation in operations:
            path = tuple(parse_pointer(operation["path"]))
            for below in [p for p in owned if p[: len(path)] == path]:
                del owned[below]
            if operation["op"] in ("add", "replace"):
                owned[path] = (by, format_time(self.clock.wall()))
        new["metadata"]["managedFields"] = self._managed_fields(new, owned)
        new["metadata"]["generation"] = new["metadata"].get("generation", 1) + 1
        return self.update(new)

    @staticmethod
    def _managed_fields(obj: Any, owned: Mapping[tuple[str, ...], tuple[str, str]]) -> list[dict[str, Any]]:
        entries: dict[str, dict[str, Any]] = {}
        for path, (manager, at) in owned.items():
            entry = entries.setdefault(manager, {"manager": manager, "time": at, "fieldsV1": {}})
            entry["time"] = max(entry["time"], at)
            tree, node = entry["fieldsV1"], obj
            for part in path:
                if isinstance(node, list):
                    node = node[int(part)] if part.isdigit() and int(part) < len(node) else None
                    if not isinstance(node, dict) or "name" not in node:
                        break
                    key = "k:" + json.dumps({"name": node["name"]})
                else:
                    node = node.get(part) if isinstance(node, dict) else None
                    key = f"f:{part}"
                tree = tree.setdefault(key, {})
        return list(entries.values())


# ---------------------------------------------------------------- objects


PASSWORD = "swordfish-41"  # noqa: S105 - in the pod template, so it must never show up anywhere else


def deployment(name: str = "web", image: str = "web:2", *, password: str = PASSWORD) -> dict[str, Any]:
    container = {
        "name": "web",
        "image": image,
        "env": [{"name": "DB_PASSWORD", "value": password}],
        "resources": {"limits": {"memory": "64Mi"}},
    }
    template = {"metadata": {"labels": {"app": name}}, "spec": {"containers": [container]}}
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": "shop", "uid": f"uid-{name}", "generation": 1},
        "spec": {"replicas": 3, "template": template},
    }


def replica_set(name: str, image: str, *, of: str = "web", password: str = PASSWORD) -> dict[str, Any]:
    template = deployment(of, image, password=password)["spec"]["template"]
    template["metadata"]["labels"]["pod-template-hash"] = name.rpartition("-")[2]
    owner = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "name": of,
        "uid": f"uid-{of}",
        "controller": True,
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "metadata": {"name": name, "namespace": "shop", "uid": f"uid-{name}", "ownerReferences": [owner]},
        "spec": {"replicas": 0, "template": template},
    }


IMAGE = "/spec/template/spec/containers/0/image"


def op(name: str, path: str, *value: Any) -> dict[str, Any]:
    return {"op": name, "path": path, **({"value": value[0]} if value else {})}


def candidate(
    *operations: dict[str, Any],
    cid: str = "A1",
    of: str = "web",
    hold: int = 60,
    wait: int = 600,
    **more: Any,
) -> dict[str, Any]:
    """The change of an image, unless other operations are given."""
    changes = operations or (op("test", IMAGE, "web:2"), op("replace", IMAGE, "web:1"))
    target = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": of}
    return {
        "id": cid,
        "action": "rollback_change",
        "target": {**target, "uid": f"uid-{of}"},
        "operations": list(changes),
        "holdSeconds": hold,
        "waitSeconds": wait,
        **more,
    }


def previous_revision(cid: str = "A1") -> dict[str, Any]:
    """Back from ReplicaSet web-bbb to web-aaa."""
    out = candidate(cid=cid, action="previous_revision")
    del out["operations"]
    replaces = {"replicaSet": "web-bbb", "uid": "uid-web-bbb"}
    out["previousRevision"] = {"replicaSet": "web-aaa", "uid": "uid-web-aaa", "replaces": replaces}
    return out


# ---------------------------------------------------------------- the bench


@dataclass
class Bench:
    """A cluster with some objects, one fixer, and what core and a person would do."""

    objects: list[dict[str, Any]] = field(default_factory=lambda: [deployment()])
    namespaces: tuple[str, ...] = ("shop",)
    allow: tuple[str, ...] = ()
    max_per_hour: int = 4

    def __post_init__(self) -> None:
        self.clock = Clock()
        self.server = FixerServer(self.clock, self.objects)
        self.metrics = FixerMetrics()
        self.leads = True
        self.core: Callable[[], None] = lambda: None  # called before each round
        self.fixer = self.another_fixer()

    def another_fixer(self, may_write: Callable[[], bool] | None = None) -> Fixer:
        allowed = AllowList.from_flags(
            self.namespaces, self.allow, own_namespace=NAMESPACE, max_per_hour=self.max_per_hour
        )
        api = FixerApi(self.server, NAMESPACE, may_write=may_write or (lambda: self.leads))
        return Fixer(api, allowed, self.metrics, wall=self.clock.wall, monotonic=self.clock.monotonic)

    def restart(self, after: float = 3) -> Bench:
        """The pod is gone, and a new one starts some seconds later."""
        self.clock.seconds += after
        self.fixer = self.another_fixer()
        return self

    def run(self, seconds: float) -> Bench:
        """Rounds of the fixer for some seconds. When a hook stops the process, a new pod takes over."""
        end = self.clock.seconds + seconds
        while self.clock.seconds < end:
            self.core()
            try:
                self.clock.seconds += max(0.1, self.fixer.round())
            except Stopped:
                self.restart()
        return self

    # ------------------------------------------------------------ core and the person

    def plan(self, *candidates: dict[str, Any], name: str = "fx-1", expires_in: float = 1800) -> Bench:
        plan = list(candidates) or [candidate()]
        now = self.clock.wall()
        spec = {
            "trigger": {"type": "finding", "id": "f_1"},
            "planHash": plan_hash(parse_candidates(plan)),
            "expiresAt": format_time(now + timedelta(seconds=expires_in)),
            "candidates": plan,
            "withdrawn": False,
        }
        metadata = {"name": name, "namespace": NAMESPACE, "creationTimestamp": format_time(now)}
        kind = {"apiVersion": "kubepulse.example.io/v1alpha1", "kind": "RemediationFix"}
        self.server.check({**kind, "spec": spec})
        stored = copy.deepcopy(spec)
        for operation in [o for c in stored["candidates"] for o in c.get("operations", ())]:
            if operation.get("value", "") is None:
                del operation["value"]  # the API server drops a null in a field that is not nullable
        self.server.add({**kind, "metadata": metadata, "spec": stored})
        return self

    def tell(self, name: str = "fx-1", **spec: Any) -> Bench:
        """Core changes a part of the spec."""
        fix = self.fix(name)
        fix["spec"] |= spec
        self.server.check(fix)
        self.server.update(fix)
        return self

    def approve(self, name: str = "fx-1", cid: str = "A1", *, age: float = 0, plan: str = "") -> Bench:
        at = format_time(self.clock.wall() - timedelta(seconds=age))
        plan = plan or self.fix(name)["spec"]["planHash"]
        return self.tell(name, approval={"candidateId": cid, "planHash": plan, "at": at, "by": "token"})

    def judge(self, result: str, name: str = "fx-1") -> Bench:
        return self.tell(name, verdict={"result": result, "at": format_time(self.clock.wall())})

    def ask_undo(self, count: int = 1, name: str = "fx-1") -> Bench:
        at = format_time(self.clock.wall())
        return self.tell(name, undoRequest={"at": at, "by": "token", "count": count})

    # ------------------------------------------------------------ what a test looks at

    def fix(self, name: str = "fx-1") -> dict[str, Any]:
        found = self.server.get_object("kubepulse.example.io", "remediationfixes", name, NAMESPACE)
        assert found is not None
        return found

    def status(self, name: str = "fx-1") -> dict[str, Any]:
        return self.fix(name).get("status") or {}

    def phase(self, name: str = "fx-1") -> str:
        return str(self.status(name).get("phase"))

    def message(self, name: str = "fx-1") -> str:
        return str(self.status(name).get("message"))

    def target(self, name: str = "web") -> dict[str, Any]:
        found = self.server.get_object("apps", "deployments", name, "shop")
        assert found is not None
        return found

    def image(self, name: str = "web") -> str:
        return str(resolve(self.target(name), parse_pointer(IMAGE)))

    def writes(self) -> list[Call]:
        """The changes and undos that were sent, without dry runs."""
        return [call for call in self.server.calls if call.write]

    def metric(self, name: str, **labels: str) -> float:
        return self.metrics.registry.get_sample_value(name, labels) or 0.0
