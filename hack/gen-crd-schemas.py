#!/usr/bin/env python3
"""Generate kubeconform JSON schemas for the KubePulse chart.

    python hack/gen-crd-schemas.py            # (re)write charts/kubepulse/schemas/<kind>_<version>.json
    python hack/gen-crd-schemas.py --check    # lint the CRDs; fail if the committed schemas are stale
    python hack/gen-crd-schemas.py --crd-meta-schema
        # also (re)generate customresourcedefinition_v1.json from the Kubernetes OpenAPI v3
        # document pinned below (downloaded once into .cache/, sha256-checked)

Output files follow kubeconform's -schema-location template
'charts/kubepulse/schemas/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' (ResourceKind is the
lower-cased kind). The conversion mirrors kubeconform's openapi2jsonschema.py in strict mode:
objects that declare properties get additionalProperties: false unless they carry
x-kubernetes-preserve-unknown-fields, because the API server prunes unknown fields and a field
the schema does not know is a mistake. OpenAPI 'nullable' becomes a "null" type.

kubeconform's default catalogue has no schema for CustomResourceDefinition itself, so the chart
ships one derived from the pinned Kubernetes release; it validates crds/*.yaml strictly.

The --check mode also lints crds/*.yaml for the structural-schema rules the API server enforces
(https://kubernetes.io/docs/tasks/extend-kubernetes/custom-resources/custom-resource-definitions/#specifying-a-structural-schema)
and for the contract in docs/specs/crds.md, so mistakes show up without a cluster.

Requires PyYAML. Writes LF line endings on every platform.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - environment check
    sys.exit("gen-crd-schemas: PyYAML is required (pip install pyyaml==6.0.3)")

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "charts" / "kubepulse"
CRD_DIR = CHART / "crds"
SCHEMA_DIR = CHART / "schemas"
CACHE_DIR = ROOT / ".cache" / "crd-meta-schema"

GROUP = "kubepulse.example.io"
EXPECTED_KINDS = {"UpgradeAssessment", "RolloutMonitor", "NodeFacts", "NodeReport", "RemediationFix"}
# Every kind is cluster-scoped but this one, which lives only in KubePulse's own namespace (crds.md).
NAMESPACED_KINDS = {"RemediationFix"}

# Kubernetes OpenAPI v3 document for apiextensions.k8s.io/v1, pinned by tag and content hash.
K8S_OPENAPI_TAG = "v1.37.4"
K8S_OPENAPI_URL = (
    "https://raw.githubusercontent.com/kubernetes/kubernetes/"
    f"{K8S_OPENAPI_TAG}/api/openapi-spec/v3/apis__apiextensions.k8s.io__v1_openapi.json"
)
K8S_OPENAPI_SHA256 = "41d85b9f6f2757d35b6645086d5bcadf4904a8f0133b00d77e2576b3feb47d56"
CRD_META_FILE = "customresourcedefinition_v1.json"

JSON_SCHEMA_DRAFT = "http://json-schema.org/draft-07/schema#"
APIEXT = "io.k8s.apiextensions-apiserver.pkg.apis.apiextensions.v1."

# Keywords that the API server rejects anywhere in a CRD's openAPIV3Schema.
FORBIDDEN_IN_CRD = {"$ref", "$schema", "definitions", "dependencies", "patternProperties", "additionalItems", "id"}
JUNCTORS = ("allOf", "anyOf", "oneOf", "not")


# --------------------------------------------------------------------------- conversion
def to_json_schema(node: Any, strict: bool = True) -> Any:
    """Convert an OpenAPI v3 (CRD-flavoured) schema node to JSON Schema draft-07."""
    if isinstance(node, list):
        return [to_json_schema(n, strict) for n in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key == "properties" and isinstance(value, dict):
            out[key] = {k: to_json_schema(v, strict) for k, v in value.items()}
        elif key in ("items", "additionalProperties", "not") and isinstance(value, dict):
            out[key] = to_json_schema(value, strict)
        elif key in ("allOf", "anyOf", "oneOf") and isinstance(value, list):
            out[key] = [to_json_schema(v, strict) for v in value]
        elif key == "$ref" and isinstance(value, str):
            out[key] = value.replace("#/components/schemas/", "#/definitions/")
        elif key == "nullable":
            continue  # folded into "type" below
        elif key == "format" and value == "int-or-string":
            continue
        else:
            out[key] = copy.deepcopy(value)
    if node.get("x-kubernetes-int-or-string") or node.get("format") == "int-or-string":
        out.pop("type", None)
        out["type"] = ["integer", "string"]
    if node.get("nullable") is True and "type" in out:
        types = out["type"] if isinstance(out["type"], list) else [out["type"]]
        if "null" not in types:
            out["type"] = types + ["null"]
        if "enum" in out and None not in out["enum"]:
            out["enum"] = list(out["enum"]) + [None]
    preserve = node.get("x-kubernetes-preserve-unknown-fields") is True
    if strict and "properties" in out and "additionalProperties" not in out and not preserve:
        out["additionalProperties"] = False
    return out


def crd_versions(crd: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    kind = crd["spec"]["names"]["kind"]
    return [(kind, v["name"], v["schema"]["openAPIV3Schema"]) for v in crd["spec"]["versions"]]


def cr_schema(kind: str, version: str, group: str, openapi: dict[str, Any]) -> dict[str, Any]:
    schema = to_json_schema(openapi)
    schema = {"$schema": JSON_SCHEMA_DRAFT, "title": f"{kind} ({group}/{version})", **schema}
    props = schema.setdefault("properties", {})
    props["apiVersion"] = {"type": "string", "enum": [f"{group}/{version}"]}
    props["kind"] = {"type": "string", "enum": [kind]}
    return schema


def render_json(obj: Any) -> str:
    return json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def load_crds() -> list[tuple[Path, dict[str, Any]]]:
    crds = []
    for path in sorted(CRD_DIR.glob("*.yaml")):
        with path.open(encoding="utf-8") as fh:
            docs = [d for d in yaml.safe_load_all(fh) if d]
        for doc in docs:
            crds.append((path, doc))
    return crds


def generate_cr_schemas() -> dict[str, str]:
    files: dict[str, str] = {}
    for _path, crd in load_crds():
        group = crd["spec"]["group"]
        for kind, version, openapi in crd_versions(crd):
            files[f"{kind.lower()}_{version}.json"] = render_json(cr_schema(kind, version, group, openapi))
    return files


# --------------------------------------------------------------------------- CRD meta-schema
def fetch_openapi(pin: bool) -> bytes:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = CACHE_DIR / f"apiextensions-{K8S_OPENAPI_TAG}.json"
    if not cached.exists():
        print(f"gen-crd-schemas: downloading {K8S_OPENAPI_URL}", file=sys.stderr)
        with urllib.request.urlopen(K8S_OPENAPI_URL, timeout=300) as resp:  # noqa: S310 - pinned https URL
            cached.write_bytes(resp.read())
    data = cached.read_bytes()
    got = hashlib.sha256(data).hexdigest()
    if pin:
        print(f"gen-crd-schemas: sha256 of the {K8S_OPENAPI_TAG} document is {got}", file=sys.stderr)
    elif got != K8S_OPENAPI_SHA256:
        sys.exit(
            f"gen-crd-schemas: checksum mismatch for {cached.name}: want {K8S_OPENAPI_SHA256}, got {got}. "
            "Delete the cached file and retry, or update the pin deliberately with --pin."
        )
    return data


def crd_meta_schema(data: bytes) -> dict[str, Any]:
    doc = json.loads(data.decode("utf-8"))
    components = doc["components"]["schemas"]
    definitions = {name: to_json_schema(schema) for name, schema in components.items()}
    props = APIEXT + "JSONSchemaProps"
    # In the OpenAPI document these wrappers are untyped ("any value"). Tighten them so that nested
    # schemas under items and additionalProperties are validated strictly too.
    definitions[APIEXT + "JSONSchemaPropsOrArray"] = {
        "description": "A JSONSchemaProps or an array of them (tightened by hack/gen-crd-schemas.py).",
        "anyOf": [{"$ref": f"#/definitions/{props}"}, {"type": "array", "items": {"$ref": f"#/definitions/{props}"}}],
    }
    definitions[APIEXT + "JSONSchemaPropsOrBool"] = {
        "description": "A boolean or a JSONSchemaProps (tightened by hack/gen-crd-schemas.py).",
        "anyOf": [{"type": "boolean"}, {"$ref": f"#/definitions/{props}"}],
    }
    root = copy.deepcopy(definitions[APIEXT + "CustomResourceDefinition"])
    root["properties"]["apiVersion"] = {"type": "string", "enum": ["apiextensions.k8s.io/v1"]}
    root["properties"]["kind"] = {"type": "string", "enum": ["CustomResourceDefinition"]}
    return {
        "$schema": JSON_SCHEMA_DRAFT,
        "$comment": (
            f"Generated by hack/gen-crd-schemas.py from {K8S_OPENAPI_URL} "
            f"(sha256 {K8S_OPENAPI_SHA256}); strict: unknown fields are rejected."
        ),
        "title": "CustomResourceDefinition (apiextensions.k8s.io/v1)",
        **root,
        "definitions": definitions,
    }


# --------------------------------------------------------------------------- structural lint
def nullable_fields(node: dict[str, Any], path: str) -> list[str]:
    """The nullable fields at and below a schema node."""
    found = [path] if node.get("nullable") else []
    for name, child in (node.get("properties") or {}).items():
        found += nullable_fields(child, f"{path}.{name}")
    for key, suffix in (("items", "[]"), ("additionalProperties", "{*}")):
        if isinstance(node.get(key), dict):
            found += nullable_fields(node[key], f"{path}{suffix}")
    return found


def lint_schema(node: Any, path: str, errors: list[str], in_junctor: bool = False) -> None:
    if not isinstance(node, dict):
        errors.append(f"{path}: schema node is not an object")
        return
    for key in FORBIDDEN_IN_CRD & node.keys():
        errors.append(f"{path}: '{key}' is not allowed in a CRD schema")
    if in_junctor:
        for key in ("type", "description", "default", "additionalProperties", "nullable"):
            if key in node:
                errors.append(f"{path}: '{key}' is not allowed inside allOf/anyOf/oneOf/not")
    elif not node.get("type") and not node.get("x-kubernetes-int-or-string") and not node.get(
        "x-kubernetes-preserve-unknown-fields"
    ):
        errors.append(f"{path}: structural schemas need a non-empty type")
    if "properties" in node and isinstance(node.get("additionalProperties"), dict):
        errors.append(f"{path}: properties and additionalProperties are mutually exclusive")
    if node.get("type") == "array" and "items" not in node:
        errors.append(f"{path}: arrays need items")
    if node.get("x-kubernetes-list-type") == "map":
        keys = node.get("x-kubernetes-list-map-keys") or []
        items = node.get("items") or {}
        required = set(items.get("required") or [])
        if not keys:
            errors.append(f"{path}: x-kubernetes-list-type map needs x-kubernetes-list-map-keys")
        for k in keys:
            if k not in (items.get("properties") or {}):
                errors.append(f"{path}: list-map key '{k}' is not a property of the items")
            elif k not in required and "default" not in items["properties"][k]:
                errors.append(f"{path}: list-map key '{k}' must be required or defaulted")
    if "enum" in node and node.get("type") == "string":
        for value in node["enum"]:
            if not isinstance(value, str):
                errors.append(f"{path}: enum value {value!r} is not a string")
    if "x-kubernetes-validations" in node:
        for rule in node["x-kubernetes-validations"]:
            if not isinstance(rule, dict) or not rule.get("rule"):
                errors.append(f"{path}: x-kubernetes-validations entries need a rule")
                continue
            for field in re.findall(r"\bself((?:\.\w+)*) == oldSelf\1(?![\w.])", rule["rule"]):
                compared: Any = node
                for name in field.split(".")[1:]:
                    compared = (compared.get("properties") or {}).get(name) or {}
                for nullable in nullable_fields(compared, f"{path}{field}"):
                    errors.append(
                        f"{nullable}: nullable, but a rule at {path} compares it with oldSelf. The API server "
                        "takes a null for an absent field there, so an unchanged object would be refused"
                    )
    for name, child in (node.get("properties") or {}).items():
        lint_schema(child, f"{path}.{name}", errors)
    if isinstance(node.get("items"), dict):
        lint_schema(node["items"], f"{path}[]", errors)
    if isinstance(node.get("additionalProperties"), dict):
        lint_schema(node["additionalProperties"], f"{path}{{*}}", errors)
    for junctor in JUNCTORS:
        value = node.get(junctor)
        for i, child in enumerate(value if isinstance(value, list) else [value] if value else []):
            lint_schema(child, f"{path}.{junctor}[{i}]", errors, in_junctor=True)


def schema_has_path(schema: dict[str, Any], json_path: str) -> bool:
    """True when a printer-column JSONPath such as .status.conditions[?(@.type=="X")].status exists."""
    node: Any = schema
    # Bracket expressions (indexes and filters, which may contain dots) step into array items.
    dotted = re.sub(r"\[[^\]]*\]", "[]", json_path)
    for part in dotted.strip(".").split("."):
        is_list = part.endswith("[]")
        part = part.removesuffix("[]")
        if not isinstance(node, dict):
            return False
        if node.get("x-kubernetes-preserve-unknown-fields"):
            return True
        if part == "metadata" and node is schema:
            return True
        node = (node.get("properties") or {}).get(part)
        if is_list:
            node = node.get("items") if isinstance(node, dict) and node.get("type") == "array" else None
        if node is None:
            return False
    return True


def lint_crds() -> list[str]:
    errors: list[str] = []
    kinds: set[str] = set()
    short_names: dict[str, str] = {}
    for path, crd in load_crds():
        where = path.name
        if crd.get("apiVersion") != "apiextensions.k8s.io/v1" or crd.get("kind") != "CustomResourceDefinition":
            errors.append(f"{where}: not an apiextensions.k8s.io/v1 CustomResourceDefinition")
            continue
        spec = crd["spec"]
        names = spec["names"]
        kinds.add(names["kind"])
        if spec.get("group") != GROUP:
            errors.append(f"{where}: group must be {GROUP} (docs/specs/crds.md)")
        scope = "Namespaced" if names["kind"] in NAMESPACED_KINDS else "Cluster"
        if spec.get("scope") != scope:
            errors.append(f"{where}: scope must be {scope} (docs/specs/crds.md)")
        if crd["metadata"]["name"] != f"{names['plural']}.{spec['group']}":
            errors.append(f"{where}: metadata.name must be <plural>.<group>")
        if path.name != f"{crd['metadata']['name']}.yaml":
            errors.append(f"{where}: file name must be <metadata.name>.yaml")
        if names.get("listKind") == names.get("kind"):
            errors.append(f"{where}: listKind must differ from kind")
        for short in names.get("shortNames") or []:
            if short in short_names:
                errors.append(f"{where}: short name '{short}' is also used by {short_names[short]}")
            short_names[short] = names["kind"]
        versions = spec.get("versions") or []
        if sum(1 for v in versions if v.get("storage")) != 1:
            errors.append(f"{where}: exactly one version must be the storage version")
        for v in versions:
            vwhere = f"{where} {v.get('name')}"
            if v.get("subresources", {}).get("status") != {}:
                errors.append(f"{vwhere}: status must be a subresource (docs/specs/crds.md)")
            schema = (v.get("schema") or {}).get("openAPIV3Schema")
            if not isinstance(schema, dict):
                errors.append(f"{vwhere}: missing openAPIV3Schema")
                continue
            if schema.get("type") != "object":
                errors.append(f"{vwhere}: the root schema must have type object")
            lint_schema(schema, f"{vwhere}: openAPIV3Schema", errors)
            meta = (schema.get("properties") or {}).get("metadata")
            if isinstance(meta, dict) and set(meta.keys()) - {"type", "description"}:
                errors.append(f"{vwhere}: metadata may only restrict name and generateName; keep it {{type: object}}")
            for col in v.get("additionalPrinterColumns") or []:
                if not schema_has_path(schema, col["jsonPath"]):
                    errors.append(f"{vwhere}: printer column {col['name']} points at unknown path {col['jsonPath']}")
    if kinds != EXPECTED_KINDS:
        errors.append(f"expected kinds {sorted(EXPECTED_KINDS)}, found {sorted(kinds)}")
    return errors


# --------------------------------------------------------------------------- main
def write(name: str, content: str) -> None:
    SCHEMA_DIR.mkdir(parents=True, exist_ok=True)
    with (SCHEMA_DIR / name).open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="lint CRDs and fail if committed schemas are stale")
    parser.add_argument("--crd-meta-schema", action="store_true", help=f"also generate {CRD_META_FILE}")
    parser.add_argument("--pin", action="store_true", help="print the sha256 of the downloaded OpenAPI document")
    args = parser.parse_args()

    errors = lint_crds()
    for err in errors:
        print(f"gen-crd-schemas: CRD lint: {err}", file=sys.stderr)
    if errors:
        return 1

    files = generate_cr_schemas()
    cached_source = CACHE_DIR / f"apiextensions-{K8S_OPENAPI_TAG}.json"
    # --check never downloads; it verifies the meta-schema too when the pinned source is cached.
    if args.crd_meta_schema or args.pin or (args.check and cached_source.exists()):
        files[CRD_META_FILE] = render_json(crd_meta_schema(fetch_openapi(pin=args.pin)))
        if args.pin:
            return 0

    if args.check:
        stale = []
        for name, content in sorted(files.items()):
            target = SCHEMA_DIR / name
            if not target.exists() or target.read_text(encoding="utf-8") != content:
                stale.append(name)
        expected = set(files) | {CRD_META_FILE}
        extra = sorted(p.name for p in SCHEMA_DIR.glob("*.json") if p.name not in expected)
        if not (SCHEMA_DIR / CRD_META_FILE).exists():
            stale.append(f"{CRD_META_FILE} (missing; run with --crd-meta-schema)")
        if stale or extra:
            for name in stale:
                print(f"gen-crd-schemas: stale: schemas/{name}", file=sys.stderr)
            for name in extra:
                print(f"gen-crd-schemas: unexpected file: schemas/{name}", file=sys.stderr)
            print("gen-crd-schemas: run 'python hack/gen-crd-schemas.py' and commit the result", file=sys.stderr)
            return 1
        print(f"gen-crd-schemas: CRD lint ok; {len(files)} schema file(s) up to date")
        return 0

    for name, content in sorted(files.items()):
        write(name, content)
        print(f"gen-crd-schemas: wrote charts/kubepulse/schemas/{name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
