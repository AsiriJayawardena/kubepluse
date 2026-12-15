#!/usr/bin/env python3
"""Offline checks for charts/kubepulse, called by hack/check-chart.sh. Needs PyYAML.

    chart_checks.py rbac RENDERED.yaml...            rendered RBAC: no Secrets, no wildcards, no escalation
    chart_checks.py workloads RENDERED.yaml...       rendered pod security: no privileged, no added capabilities,
                                                     read-only root, read-only hostPaths, no runtime sockets
    chart_checks.py values-spec CONFIG.md VALUES    values.yaml mirrors every key and default in config.md
    chart_checks.py schema-coverage SCHEMA VALUES    every values key is in the schema; every schema
                                                     object sets additionalProperties: false
    chart_checks.py config-contract RENDERED VALUES  the core ConfigMap's config.yaml equals the values

Each command prints one line per problem and exits 1 if there is any.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - environment check
    sys.exit("chart_checks: PyYAML is required (pip install pyyaml==6.0.3)")

# RBAC rules that would break the security model (security-privacy skill, AGENTS.md rules 13 and 17).
FORBIDDEN_RESOURCES = {
    "secrets": "KubePulse never reads Secrets",
    "pods/exec": "no exec into pods",
    "pods/attach": "no attach to pods",
    "pods/portforward": "no port-forward into pods",
    "nodes/proxy": "nodes/proxy reaches every kubelet API, including exec",
    "serviceaccounts/token": "no minting of tokens",
    "certificatesigningrequests/approval": "no certificate approval",
}
FORBIDDEN_VERBS = {"escalate", "bind", "impersonate", "deletecollection"}
BUILTIN_ROLES = {"cluster-admin", "admin", "edit", "view"}
# Free-form maps in values.schema.json whose keys are validated elsewhere (core).
FREE_FORM_SCHEMA_PATHS = {"definitions.detector.properties.params"}
PLACEHOLDER = re.compile(r"<[^>]+>")
# Top-level values that are chart-only: documented in config.md under "Chart-only values" and
# omitted from core's ConfigMap.
CHART_ONLY_KEYS = {"images", "hostPaths"}


def load_docs(path: str) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as fh:
        return [d for d in yaml.safe_load_all(fh) if isinstance(d, dict)]


def load_yaml(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def ident(doc: dict[str, Any]) -> str:
    meta = doc.get("metadata") or {}
    ns = meta.get("namespace")
    return f"{doc.get('kind')}/{ns + '/' if ns else ''}{meta.get('name')}"


# --------------------------------------------------------------------------- rbac
def check_rbac(paths: list[str]) -> list[str]:
    problems: list[str] = []
    roles_checked = 0
    for path in paths:
        docs = load_docs(path)
        defined = {
            (d["kind"], (d.get("metadata") or {}).get("name")) for d in docs if d.get("kind") in ("Role", "ClusterRole")
        }
        for doc in docs:
            kind = doc.get("kind")
            where = f"{Path(path).name}: {ident(doc)}"
            if kind == "Secret":
                problems.append(f"{where}: the chart must not render Secrets")
            if kind in ("Role", "ClusterRole"):
                roles_checked += 1
                if doc.get("aggregationRule"):
                    problems.append(f"{where}: aggregationRule can pull in arbitrary permissions")
                for i, rule in enumerate(doc.get("rules") or []):
                    rwhere = f"{where} rules[{i}]"
                    for field in ("apiGroups", "resources", "verbs", "resourceNames", "nonResourceURLs"):
                        values = rule.get(field) or []
                        if any("*" in str(v) for v in values):
                            problems.append(f"{rwhere}: wildcard in {field}: {values}")
                    if rule.get("nonResourceURLs"):
                        problems.append(f"{rwhere}: nonResourceURLs are not needed")
                    for res in rule.get("resources") or []:
                        base = str(res).lower()
                        for bad, why in FORBIDDEN_RESOURCES.items():
                            if base == bad or base.startswith(bad + "/") or (bad == "secrets" and "secret" in base):
                                problems.append(f"{rwhere}: resource {res!r} is forbidden ({why})")
                    for verb in rule.get("verbs") or []:
                        if verb in FORBIDDEN_VERBS:
                            problems.append(f"{rwhere}: verb {verb!r} is forbidden")
                    if not rule.get("verbs"):
                        problems.append(f"{rwhere}: rule without verbs")
            if kind in ("RoleBinding", "ClusterRoleBinding"):
                ref = doc.get("roleRef") or {}
                if ref.get("name") in BUILTIN_ROLES:
                    problems.append(f"{where}: binds built-in role {ref.get('name')!r}; enumerate rules instead")
                elif (ref.get("kind"), ref.get("name")) not in defined:
                    target = f"{ref.get('kind')}/{ref.get('name')}"
                    problems.append(f"{where}: roleRef {target} is not rendered by the chart")
    if roles_checked == 0:
        problems.append("no Role or ClusterRole found in the rendered output (wrong input?)")
    else:
        print(f"chart_checks: rbac: {roles_checked} role(s) in {len(paths)} render(s) checked")
    return problems


# --------------------------------------------------------------------------- values vs spec
def spec_values(config_md: str) -> Any:
    text = Path(config_md).read_text(encoding="utf-8")
    match = re.search(r"```yaml\n(.*?)\n```", text, re.S)
    if not match:
        raise SystemExit(f"chart_checks: no yaml block in {config_md}")
    return yaml.safe_load(match.group(1))


def walk_compare(spec: Any, values: Any, path: str, problems: list[str]) -> None:
    if isinstance(spec, dict):
        if not isinstance(values, dict):
            problems.append(f"{path or '<root>'}: spec has a map, values.yaml has {type(values).__name__}")
            return
        for key in spec:
            if key not in values:
                problems.append(f"{path}{key}: in docs/specs/config.md but missing from values.yaml")
        for key in values:
            if key not in spec:
                problems.append(f"{path}{key}: in values.yaml but not in docs/specs/config.md (spec first)")
        for key in spec:
            if key in values:
                walk_compare(spec[key], values[key], f"{path}{key}.", problems)
        return
    if isinstance(spec, list):
        if not isinstance(values, list) or len(spec) != len(values):
            problems.append(f"{path.rstrip('.')}: default differs: spec {spec!r}, values {values!r}")
            return
        for i, (s, v) in enumerate(zip(spec, values, strict=True)):
            walk_compare(s, v, f"{path.rstrip('.')}[{i}].", problems)
        return
    if isinstance(spec, str) and PLACEHOLDER.search(spec):
        return  # a placeholder in the spec (<org>, <pinned>, <tag>); the chart picks the concrete value
    if spec != values or type(spec) is not type(values):
        problems.append(f"{path.rstrip('.')}: default differs: spec {spec!r}, values {values!r}")


def check_values_spec(config_md: str, values_path: str) -> list[str]:
    problems: list[str] = []
    values = {k: v for k, v in load_yaml(values_path).items() if k not in CHART_ONLY_KEYS}
    walk_compare(spec_values(config_md), values, "", problems)
    if not problems:
        print("chart_checks: values-spec: values.yaml mirrors every key and default in config.md")
    return problems


# --------------------------------------------------------------------------- schema coverage
def resolve(schema: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    while isinstance(node, dict) and "$ref" in node:
        ref = node["$ref"]
        if not ref.startswith("#/"):
            raise SystemExit(f"chart_checks: external $ref not supported: {ref}")
        target: Any = schema
        for part in ref[2:].split("/"):
            target = target[part]
        node = target
    return node


def object_schemas(node: Any, path: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every schema node that declares properties, outside if/then/else/allOf conditionals."""
    if not isinstance(node, dict):
        return
    if "properties" in node:
        yield path, node
        for key, child in node["properties"].items():
            yield from object_schemas(child, f"{path}.properties.{key}")
    if isinstance(node.get("items"), dict):
        yield from object_schemas(node["items"], f"{path}.items")
    for i, child in enumerate(node.get("oneOf") or node.get("anyOf") or []):
        yield from object_schemas(child, f"{path}.anyOf[{i}]")
    for key, child in (node.get("definitions") or {}).items():
        yield from object_schemas(child, f"definitions.{key}")
    if isinstance(node.get("additionalProperties"), dict):
        yield from object_schemas(node["additionalProperties"], f"{path}.additionalProperties")


