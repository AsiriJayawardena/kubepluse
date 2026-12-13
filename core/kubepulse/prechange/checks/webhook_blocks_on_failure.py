"""`webhook_blocks_on_failure`: a fail-closed admission webhook on pods or core resources in the
at-risk namespaces has too few Ready backends, or all of them on one node (data-formats §3.2).

Each webhook of every Validating and Mutating webhook configuration is considered when its
`failurePolicy` is `Fail` (the default when unset in `admissionregistration.k8s.io/v1`; `Ignore` in
the removed `v1beta1`). It fires when all three hold:
1. **Intercepts.** A rule covers `CREATE`, `UPDATE` or `*`; its `apiGroups` include `""` or `*`; its
   `resources` are non-empty (pods or any other core resource); and its `scope` is not `Cluster`
   (a Cluster-scoped rule matches no object inside a namespace). The `namespaceSelector` (absent
   means `{}`, every namespace, as the API server defaults it) matches at least one namespace of
   `namespaces_at_risk`, evaluated against the Namespace object's labels plus
   `kubernetes.io/metadata.name: <name>`, which the API server always sets; a Namespace missing from
   the snapshot has only that label. `objectSelector` and `matchConditions` are not evaluated (they
   depend on the object being admitted); they are shown in the evidence.
2. **Backend.** `clientConfig.service` names a Service in the snapshot that has a selector.
   Webhooks that cannot be evaluated get no finding and are listed in `coverage.not_evaluated`:
   `clientConfig.url` (outside the cluster), a Service missing from the snapshot, or a Service
   without a selector (its endpoints are not collected).
3. **Few Ready backends.** The Service selects fewer than `min_ready_backends` (default 2) Pods that
   are Ready, not terminal and not being deleted (no `deletionTimestamp`), or all of them run on one node.

The finding names the configuration, with `field` `webhooks[<name>]`. Severity is `high` when a
Ready backend runs on a control-plane node (draining it takes the webhook down with the control
plane), else the entry's severity.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from typing import Any, Final

from kubepulse.graph.graph import ContextGraph
from kubepulse.graph.model import GraphError, ObjectRef
from kubepulse.graph.selectors import EVERYTHING, LabelSelector, SelectorError, label_selector_from_dict
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.checks.pods import control_plane_nodes, is_deleting, is_ready, is_terminal
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding, NotEvaluated
from kubepulse.prechange.severity import readiness_severity

CONFIDENCE: Final = 0.8
WEBHOOK_GROUP: Final = "admissionregistration.k8s.io"
WEBHOOK_KINDS: Final = frozenset({"ValidatingWebhookConfiguration", "MutatingWebhookConfiguration"})
INTERCEPTED_OPERATIONS: Final = frozenset({"CREATE", "UPDATE", "*"})
CORE_GROUPS: Final = frozenset({"", "*"})
METADATA_NAME_LABEL: Final = "kubernetes.io/metadata.name"
DEFAULT_MIN_READY: Final = 2
DEFAULT_NAMESPACES: Final = ("kube-system",)


def failure_policy(webhook: Mapping[str, Any], api_version: str) -> tuple[str, bool]:
    """(policy, defaulted). Unset is `Fail` in v1 and `Ignore` in v1beta1."""
    raw = webhook.get("failurePolicy")
    if raw is None:
        return ("Ignore" if api_version.endswith("/v1beta1") else "Fail"), True
    return str(raw), False


def _strings(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else []


def intercepting_rules(webhook: Mapping[str, Any]) -> list[str]:
    """Text of the rules that cover CREATE/UPDATE on core-group resources inside namespaces."""
    out = []
    for rule in webhook.get("rules") or []:
        if not isinstance(rule, Mapping):
            continue
        operations, groups = _strings(rule.get("operations")), _strings(rule.get("apiGroups"))
        resources = _strings(rule.get("resources"))
        if rule.get("scope") == "Cluster" or not resources:
            continue
        if INTERCEPTED_OPERATIONS.isdisjoint(operations) or CORE_GROUPS.isdisjoint(groups):
            continue
        out.append(f"{','.join(operations)} {','.join(resources)} in groups [{','.join(groups)}]")
    return out


def namespace_labels(graph: ContextGraph, namespace: str) -> dict[str, str]:
    obj = graph.by_key.get(f"/Namespace//{namespace}")
    labels = ((obj or {}).get("metadata") or {}).get("labels") or {}
    out = {str(k): str(v) for k, v in labels.items()} if isinstance(labels, Mapping) else {}
    out[METADATA_NAME_LABEL] = namespace  # set by the API server on every Namespace
    return out


def _namespace_selector(webhook: Mapping[str, Any]) -> LabelSelector:
    raw = webhook.get("namespaceSelector")
    return EVERYTHING if raw is None else label_selector_from_dict(raw)


def _service_pods(graph: ContextGraph) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for service, pod in graph.backs:
        out[service].append(pod)
    return out


class _Webhooks:
    """The per-run state of the check: graph lookups computed once."""

    def __init__(self, entry: KBEntry, ctx: AnalysisContext) -> None:
        self.entry = entry
        self.graph = ctx.graph
        self.min_ready = int(entry.params.get("min_ready_backends") or DEFAULT_MIN_READY)
        raw_namespaces = entry.params.get("namespaces_at_risk")
        self.namespaces = (
            tuple(str(n) for n in raw_namespaces) if raw_namespaces is not None else DEFAULT_NAMESPACES
        )
        self.labels = {ns: namespace_labels(self.graph, ns) for ns in self.namespaces}
        self.backends = _service_pods(self.graph)
        self.result = CheckResult()

    def evaluate(self, ref: ObjectRef, webhook: Mapping[str, Any]) -> None:
        name = str(webhook.get("name") or "")
        field = f"webhooks[{name}]"
        policy, defaulted = failure_policy(webhook, ref.api_version)
        if policy != "Fail":
            return
        rules = intercepting_rules(webhook)
        if not rules:
            return
        try:
            selector = _namespace_selector(webhook)
        except SelectorError as exc:
            self.result.errors.append(
                GraphError(ref, "unparsed_selector", str(exc), f"{field}.namespaceSelector")
            )
            return
        namespaces = [ns for ns in self.namespaces if selector.matches(self.labels[ns])]
        if not namespaces:
            return
        client = webhook.get("clientConfig") or {}
        service = client.get("service") if isinstance(client, Mapping) else None
        if not isinstance(service, Mapping):
            reason = (
                "clientConfig.url: the backend is outside the cluster"
                if isinstance(client, Mapping) and client.get("url")
                else "no clientConfig.service"
            )
            self.result.not_evaluated.append(NotEvaluated(ref, field, reason))
            return
        service_ns, service_name = str(service.get("namespace") or ""), str(service.get("name") or "")
        service_key = f"/Service/{service_ns}/{service_name}"
        service_obj = self.graph.by_key.get(service_key)
        if service_obj is None:
            reason = f"Service {service_ns}/{service_name} is not in the snapshot"
            self.result.not_evaluated.append(NotEvaluated(ref, field, reason))
            return
        if not (service_obj.get("spec") or {}).get("selector"):
            reason = f"Service {service_ns}/{service_name} has no selector, so its endpoints are unknown"
            self.result.not_evaluated.append(NotEvaluated(ref, field, reason))
            return
        ready: dict[str, str] = {}
        for pod_key in self.backends.get(service_key, []):
            pod = self.graph.by_key[pod_key]
            if is_ready(pod) and not is_terminal(pod) and not is_deleting(pod):
                ready[self.graph.refs[pod_key].name] = str((pod.get("spec") or {}).get("nodeName") or "")
        nodes = sorted({n for n in ready.values() if n})
        if len(ready) >= self.min_ready and len(nodes) != 1:
            return
        if len(ready) < self.min_ready:
            detail = f"{len(ready)} Ready backend(s), fewer than {self.min_ready}"
        else:
            detail = f"all {len(ready)} Ready backends run on {nodes[0]}"
        backends = [f"{pod} on {node or '<unscheduled>'}" for pod, node in sorted(ready.items())]
        if backends:
            detail += f" ({'; '.join(backends)})"
        control_plane = control_plane_nodes(self.graph, nodes)
        self.result.findings.append(
            Finding(
                entry=self.entry,
                ref=ref,
                field=field,
                severity=readiness_severity(self.entry.severity, bool(control_plane)),
                confidence=CONFIDENCE,
                evidence={
                    "webhook": name,
                    "failure_policy": policy,
                    "failure_policy_defaulted": defaulted,
                    "rules": rules,
                    "namespace_selector": selector.text or "{}",
                    "namespaces": namespaces,
                    "object_selector": webhook.get("objectSelector"),
                    "match_conditions": len(webhook.get("matchConditions") or []),
                    "service": f"{service_ns}/{service_name}",
                    "ready_backends": backends,
                    "backend_nodes": nodes,
                    "control_plane_nodes": control_plane,
                    "min_ready_backends": self.min_ready,
                    "detail": f"{name}: {detail}",
                },
                message_values={"node": ", ".join(nodes)},
            )
        )


def check_webhook_blocks_on_failure(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    state = _Webhooks(entry, ctx)
    graph = ctx.graph
    for key, obj in graph.by_key.items():
        ref = graph.refs[key]
        if ref.group != WEBHOOK_GROUP or ref.kind not in WEBHOOK_KINDS:
            continue
        for webhook in obj.get("webhooks") or []:
            if isinstance(webhook, Mapping):
                state.evaluate(ref, webhook)
    return state.result
