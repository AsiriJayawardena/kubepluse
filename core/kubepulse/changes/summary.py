"""One-line summaries of an update (data-formats §8 `summary`), one small rule per field family.

Each rule reads the two comparable forms (`diff.comparable`) and returns its lines, plus the field
patterns it explains. Changed fields that no rule explains fall back to one line that lists their
paths. Rules never print a hidden value (env values, ConfigMap data outside the allowlist,
annotation values, sensitive flags): they name the key and say that it changed.

Families: container images (and containers added or removed), replicas, resources, env names,
probes, node selectors, affinity and tolerations, labels, annotations, ConfigMap keys, Service
selectors, ports and type, webhook `failurePolicy`, PDB budgets, and node taints, cordons and
kubelet versions.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.changes.diff import MISSING, FieldPath, lookup, render_field
from kubepulse.changes.hidden import Hidden

ARROW: Final = "→"
FALLBACK_FIELDS: Final = 5
CONTAINER_LISTS: Final = (
    ("initContainers", "init container"),
    ("containers", "container"),
    ("ephemeralContainers", "ephemeral container"),
)
PROBES: Final = ("livenessProbe", "readinessProbe", "startupProbe")
WORKLOAD_POD_SPECS: Final[dict[tuple[str, str], tuple[str, ...]]] = {
    ("", "Pod"): ("spec",),
    ("", "ReplicationController"): ("spec", "template", "spec"),
    ("apps", "Deployment"): ("spec", "template", "spec"),
    ("apps", "StatefulSet"): ("spec", "template", "spec"),
    ("apps", "DaemonSet"): ("spec", "template", "spec"),
    ("apps", "ReplicaSet"): ("spec", "template", "spec"),
    ("batch", "Job"): ("spec", "template", "spec"),
    ("batch", "CronJob"): ("spec", "jobTemplate", "spec", "template", "spec"),
}
TEMPLATE_POD_SPEC: Final = ("spec", "template", "spec")
WEBHOOK_KINDS: Final = frozenset({"ValidatingWebhookConfiguration", "MutatingWebhookConfiguration"})


@dataclass(frozen=True)
class Context:
    group: str
    kind: str
    old: Mapping[str, Any]
    new: Mapping[str, Any]
    fields: Sequence[FieldPath]


def _get(obj: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(obj, Mapping) or key not in obj:
            return MISSING
        obj = obj[key]
    return obj


def _text(value: Any) -> str:
    if value is MISSING or value is None:
        return "unset"
    if isinstance(value, Hidden):
        return "<hidden>"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _by_name(items: Any) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, Mapping) and isinstance(item.get("name"), str):
            out.setdefault(item["name"], item)
    return out


def pod_spec_path(group: str, kind: str, obj: Mapping[str, Any]) -> tuple[str, ...] | None:
    """Where the pod spec lives: known workloads, or any object with `spec.template.spec.containers`."""
    known = WORKLOAD_POD_SPECS.get((group, kind))
    if known is not None:
        return known
    if isinstance(_get(obj, *TEMPLATE_POD_SPEC, "containers"), list):
        return TEMPLATE_POD_SPEC
    return None


def _prefix(path: tuple[str, ...]) -> str:
    return re.escape(".".join(path))


def _map_changes(old: Any, new: Any) -> list[str]:
    """`+k=v`, `-k`, `k: a → b` for two flat maps (missing = empty)."""
    old = old if isinstance(old, Mapping) else {}
    new = new if isinstance(new, Mapping) else {}
    parts = []
    for key in sorted(set(old) | set(new), key=str):
        if key not in old:
            parts.append(f"+{key}={_text(new[key])}")
        elif key not in new:
            parts.append(f"-{key}")
        elif old[key] != new[key]:
            parts.append(f"{key}: {_text(old[key])} {ARROW} {_text(new[key])}")
    return parts


def _render_map(value: Any) -> str:
    if not isinstance(value, Mapping) or not value:
        return "none"
    return ",".join(f"{k}={_text(v)}" for k, v in sorted(value.items(), key=lambda kv: str(kv[0])))


# ---------------------------------------------------------------- rules


@dataclass(frozen=True)
class Rule:
    name: str
    lines: Callable[[Context], list[str]]
    explains: Callable[[Context], list[re.Pattern[str]]]


def _pod_specs(ctx: Context) -> tuple[Any, Any, tuple[str, ...]] | None:
    path = pod_spec_path(ctx.group, ctx.kind, ctx.new) or pod_spec_path(ctx.group, ctx.kind, ctx.old)
    if path is None:
        return None
    return _get(ctx.old, *path), _get(ctx.new, *path), path


def _containers(ctx: Context) -> list[str]:
    specs = _pod_specs(ctx)
    if specs is None:
        return []
    old_spec, new_spec, _ = specs
    lines: list[str] = []
    for list_name, label in CONTAINER_LISTS:
        old_c, new_c = _by_name(_get(old_spec, list_name)), _by_name(_get(new_spec, list_name))
        for name in [*new_c, *(n for n in old_c if n not in new_c)]:
            before, after = old_c.get(name), new_c.get(name)
            if after is None:
                lines.append(f"{label} {name} removed")
            elif before is None:
                image = after.get("image")
                lines.append(
                    f"{label} {name} added" + (f" (image {image})" if isinstance(image, str) else "")
                )
            elif before.get("image") != after.get("image"):
                lines.append(
                    f"image {name}: {_text(before.get('image'))} {ARROW} {_text(after.get('image'))}"
                )
    return lines


def _container_pairs(ctx: Context) -> list[tuple[str, Mapping[str, Any], Mapping[str, Any]]]:
    specs = _pod_specs(ctx)
    if specs is None:
        return []
    old_spec, new_spec, _ = specs
    pairs: list[tuple[str, Mapping[str, Any], Mapping[str, Any]]] = []
    for list_name, _label in CONTAINER_LISTS:
        old_c, new_c = _by_name(_get(old_spec, list_name)), _by_name(_get(new_spec, list_name))
        pairs.extend((name, old_c[name], new_c[name]) for name in new_c if name in old_c)
    return pairs


def _resources(ctx: Context) -> list[str]:
    lines = []
    for name, before, after in _container_pairs(ctx):
        for section in ("requests", "limits"):
            old_r = _get(before, "resources", section)
            new_r = _get(after, "resources", section)
            old_map = old_r if isinstance(old_r, Mapping) else {}
            new_map = new_r if isinstance(new_r, Mapping) else {}
            for res in sorted(set(old_map) | set(new_map), key=str):
                if old_map.get(res) != new_map.get(res):
                    lines.append(
                        f"resources {name}: {section}.{res} {_text(old_map.get(res))} {ARROW} "
                        f"{_text(new_map.get(res))}"
                    )
    return lines


def _env(ctx: Context) -> list[str]:
    lines = []
    for name, before, after in _container_pairs(ctx):
        old_env, new_env = _by_name(before.get("env")), _by_name(after.get("env"))
        parts = [f"+{n}" for n in new_env if n not in old_env]
        parts += [f"-{n}" for n in old_env if n not in new_env]
        parts += [f"~{n}" for n in new_env if n in old_env and old_env[n] != new_env[n]]
        if parts:
            lines.append(f"env {name}: {', '.join(parts)}")
        if before.get("envFrom") != after.get("envFrom"):
            lines.append(f"envFrom {name} changed")
    return lines


def _probes(ctx: Context) -> list[str]:
    lines = []
    for name, before, after in _container_pairs(ctx):
        for probe in PROBES:
            old_p, new_p = before.get(probe), after.get(probe)
            if old_p == new_p:
                continue
            state = "added" if old_p is None else "removed" if new_p is None else "changed"
            lines.append(f"{probe} {name} {state}")
    return lines


def _toleration(t: Any) -> str:
    if not isinstance(t, Mapping):
        return str(t)
    key = t.get("key") or "*"
    value = f"={t['value']}" if t.get("value") else ""
    effect = f":{t['effect']}" if t.get("effect") else ""
    return f"{key}{value}{effect}"


def _scheduling(ctx: Context) -> list[str]:
    specs = _pod_specs(ctx)
    if specs is None:
        return []
    old_spec, new_spec, _ = specs
    lines = []
    parts = _map_changes(_get(old_spec, "nodeSelector"), _get(new_spec, "nodeSelector"))
    if parts:
        lines.append(f"nodeSelector: {', '.join(parts)}")
    old_aff, new_aff = _get(old_spec, "affinity"), _get(new_spec, "affinity")
    if old_aff != new_aff:
        lines.append(
            "affinity " + ("added" if old_aff is MISSING else "removed" if new_aff is MISSING else "changed")
        )
    old_tol, new_tol = _get(old_spec, "tolerations"), _get(new_spec, "tolerations")
    if old_tol != new_tol:
        before = [_toleration(t) for t in old_tol] if isinstance(old_tol, list) else []
        after = [_toleration(t) for t in new_tol] if isinstance(new_tol, list) else []
        parts = [f"+{t}" for t in after if t not in before] + [f"-{t}" for t in before if t not in after]
        lines.append(f"tolerations: {', '.join(parts)}" if parts else "tolerations changed")
    return lines


def _replicas(ctx: Context) -> list[str]:
    old_r, new_r = _get(ctx.old, "spec", "replicas"), _get(ctx.new, "spec", "replicas")
    return [f"replicas {_text(old_r)} {ARROW} {_text(new_r)}"] if old_r != new_r else []


def _labels(ctx: Context) -> list[str]:
    old_l = _get(ctx.old, "metadata", "labels")
    new_l = _get(ctx.new, "metadata", "labels")
    old_l = old_l if isinstance(old_l, Mapping) else {}
    new_l = new_l if isinstance(new_l, Mapping) else {}
    lines = []
    for key in sorted(set(old_l) | set(new_l), key=str):
        if key not in old_l:
            lines.append(f"label {key}={_text(new_l[key])} added")
        elif key not in new_l:
            lines.append(f"label {key} removed")
        elif old_l[key] != new_l[key]:
            lines.append(f"label {key}: {_text(old_l[key])} {ARROW} {_text(new_l[key])}")
    return lines


def _annotation_fields(ctx: Context) -> list[tuple[str, str, FieldPath]]:
    """(prefix, annotation key, field) for every changed annotation, at any depth."""
    out = []
    for path in ctx.fields:
        if len(path) >= 3 and path[-3] == ("key", "metadata") and path[-2] == ("key", "annotations"):
            prefix = render_field(path[:-3])
            out.append((prefix, str(path[-1][1]), path))
    return out


def _annotations(ctx: Context) -> list[str]:
    lines = []
    for prefix, key, path in _annotation_fields(ctx):
        before, after = lookup(ctx.old, path), lookup(ctx.new, path)
        state = "added" if before is MISSING else "removed" if after is MISSING else "changed"
        where = "" if not prefix else "template " if prefix.endswith("template") else f"{prefix} "
        lines.append(f"{where}annotation {key} {state}")
    return lines


def _configmap(ctx: Context) -> list[str]:
    if (ctx.group, ctx.kind) != ("", "ConfigMap"):
        return []
    parts = []
    for path in ctx.fields:
        if len(path) == 2 and path[0] in (("key", "data"), ("key", "binaryData")):
            key = str(path[1][1])
            before, after = lookup(ctx.old, path), lookup(ctx.new, path)
            parts.append(("+" if before is MISSING else "-" if after is MISSING else "~") + key)
    return [f"configmap keys: {', '.join(parts)}"] if parts else []


def _port(p: Any) -> str:
    if not isinstance(p, Mapping):
        return str(p)
    text = f"{p.get('port')}/{p.get('protocol') or 'TCP'}"
    if p.get("targetPort") is not None and p.get("targetPort") != p.get("port"):
        text += f"->{p.get('targetPort')}"
    return f"{p['name']} {text}" if p.get("name") else text


def _service(ctx: Context) -> list[str]:
    if (ctx.group, ctx.kind) != ("", "Service"):
        return []
    lines = []
    old_sel, new_sel = _get(ctx.old, "spec", "selector"), _get(ctx.new, "spec", "selector")
    if old_sel != new_sel:
        lines.append(f"selector: {_render_map(old_sel)} {ARROW} {_render_map(new_sel)}")
    old_p, new_p = _get(ctx.old, "spec", "ports"), _get(ctx.new, "spec", "ports")
    if old_p != new_p:
        before = ", ".join(_port(p) for p in old_p) if isinstance(old_p, list) and old_p else "none"
        after = ", ".join(_port(p) for p in new_p) if isinstance(new_p, list) and new_p else "none"
        lines.append(f"ports: {before} {ARROW} {after}")
    old_t, new_t = _get(ctx.old, "spec", "type"), _get(ctx.new, "spec", "type")
    if old_t != new_t:
        lines.append(f"type {_text(old_t)} {ARROW} {_text(new_t)}")
    return lines


def _webhooks(ctx: Context) -> list[str]:
    if ctx.group != "admissionregistration.k8s.io" or ctx.kind not in WEBHOOK_KINDS:
        return []
    old_w, new_w = _by_name(_get(ctx.old, "webhooks")), _by_name(_get(ctx.new, "webhooks"))
    lines = []
    for name in [*new_w, *(n for n in old_w if n not in new_w)]:
        before, after = old_w.get(name), new_w.get(name)
        if before is None:
            lines.append(
                f"webhook {name} added (failurePolicy {_text(after.get('failurePolicy') if after else None)})"
            )
        elif after is None:
            lines.append(f"webhook {name} removed")
        elif before.get("failurePolicy") != after.get("failurePolicy"):
            lines.append(
                f"webhook {name} failurePolicy {_text(before.get('failurePolicy'))} {ARROW} "
                f"{_text(after.get('failurePolicy'))}"
            )
    return lines


def _pdb(ctx: Context) -> list[str]:
    if (ctx.group, ctx.kind) != ("policy", "PodDisruptionBudget"):
        return []
    lines = []
    for budget in ("minAvailable", "maxUnavailable"):
        before, after = _get(ctx.old, "spec", budget), _get(ctx.new, "spec", budget)
        if before != after:
            lines.append(f"{budget} {_text(before)} {ARROW} {_text(after)}")
    return lines


def _taint(t: Any) -> str:
    if not isinstance(t, Mapping):
        return str(t)
    value = f"={t['value']}" if t.get("value") else ""
    return f"{t.get('key')}{value}:{t.get('effect')}"


def _node(ctx: Context) -> list[str]:
    if (ctx.group, ctx.kind) != ("", "Node"):
        return []
    lines = []
    old_u = bool(_get(ctx.old, "spec", "unschedulable") is True)
    new_u = bool(_get(ctx.new, "spec", "unschedulable") is True)
    if old_u != new_u:
        lines.append("cordoned" if new_u else "uncordoned")
    old_t, new_t = _get(ctx.old, "spec", "taints"), _get(ctx.new, "spec", "taints")
    before = [_taint(t) for t in old_t] if isinstance(old_t, list) else []
    after = [_taint(t) for t in new_t] if isinstance(new_t, list) else []
    lines += [f"taint +{t}" for t in after if t not in before]
    lines += [f"taint -{t}" for t in before if t not in after]
    old_v = _get(ctx.old, "status", "nodeInfo", "kubeletVersion")
    new_v = _get(ctx.new, "status", "nodeInfo", "kubeletVersion")
    if old_v != new_v:
        lines.append(f"kubelet {_text(old_v)} {ARROW} {_text(new_v)}")
    return lines


# ---------------------------------------------------------------- explained fields


def _containers_explain(ctx: Context) -> list[re.Pattern[str]]:
    specs = _pod_specs(ctx)
    if specs is None:
        return []
    base = rf"^{_prefix(specs[2])}\.(initContainers|containers|ephemeralContainers)\[[^\]]+\]"
    return [re.compile(base + r"$"), re.compile(base + r"\.image$")]


def _container_field(*names: str) -> Callable[[Context], list[re.Pattern[str]]]:
    def explain(ctx: Context) -> list[re.Pattern[str]]:
        specs = _pod_specs(ctx)
        if specs is None:
            return []
        alternatives = "|".join(re.escape(n) for n in names)
        return [
            re.compile(
                rf"^{_prefix(specs[2])}\.(initContainers|containers|ephemeralContainers)\[[^\]]+\]"
                rf"\.({alternatives})([.\[]|$)"
            )
        ]

    return explain


def _scheduling_explain(ctx: Context) -> list[re.Pattern[str]]:
    specs = _pod_specs(ctx)
    if specs is None:
        return []
    return [re.compile(rf"^{_prefix(specs[2])}\.(nodeSelector|affinity|tolerations)([.\[]|$)")]


def _static(*patterns: str) -> Callable[[Context], list[re.Pattern[str]]]:
    compiled = [re.compile(p) for p in patterns]
    return lambda ctx: compiled


RULES: Final[tuple[Rule, ...]] = (
    Rule("containers", _containers, _containers_explain),
    Rule("resources", _resources, _container_field("resources")),
    Rule("env", _env, _container_field("env", "envFrom")),
    Rule("probes", _probes, _container_field(*PROBES)),
    Rule("scheduling", _scheduling, _scheduling_explain),
    Rule("replicas", _replicas, _static(r"^spec\.replicas$")),
    Rule("labels", _labels, _static(r"^metadata\.labels([.\[]|$)")),
    Rule("annotations", _annotations, _static(r"(^|\.)metadata\.annotations([.\[]|$)")),
    Rule("configmap", _configmap, _static(r"^(data|binaryData)([.\[]|$)")),
    Rule("service", _service, _static(r"^spec\.(selector|ports|type)([.\[]|$)")),
    Rule("webhooks", _webhooks, _static(r"^webhooks\[[^\]]+\](\.failurePolicy)?$")),
    Rule("pdb", _pdb, _static(r"^spec\.(minAvailable|maxUnavailable)$")),
    Rule(
        "node",
        _node,
        _static(r"^spec\.unschedulable$", r"^spec\.taints([.\[]|$)", r"^status\.nodeInfo\.kubeletVersion$"),
    ),
)


def summarize(
    group: str, kind: str, old: Mapping[str, Any], new: Mapping[str, Any], fields: Sequence[FieldPath]
) -> list[str]:
    """Summary lines for an update, in rule order, then one fallback line for unexplained fields."""
    ctx = Context(group, kind, old, new, fields)
    lines: list[str] = []
    patterns: list[re.Pattern[str]] = []
    for rule in RULES:
        found = rule.lines(ctx)
        if found:
            lines.extend(found)
            patterns.extend(rule.explains(ctx))
    rendered = [render_field(f) for f in fields]
    unexplained = [f for f in rendered if not any(p.search(f) for p in patterns)]
    if unexplained:
        shown = ", ".join(unexplained[:FALLBACK_FIELDS])
        more = len(unexplained) - FALLBACK_FIELDS
        lines.append(f"changed: {shown}" + (f" (+{more} more)" if more > 0 else ""))
    return lines