def check_schema_coverage(schema_path: str, values_path: str) -> list[str]:
    problems: list[str] = []
    schema = json.loads(Path(schema_path).read_text(encoding="utf-8"))
    for path, node in object_schemas(schema, "<root>"):
        if node.get("additionalProperties") is not False:
            problems.append(f"{path}: object schema without additionalProperties: false")
    # Free-form maps must still say what their values are.
    for free in FREE_FORM_SCHEMA_PATHS:
        target: Any = schema
        for part in free.split("."):
            target = target.get(part) if isinstance(target, dict) else None
        if not isinstance(target, dict) or not isinstance(target.get("additionalProperties"), dict):
            problems.append(f"{free}: expected a free-form map with typed values")

    def walk(values: Any, node: dict[str, Any], path: str) -> None:
        node = resolve(schema, node)
        if isinstance(values, dict):
            props = node.get("properties")
            if props is None:
                if isinstance(node.get("additionalProperties"), dict):
                    return  # free-form map (FREE_FORM_SCHEMA_PATHS)
                problems.append(f"{path or '<root>'}: values has keys but the schema declares no properties")
                return
            for key, child in values.items():
                if key not in props:
                    problems.append(f"{path}{key}: not covered by values.schema.json")
                else:
                    walk(child, props[key], f"{path}{key}.")
        elif isinstance(values, list):
            items = node.get("items")
            if items is None:
                problems.append(f"{path.rstrip('.')}: list without an items schema")
                return
            for i, child in enumerate(values):
                walk(child, items, f"{path.rstrip('.')}[{i}].")
        elif "type" not in node and "enum" not in node and "const" not in node and not any(
            k in node for k in ("anyOf", "oneOf", "allOf")
        ):
            problems.append(f"{path.rstrip('.')}: schema does not constrain the value type")

    walk(load_yaml(values_path), schema, "")
    if not problems:
        print("chart_checks: schema-coverage: every values key is typed; every object rejects unknown keys")
    return problems


