#!/usr/bin/env python3
"""Offline checks for charts/kubepulse, called by hack/check-chart.sh. Needs PyYAML.

    chart_checks.py rbac RENDERED.yaml...            rendered RBAC: no Secrets, no wildcards, no escalation
    chart_checks.py values-spec CONFIG.md VALUES     values.yaml mirrors every key and default in config.md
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
    walk_compare(spec_values(config_md), load_yaml(values_path), "", problems)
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
    values = load_yaml(values_path)
    if config != values:
        problems.append(
            "config.yaml in kubepulse-core-config differs from values.yaml (contract: the full values tree)"
        )
    else:
        print("chart_checks: config-contract: config.yaml equals the values tree")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    cmd, args = argv[1], argv[2:]
    if cmd == "rbac" and args:
        problems = check_rbac(args)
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