# --------------------------------------------------------------------------- config contract
def check_config_contract(rendered: str, values_path: str) -> list[str]:
    problems: list[str] = []
    maps = [
        d
        for d in load_docs(rendered)
        if d.get("kind") == "ConfigMap" and (d.get("metadata") or {}).get("name") == "kubepulse-core-config"
    ]
    if len(maps) != 1:
        return [f"expected exactly one ConfigMap kubepulse-core-config, found {len(maps)}"]
    cm = maps[0]
    if (cm.get("metadata") or {}).get("namespace") != "kubepulse-system":
        problems.append("kubepulse-core-config must live in kubepulse-system")
    data = cm.get("data") or {}
    if set(data) != {"config.yaml"}:
        problems.append(f"kubepulse-core-config must have exactly the key config.yaml, has {sorted(data)}")
        return problems
    config = yaml.safe_load(data["config.yaml"])
    values = {k: v for k, v in load_yaml(values_path).items() if k not in CHART_ONLY_KEYS}
    if config != values:
        problems.append(
            "config.yaml in kubepulse-core-config differs from values.yaml (contract: the full values tree)"
        )
    else:
        print("chart_checks: config-contract: config.yaml equals the values tree")
    return problems


# --------------------------------------------------------------------------- workload security
# The one read-write hostPath, and the host sockets no workload may mount (AGENTS.md rule 17).
RW_HOST_PATH = "/var/lib/kubepulse"
FORBIDDEN_HOST_PATHS = ("/var/run/docker.sock", "/run/containerd", "/var/run/containerd", "/run/crio", "/var/run/crio")
# Never mounted whole (agent-protocol.md): the node root and the kubelet's state directory. The
# single files and subdirectories the spec allows beneath them stay allowed, so match exactly.
FORBIDDEN_EXACT_HOST_PATHS = ("/", "/var/lib/kubelet")


def check_workloads(paths: list[str]) -> list[str]:
    """Pod security of rendered Deployments and DaemonSets: no privileged containers, no added
    capabilities, read-only root filesystem, no runtime sockets, read-only hostPath mounts (one
    read-write exception), no *OrCreate hostPath types except for that exception."""
    problems: list[str] = []
    seen = 0
    for path in paths:
        for doc in load_docs(path):
            if doc.get("kind") not in {"Deployment", "DaemonSet", "StatefulSet", "Job", "CronJob"}:
                continue
            seen += 1
            who = f"{Path(path).name}: {ident(doc)}"
            spec = ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}
            volumes = {v["name"]: v for v in spec.get("volumes") or []}
            if doc.get("kind") in {"Deployment", "DaemonSet", "StatefulSet"} and (
                spec.get("nodeSelector") or {}
            ).get("kubernetes.io/os") != "linux":
                problems.append(f"{who}: nodeSelector kubernetes.io/os: linux is missing (images are linux-only)")
            for name, vol in volumes.items():
                host = (vol.get("hostPath") or {}).get("path")
                if host is None:
                    continue
                if any(host == p or host.startswith(p + "/") for p in FORBIDDEN_HOST_PATHS):
                    problems.append(f"{who}: volume {name} mounts the runtime socket {host}")
                if host.rstrip("/") in FORBIDDEN_EXACT_HOST_PATHS or host == "/":
                    problems.append(f"{who}: volume {name} mounts {host} itself (agent-protocol.md: never)")
                htype = (vol["hostPath"] or {}).get("type", "")
                if host != RW_HOST_PATH and (htype == "" or "OrCreate" in htype):
                    problems.append(f"{who}: hostPath {host} has type {htype!r}; use File or Directory")
            for c in [*(spec.get("containers") or []), *(spec.get("initContainers") or [])]:
                cid = f"{who} container {c.get('name')}"
                sc = c.get("securityContext") or {}
                if sc.get("privileged"):
                    problems.append(f"{cid}: privileged")
                if sc.get("allowPrivilegeEscalation") is not False:
                    problems.append(f"{cid}: allowPrivilegeEscalation must be false")
                if sc.get("readOnlyRootFilesystem") is not True:
                    problems.append(f"{cid}: readOnlyRootFilesystem must be true")
                caps = sc.get("capabilities") or {}
                if caps.get("add"):
                    problems.append(f"{cid}: adds capabilities {caps['add']}")
                if caps.get("drop") != ["ALL"]:
                    problems.append(f"{cid}: must drop ALL capabilities")
                if not c.get("resources", {}).get("limits"):
                    problems.append(f"{cid}: no resource limits")
                for m in c.get("volumeMounts") or []:
                    host = ((volumes.get(m["name"]) or {}).get("hostPath") or {}).get("path")
                    if host is not None and host != RW_HOST_PATH and not m.get("readOnly"):
                        problems.append(f"{cid}: hostPath {host} mounted read-write")
    if not problems:
        print(f"chart_checks: workloads: {seen} workload(s) checked")
    return problems


# --------------------------------------------------------------------------- cloud presets
# Files that config.md says are absent on GKE, EKS and AKS. A hostPath of type File whose source
# is missing blocks pod start-up, so the cloud presets must not render these.
CLOUD_ABSENT_FILES = (
    "/var/lib/kubelet/kubeadm-flags.env",
    "/etc/default/kubelet",
    "/var/lib/kubelet/config.yaml",
)


def check_absent_files(paths: list[str]) -> list[str]:
    problems: list[str] = []
    for path in paths:
        for doc in load_docs(path):
            spec = ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}
            for vol in spec.get("volumes") or []:
                hp = vol.get("hostPath") or {}
                if hp.get("path") in CLOUD_ABSENT_FILES:
                    problems.append(f"{Path(path).name}: {ident(doc)} mounts {hp['path']} (type {hp.get('type')}), absent on this platform")
    if not problems:
        print(f"chart_checks: absent-files: {len(paths)} render(s) mount none of {', '.join(CLOUD_ABSENT_FILES)}")
    return problems


# --------------------------------------------------------------------------- network policies
def check_core_netpol(rendered: str) -> list[str]:
    """The default render ships a default-deny-ingress NetworkPolicy for the core pod."""
    problems: list[str] = []
    pols = [
        d
        for d in load_docs(rendered)
        if d.get("kind") == "NetworkPolicy" and (d.get("metadata") or {}).get("namespace") == "kubepulse-system"
    ]
    if not pols:
        return ["no NetworkPolicy in kubepulse-system in the default render"]
    for pol in pols:
        spec = pol.get("spec") or {}
        labels = (spec.get("podSelector") or {}).get("matchLabels") or {}
        if labels.get("app.kubernetes.io/component") != "core":
            problems.append(f"{ident(pol)}: podSelector does not select the core pod")
        if "Ingress" not in (spec.get("policyTypes") or []):
            problems.append(f"{ident(pol)}: policyTypes lacks Ingress (default deny)")
        for rule in spec.get("ingress") or []:
            if not rule.get("from") and not rule.get("ports"):
                problems.append(f"{ident(pol)}: an ingress rule allows everything")
    if not problems:
        print("chart_checks: core-netpol: core pod has a default-deny-ingress NetworkPolicy")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    cmd, args = argv[1], argv[2:]
    if cmd == "rbac" and args:
        problems = check_rbac(args)
    elif cmd == "workloads" and args:
        problems = check_workloads(args)
    elif cmd == "absent-files" and args:
        problems = check_absent_files(args)
    elif cmd == "core-netpol" and len(args) == 1:
        problems = check_core_netpol(args[0])
    elif cmd == "values-spec" and len(args) == 2:
        problems = check_values_spec(*args)
    elif cmd == "schema-coverage" and len(args) == 2:
        problems = check_schema_coverage(*args)
    elif cmd == "config-contract" and len(args) == 2:
        problems = check_config_contract(*args)
    else:
        print(__doc__, file=sys.stderr)
        return 2
    for p in problems:
        print(f"chart_checks: {cmd}: {p}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
