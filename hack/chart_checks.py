#!/usr/bin/env python3
"""Offline checks for charts/kubepulse, called by hack/check-chart.sh. Needs PyYAML.

    chart_checks.py rbac RENDERED.yaml...            rendered RBAC: no Secrets, no wildcards, no escalation
    chart_checks.py workloads RENDERED.yaml...       rendered pod security: no privileged, no added capabilities,
                                                     read-only root, read-only hostPaths, no runtime sockets;
                                                     each pod prefers its neighbour's node and no other's
    chart_checks.py write-rules off|on RENDERED...   every permission to write, of every ServiceAccount, is on a fixed
                                                     list. off: and nothing of remediation.fix is rendered;
                                                     on: with FIX_NAMESPACES and FIX_OBJECTS
    chart_checks.py fixer RENDERED                   approved fixes: the fixer's Deployment, all its permissions, its
                                                     network and scrape
    chart_checks.py fix-policies RENDERED            approved fixes: the two admission policies and their bindings
    chart_checks.py fix-lists _fixer.tpl allow.py    the chart refuses what the fixer refuses when it starts
    chart_checks.py same-but-config A B              two renders differ in core's configuration only
    chart_checks.py values-spec CONFIG.md VALUES    values.yaml mirrors every key and default in config.md
    chart_checks.py schema-coverage SCHEMA VALUES    every values key is in the schema; every schema
                                                     object sets additionalProperties: false
    chart_checks.py config-contract RENDERED VALUES  the core ConfigMap's config.yaml equals the values
                                                     (plus the derived bundled PromQL URL)
    chart_checks.py vm-auth RENDERED.yaml on|off     bundled VictoriaMetrics basic auth wiring (never prints values)
    chart_checks.py cpu-limit RENDERED.yaml          cpuLimit and memoryLimit honoured by every template that renders resources
    chart_checks.py ksm RENDERED.yaml...             kube-state-metrics: explicit --resources without
                                                     secrets or configmaps, RBAC = list/watch on exactly those
    chart_checks.py pinned-images RENDERED.yaml...   third-party images (VictoriaMetrics, kube-state-metrics,
                                                     otelcol) are pinned by sha256 digest
    chart_checks.py llm-key RENDERED SECRET|-        core mounts Secret SECRET (key apiKey) read-only at
                                                     /etc/kubepulse/llm/apiKey; "-" = no such mount
    chart_checks.py gitops-token RENDERED SECRET|-   pull-request mode: core mounts Secret SECRET (key token)
                                                     read-only at /etc/kubepulse/gitops/token and reads the
                                                     Argo CD and Flux tracking objects; "-" = neither
    chart_checks.py localmodel RENDERED MODE         remediation.localModel: MODE off renders nothing; on:<preset>|on:custom
                                                     checks the Deployment, pinned image, verified download, key, policies,
                                                     memory, volume and start-up time of that model, no old prompts in memory
    chart_checks.py provider-address RENDERED M N    core's config has remediation.provider.address {mode: M,
                                                     maxStaleMinutes: N}
    chart_checks.py netpols RENDERED                 bundled render: core, VictoriaMetrics and
                                                     kube-state-metrics policies admit only their clients
    chart_checks.py otelcol RENDERED MODE            the otelcol sidecar config: agent scrape, kubelet TLS,
                                                     exporter per mode (bundled|remote-write|scrape)
    chart_checks.py store-endpoint RENDERED on|off   the agents' remote-write address: init container, memory
                                                     emptyDir, ${file:} endpoint, one-Service Role (on), none (off)

Each command prints one line per problem and exits 1 if there is any.
"""

from __future__ import annotations

import ast
import base64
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
GENERATED_SECRETS = {"kubepulse-vm-auth", "kubepulse-llm-key"}
FORBIDDEN_VERBS = {"escalate", "bind", "impersonate", "deletecollection"}
BUILTIN_ROLES = {"cluster-admin", "admin", "edit", "view"}
# Free-form maps in values.schema.json whose keys are validated elsewhere (core).
FREE_FORM_SCHEMA_PATHS = {"definitions.detector.properties.params"}
PLACEHOLDER = re.compile(r"<[^>]+>")
# Top-level values that are chart-only: documented in config.md under "Chart-only values" and
# omitted from core's ConfigMap.
CHART_ONLY_KEYS = {"images", "hostPaths", "platform"}
# Chart-only keys below the top level (config.md, "Chart-only values"): the chart removes them from
# core's ConfigMap too.
CHART_ONLY_PATHS = (("remediation", "localModel"),)
# The bundled VictoriaMetrics Service (templates/vm.yaml). In bundled mode the chart renders it
# into core's config as collection.prometheusUrl (config.md, collection).
BUNDLED_PROMQL_URL = "http://kubepulse-vm.kubepulse-system.svc:8428"
BUNDLED_REMOTE_WRITE_URL = BUNDLED_PROMQL_URL + "/api/v1/write"
# The agents' remote-write address file (collection.storeAddress.mode auto with the bundled store;
# agent-protocol.md, Channels, "Remote-write address").
STORE_ENDPOINT_DIR = "/run/kubepulse/otelcol"
STORE_ENDPOINT_FILE = STORE_ENDPOINT_DIR + "/remote-write-url"
STORE_ENDPOINT_REF = "${file:" + STORE_ENDPOINT_FILE + "}"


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
            # The Secrets the chart generates: the bundled VictoriaMetrics credentials (platform.metricsAuth)
            # and the in-cluster model's API key (remediation.localModel). Everything else (tokens, keys,
            # DSNs) is created by the user and only referenced.
            if kind == "Secret" and (doc.get("metadata") or {}).get("name") not in GENERATED_SECRETS:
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


# --------------------------------------------------------------------------- what may be written
SYSTEM_NAMESPACE = "kubepulse-system"
AGENT_NAMESPACE = "kubepulse-agent"
CLUSTER = "*"  # a ClusterRoleBinding: every namespace
READ_VERBS = {"get", "list", "watch"}
OWN = "kubepulse.example.io"

# Every permission that is not get, list or watch: ServiceAccount, where, resource[name], verbs. KubePulse writes
# its own resources and Leases, and nothing else. A new row here is a decision about the security model.
WRITES = {
    ("kubepulse-core", CLUSTER, f"{OWN}/rolloutmonitors", "create delete patch update"),
    ("kubepulse-core", CLUSTER, f"{OWN}/upgradeassessments", "create delete patch update"),
    ("kubepulse-core", CLUSTER, f"{OWN}/rolloutmonitors/status", "patch update"),
    ("kubepulse-core", CLUSTER, f"{OWN}/upgradeassessments/status", "patch update"),
    ("kubepulse-core", SYSTEM_NAMESPACE, "coordination.k8s.io/leases", "create"),
    ("kubepulse-core", SYSTEM_NAMESPACE, "coordination.k8s.io/leases[kubepulse-core-leader]", "patch update"),
    ("kubepulse-agent", CLUSTER, f"{OWN}/nodefacts", "create patch update"),
    ("kubepulse-agent", CLUSTER, f"{OWN}/nodereports", "create patch update"),
    ("kubepulse-agent", CLUSTER, f"{OWN}/nodefacts/status", "patch update"),
    ("kubepulse-agent", CLUSTER, f"{OWN}/nodereports/status", "patch update"),
    ("kubepulse-agent", AGENT_NAMESPACE, "coordination.k8s.io/leases", "create patch update"),
}

# What hack/check-chart.sh lists under remediation.fix in its renders with the switch on.
FIX_NAMESPACES = ("shop", "web")
FIX_OBJECTS = (  # apiVersion, kind, namespace, name, resource
    ("v1", "ConfigMap", "kube-system", "coredns", "configmaps"),
    ("apps/v1", "Deployment", "kube-system", "coredns", "deployments"),
    ("crd.projectcalico.org/v1", "BGPPeer", "", "my-peer", "bgppeers"),
    ("example.com/v1", "Widget", "shop", "blue", "widgets"),
)
FIX_WORKLOADS = ("apps/daemonsets", "apps/deployments", "apps/statefulsets", "policy/poddisruptionbudgets")


def group_of(api_version: str) -> str:
    return api_version.rpartition("/")[0]


# With the switch on, core also writes RemediationFix (never its status), and only the fixer writes workloads.
WRITES_OF_CORE_FOR_FIXES = {
    ("kubepulse-core", SYSTEM_NAMESPACE, f"{OWN}/remediationfixes", "create delete patch update"),
}
GRANTS_OF_THE_FIXER = {
    ("kubepulse-fixer", SYSTEM_NAMESPACE, f"{OWN}/remediationfixes", "list"),
    ("kubepulse-fixer", SYSTEM_NAMESPACE, f"{OWN}/remediationfixes/status", "patch"),
    ("kubepulse-fixer", SYSTEM_NAMESPACE, "coordination.k8s.io/leases", "create"),
    ("kubepulse-fixer", SYSTEM_NAMESPACE, "coordination.k8s.io/leases[kubepulse-fixer]", "get update"),
    *(("kubepulse-fixer", ns, resource, "get patch") for ns in FIX_NAMESPACES for resource in FIX_WORKLOADS),
    *(("kubepulse-fixer", ns, "apps/replicasets", "get") for ns in FIX_NAMESPACES),
    *(
        ("kubepulse-fixer", ns or CLUSTER, f"{group_of(api_version)}/{resource}[{name}]", "get patch")
        for api_version, _, ns, name, resource in FIX_OBJECTS
    ),
    # A listed Deployment goes back to an earlier ReplicaSet, whose name nobody knows in advance.
    ("kubepulse-fixer", "kube-system", "apps/replicasets", "get"),
}


def grants(docs: list[dict[str, Any]], problems: list[str]) -> set[tuple[str, str, str, str]]:
    """Every permission of a render as (ServiceAccount, namespace or CLUSTER, group/resource[name], verbs)."""
    roles = {(d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"]): d for d in docs if d.get("kind") in ("Role", "ClusterRole")}
    bound: set[tuple[str, str | None, str]] = set()
    verbs: dict[tuple[str, str, str], set[str]] = {}
    for doc in docs:
        if doc.get("kind") not in ("RoleBinding", "ClusterRoleBinding"):
            continue
        where = doc["metadata"].get("namespace") if doc["kind"] == "RoleBinding" else CLUSTER
        ref = doc["roleRef"]
        key = (ref["kind"], where if ref["kind"] == "Role" else None, ref["name"])
        if key not in roles:
            problems.append(f"{ident(doc)}: no {ref['kind']} {ref['name']} in its namespace")
            continue
        bound.add(key)
        for subject in doc.get("subjects") or []:
            if subject.get("kind") != "ServiceAccount" or subject.get("namespace") not in (SYSTEM_NAMESPACE, AGENT_NAMESPACE):
                problems.append(f"{ident(doc)}: binds {subject}, not a ServiceAccount of KubePulse")
            for rule in roles[key].get("rules") or []:
                for group in rule["apiGroups"]:
                    for resource in rule["resources"]:
                        for name in rule.get("resourceNames") or [""]:
                            what = f"{group}/{resource}" + (f"[{name}]" if name else "")
                            verbs.setdefault((subject["name"], where, what), set()).update(rule["verbs"])
    problems += [f"{kind}/{name}: bound to nobody" for kind, _, name in sorted(roles.keys() - bound, key=str)]
    return {(*key, " ".join(sorted(v))) for key, v in verbs.items()}


def only_writes(rules: set[tuple[str, str, str, str]]) -> set[tuple[str, str, str, str]]:
    kept = ((*r[:3], " ".join(v for v in r[3].split() if v not in READ_VERBS)) for r in rules)
    return {r for r in kept if r[3]}


def check_write_rules(mode: str, paths: list[str]) -> list[str]:
    """Nothing that writes is rendered without a row in the lists above. With the switch on, the rows are all
    there too; with it off, nothing of the feature is."""
    problems: list[str] = []
    allowed = WRITES | (WRITES_OF_CORE_FOR_FIXES | only_writes(GRANTS_OF_THE_FIXER) if mode == "on" else set())
    for path in paths:
        docs = [d for d in load_docs(path) if d.get("kind") != "CustomResourceDefinition"]
        found = only_writes(grants(docs, problems))
        problems += [f"{Path(path).name}: not on the list: {' '.join(r)}" for r in sorted(found - allowed)]
        if mode == "on":
            problems += [f"{Path(path).name}: missing: {' '.join(r)}" for r in sorted(allowed - found)]
            continue
        problems += [
            f"{Path(path).name}: {ident(d)} belongs to approved fixes, which are off"
            for d in docs
            if "kubepulse-fix" in json.dumps(d) or d["kind"].startswith("ValidatingAdmissionPolic")
        ]
    if not problems:
        print(f"chart_checks: write-rules: {mode}: {len(allowed)} permissions to write at most, in {len(paths)} render(s)")
    return problems


# --------------------------------------------------------------------------- approved fixes
def check_fixer(rendered: str) -> list[str]:
    docs = load_docs(rendered)
    problems: list[str] = []
    core, dep = find(docs, "Deployment", "kubepulse-core"), find(docs, "Deployment", "kubepulse-fixer")
    service, policy = find(docs, "Service", "kubepulse-fixer"), find(docs, "NetworkPolicy", "kubepulse-fixer")
    account = find(docs, "ServiceAccount", "kubepulse-fixer")
    if not (core and dep and service and policy and account):
        return ["the Deployment, Service, NetworkPolicy or ServiceAccount kubepulse-fixer is missing"]
    spec, c = pod_spec(dep), pod_spec(dep)["containers"][0]
    names = [f"--allow-namespace={ns}" for ns in FIX_NAMESPACES]
    objects = [f"--allow-object={v}/{kind}/{ns}/{name}" for v, kind, ns, name, _ in FIX_OBJECTS]
    probe = {"path": "/healthz", "port": "metrics"}
    for what, got, want in (
        ("replicas", dep["spec"].get("replicas"), 1),
        ("strategy", dep["spec"].get("strategy"), {"type": "Recreate"}),
        ("containers", len(spec["containers"]) + len(spec.get("initContainers") or []), 1),
        ("image", c.get("image"), pod_spec(core)["containers"][0]["image"]),
        ("command", c.get("command"), ["kubepulse", "fixer"]),
        # The flags are the only source of what the fixer may change.
        ("args", c.get("args"), [*names, *objects, "--max-per-hour=7"]),
        ("environment", [(e["name"], e["valueFrom"]["fieldRef"]["fieldPath"]) for e in c.get("env") or []],
         [("POD_NAMESPACE", "metadata.namespace"), ("POD_NAME", "metadata.name")]),
        ("ServiceAccount", spec.get("serviceAccountName"), "kubepulse-fixer"),
        ("token", (spec.get("automountServiceAccountToken"), account.get("automountServiceAccountToken")), (True, False)),
        # It needs no configuration, Secret or disk: everything it knows is in the flags and the API server.
        ("volumes", spec.get("volumes"), None),
        ("grace period", spec.get("terminationGracePeriodSeconds"), 60),
        ("pod securityContext", spec.get("securityContext"),
         {"runAsNonRoot": True, "runAsUser": 65532, "runAsGroup": 65532, "seccompProfile": {"type": "RuntimeDefault"}}),
        ("memory", [c["resources"][k]["memory"] for k in ("requests", "limits")], ["64Mi", "256Mi"]),
        ("port", c.get("ports"), [{"name": "metrics", "containerPort": 8081, "protocol": "TCP"}]),
        ("startup probe", c.get("startupProbe", {}).get("httpGet"), probe),
        ("liveness probe", c.get("livenessProbe", {}).get("httpGet"), probe),
        ("readiness probe", c.get("readinessProbe", {}).get("httpGet"), {**probe, "path": "/readyz"}),
        ("Service ports", [p["port"] for p in service["spec"]["ports"]], [8081]),
    ):
        if got != want:
            problems.append(f"the fixer's {what}: {got!r}, expected {want!r}")
    found = {r for r in grants(docs, problems) if r[0] == "kubepulse-fixer"}
    problems += [f"the fixer may do more than it needs: {' '.join(r)}" for r in sorted(found - GRANTS_OF_THE_FIXER)]
    problems += [f"the fixer lacks a permission: {' '.join(r)}" for r in sorted(GRANTS_OF_THE_FIXER - found)]
    rules = policy["spec"]
    if set(rules["policyTypes"]) != {"Ingress", "Egress"} or not selects(rules, "fixer"):
        problems.append("NetworkPolicy kubepulse-fixer must select the fixer, for ingress and egress")
    if [rule_ports(r) for r in rules["egress"]] != [{443, 6443}] or "to" in rules["egress"][0]:
        problems.append("the fixer may talk to the ports of the API server and to nothing else, DNS included")
    store = find(docs, "NetworkPolicy", "kubepulse-vm")
    scraped = [r for r in rules.get("ingress") or [] if rule_ports(r) == {8081} and all(selects(p, "victoriametrics") for p in r["from"])]
    if len(rules.get("ingress") or []) != len(scraped) or bool(scraped) != bool(store):
        problems.append("only the bundled metrics store may connect to the fixer, on 8081")
    if store:
        out = [r for r in store["spec"]["egress"] if r.get("to") and all(selects(p, "fixer") for p in r["to"])]
        if [rule_ports(r) for r in out] != [{8081}]:
            problems.append("kubepulse-vm: no egress rule to the fixer on 8081")
        scrape = find(docs, "ConfigMap", "kubepulse-vm-scrape")
        if "kubepulse-fixer.kubepulse-system.svc:8081" not in scrape["data"]["scrape.yaml"]:
            problems.append("the metrics store does not scrape the fixer")
    if not problems:
        print(f"chart_checks: fixer: one restricted pod with {len(found)} permissions, the API server is its only peer")
    return problems


def check_fix_policies(rendered: str) -> list[str]:
    """The parts of the two policies that can be told without the API server. What they refuse is tested on
    a cluster (hack/smoke-fixer.sh)."""
    docs = load_docs(rendered)
    problems: list[str] = []
    policies = {d["metadata"]["name"]: d["spec"] for d in docs if d.get("kind") == "ValidatingAdmissionPolicy"}
    bindings = {d["metadata"]["name"]: d["spec"] for d in docs if d.get("kind") == "ValidatingAdmissionPolicyBinding"}
    names = {"kubepulse-fixer-guard", "kubepulse-fix-approval"}
    if set(policies) != names or set(bindings) != names:
        return [f"policies {sorted(policies)} with bindings {sorted(bindings)}, expected {sorted(names)} for both"]
    for name, spec in policies.items():
        if spec.get("failurePolicy") != "Fail":
            problems.append(f"{name}: failurePolicy must be Fail")
        if bindings[name] != {"policyName": name, "validationActions": ["Deny"]}:
            problems.append(f"{name}: its binding must deny, everywhere: {bindings[name]}")
        if "dryRun" in json.dumps(spec):
            problems.append(f"{name}: a dry run must be judged like a real write")
        if any("\n" in v.get("message", "\n") for v in spec["validations"]):  # the API server refuses line breaks
            problems.append(f"{name}: every rule needs a message of one line for the person who reads the refusal")
    guard, approval = policies["kubepulse-fixer-guard"], policies["kubepulse-fix-approval"]
    fixer, core = (f"system:serviceaccount:{SYSTEM_NAMESPACE}:kubepulse-{who}" for who in ("fixer", "core"))
    everything = {"apiGroups": ["*"], "apiVersions": ["*"], "operations": ["*"], "resources": ["*/*"]}
    if guard["matchConstraints"] != {"resourceRules": [everything]}:
        problems.append("kubepulse-fixer-guard must see every write, not only those that RBAC allows")
    condition = [c["expression"] for c in guard["matchConditions"]]
    # An error in this expression would refuse every write in the cluster, so it is compared as a whole.
    if condition != [f"has(request.userInfo.username) && request.userInfo.username == '{fixer}'"]:
        problems.append(f"kubepulse-fixer-guard is for the fixer only, without an expression that can fail: {condition}")
    listed = next((v["expression"] for v in guard["variables"] if v["name"] == "listed"), "")
    for want in (
        json.dumps(list(FIX_NAMESPACES)),
        json.dumps([f"{group_of(v)}/{resource}/{ns}/{name}" for v, _, ns, name, resource in FIX_OBJECTS]),
        json.dumps(list(FIX_WORKLOADS)),
    ):
        if want.replace(" ", "") not in listed.replace(" ", ""):
            problems.append(f"kubepulse-fixer-guard: `listed` lacks {want}")
    text = json.dumps(guard)
    for field in (
        "serviceAccountName", "hostNetwork", "hostPID", "hostIPC", "hostUsers", "hostPath", "privileged", "hostProcess",
        "allowPrivilegeEscalation", "capabilities", "initContainers", "ephemeralContainers", "jobTemplate",
    ):
        if field not in text:
            problems.append(f"kubepulse-fixer-guard does not look at {field}")
    if approval["matchConstraints"] != {
        "resourceRules": [
            {
                "apiGroups": [OWN],
                "apiVersions": ["*"],
                "operations": ["CREATE", "UPDATE", "DELETE"],
                "resources": ["remediationfixes", "remediationfixes/status"],
            }
        ]
    }:
        problems.append("kubepulse-fix-approval must see every write of a RemediationFix and of its status")
    if approval.get("matchConditions") or fixer not in json.dumps(approval) or core not in json.dumps(approval):
        problems.append("kubepulse-fix-approval must know core and the fixer, and exempt nobody")
    if not problems:
        print("chart_checks: fix-policies: both deny, for everybody they name, dry runs included")
    return problems


def check_fix_lists(template: str, allow: str) -> list[str]:
    """The namespaces and API groups that must never be listed, and the workload kinds of a listed namespace, are
    written down twice: for the render guards, and in the fixer. Whoever adds one must add it in both places."""
    text = Path(template).read_text(encoding="utf-8")
    values = {
        node.target.id: node.value
        for node in ast.parse(Path(allow).read_text(encoding="utf-8")).body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value
    }
    problems: list[str] = []
    for name in ("SYSTEM_NAMESPACES", "NEVER_GROUPS"):
        words = [n.value for n in ast.walk(values[name]) if isinstance(n, ast.Constant)]
        problems += [f"{name} has {word!r}, and {Path(template).name} does not" for word in words if f'"{word}"' not in text]
    pairs = [[e.value for e in n.elts] for n in ast.walk(values["WORKLOAD_KINDS"]) if isinstance(n, ast.Tuple)]
    kinds = {f"{group_of(api_version)}/{kind.lower()}s" for api_version, kind in pairs}
    if kinds != set(FIX_WORKLOADS):
        problems.append(f"WORKLOAD_KINDS is {sorted(kinds)}, and the chart grants {sorted(FIX_WORKLOADS)}")
    if not problems:
        print("chart_checks: fix-lists: the chart and the fixer refuse the same things")
    return problems


def check_same_but_config(a: str, b: str) -> list[str]:
    """The same objects, apart from core's configuration and the annotation with its checksum."""

    def without_config(path: str) -> dict[str, Any]:
        out = {}
        for doc in load_docs(path):
            if ident(doc) == f"ConfigMap/{SYSTEM_NAMESPACE}/kubepulse-core-config" or doc.get("kind") == "Secret":
                continue  # a Secret holds random values, new in every render
            if ident(doc) == f"Deployment/{SYSTEM_NAMESPACE}/kubepulse-core":
                doc["spec"]["template"]["metadata"]["annotations"].pop("checksum/config")
            out[ident(doc)] = doc
        return out

    first, second = without_config(a), without_config(b)
    problems = [f"{what} is in one render only" for what in sorted(first.keys() ^ second.keys())]
    problems += [f"{what} differs" for what in sorted(first.keys() & second.keys()) if first[what] != second[what]]
    if not problems:
        print(f"chart_checks: same-but-config: {len(first)} equal objects")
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


def config_values(values_path: str) -> dict[str, Any]:
    """values.yaml without the chart-only keys: what core's configuration holds."""
    values = {k: v for k, v in load_yaml(values_path).items() if k not in CHART_ONLY_KEYS}
    for parent, key in CHART_ONLY_PATHS:
        (values.get(parent) or {}).pop(key, None)
    return values


def check_values_spec(config_md: str, values_path: str) -> list[str]:
    problems: list[str] = []
    values = config_values(values_path)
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
    expected = json.loads(json.dumps(config_values(values_path)))
    if expected["collection"]["mode"] == "bundled":
        expected["collection"]["prometheusUrl"] = BUNDLED_PROMQL_URL
    if config != expected:
        problems.append(
            "config.yaml in kubepulse-core-config differs from values.yaml (contract: the full values tree, "
            "with collection.prometheusUrl derived in bundled mode)"
        )
    else:
        print("chart_checks: config-contract: config.yaml equals the values tree (bundled PromQL URL derived)")
    return problems


# --------------------------------------------------------------------------- kube-state-metrics
# Collectors that would hold Secret data or ConfigMap data (security-privacy skill).
KSM_FORBIDDEN_COLLECTORS = {"secrets", "configmaps"}


def find(docs: list[dict[str, Any]], kind: str, name: str) -> dict[str, Any] | None:
    for d in docs:
        if d.get("kind") == kind and (d.get("metadata") or {}).get("name") == name:
            return d
    return None


def pod_spec(doc: dict[str, Any]) -> dict[str, Any]:
    return ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}


def check_ksm(paths: list[str]) -> list[str]:
    """Every render with kube-state-metrics: --resources is explicit and holds neither secrets nor
    configmaps; the ClusterRole grants list and watch on exactly those resources and nothing else."""
    problems: list[str] = []
    seen = 0
    for path in paths:
        docs = load_docs(path)
        dep = find(docs, "Deployment", "kubepulse-kube-state-metrics")
        role = find(docs, "ClusterRole", "kubepulse-kube-state-metrics")
        if dep is None and role is None:
            continue
        seen += 1
        where = Path(path).name
        if dep is None or role is None:
            problems.append(f"{where}: kube-state-metrics Deployment and ClusterRole must come together")
            continue
        args = pod_spec(dep)["containers"][0].get("args") or []
        res_args = [a for a in args if str(a).startswith("--resources=")]
        if len(res_args) != 1:
            problems.append(f"{where}: kube-state-metrics needs exactly one explicit --resources= (its default enables secrets)")
            continue
        collectors = set(res_args[0].split("=", 1)[1].split(","))
        for bad in sorted(collectors & KSM_FORBIDDEN_COLLECTORS):
            problems.append(f"{where}: kube-state-metrics collector {bad!r} is enabled")
        if not any(str(a).startswith("--metric-denylist=") and "kube_secret_" in str(a) for a in args):
            problems.append(f"{where}: kube-state-metrics lacks --metric-denylist for kube_secret_*")
        granted: set[str] = set()
        for i, rule in enumerate(role.get("rules") or []):
            if sorted(rule.get("verbs") or []) != ["list", "watch"]:
                problems.append(f"{where}: kube-state-metrics rules[{i}] verbs {rule.get('verbs')} (only list, watch)")
            for res in rule.get("resources") or []:
                if res in KSM_FORBIDDEN_COLLECTORS:
                    problems.append(f"{where}: kube-state-metrics ClusterRole grants {res!r}")
                granted.add(res)
        if granted != collectors:
            problems.append(
                f"{where}: kube-state-metrics RBAC {sorted(granted)} differs from --resources {sorted(collectors)}"
            )
    if seen == 0:
        problems.append("no render contains kube-state-metrics (wrong input?)")
    elif not problems:
        print(f"chart_checks: ksm: {seen} render(s): explicit --resources, no secrets or configmaps, RBAC matches")
    return problems


# --------------------------------------------------------------------------- pinned third-party images
PINNED_CONTAINERS = {
    ("StatefulSet", "kubepulse-vm", "victoriametrics"),
    ("Deployment", "kubepulse-kube-state-metrics", "kube-state-metrics"),
    ("DaemonSet", "kubepulse-agent", "otelcol"),
}
DIGEST = re.compile(r"@sha256:[a-f0-9]{64}$")


def check_pinned_images(paths: list[str]) -> list[str]:
    problems: list[str] = []
    found: set[str] = set()
    for path in paths:
        for doc in load_docs(path):
            name = (doc.get("metadata") or {}).get("name")
            for c in pod_spec(doc).get("containers") or []:
                if (doc.get("kind"), name, c.get("name")) in PINNED_CONTAINERS:
                    found.add(c["name"])
                    if not DIGEST.search(str(c.get("image", ""))):
                        problems.append(f"{Path(path).name}: {name}/{c['name']} image {c.get('image')!r} is not pinned by digest")
                    if c.get("imagePullPolicy") != "IfNotPresent":
                        problems.append(f"{Path(path).name}: {name}/{c['name']} must use imagePullPolicy IfNotPresent")
    missing = {c for _, _, c in PINNED_CONTAINERS} - found
    if missing:
        problems.append(f"no render contains {sorted(missing)} (wrong input?)")
    elif not problems:
        print(f"chart_checks: pinned-images: {', '.join(sorted(found))} pinned by digest")
    return problems


# --------------------------------------------------------------------------- LLM provider key
LLM_KEY_DIR = "/etc/kubepulse/llm"


def check_llm_key(rendered: str, secret: str) -> list[str]:
    problems: list[str] = []
    core = find(load_docs(rendered), "Deployment", "kubepulse-core")
    if core is None:
        return ["no kubepulse-core Deployment"]
    spec = pod_spec(core)
    vols = {v["name"]: v for v in spec.get("volumes") or []}
    mounts = [m for c in spec.get("containers") or [] for m in c.get("volumeMounts") or [] if m.get("mountPath") == LLM_KEY_DIR]
    if secret == "-":
        if mounts:
            problems.append(f"{LLM_KEY_DIR} is mounted although remediation.provider.apiKeySecret is empty")
    else:
        if len(mounts) != 1:
            return [f"expected one mount at {LLM_KEY_DIR}, found {len(mounts)}"]
        m = mounts[0]
        if not m.get("readOnly"):
            problems.append(f"{LLM_KEY_DIR} must be mounted read-only")
        if m.get("subPath"):
            problems.append(f"{LLM_KEY_DIR} must not use subPath (the kubelet would not refresh a rotated key)")
        src = (vols.get(m["name"]) or {}).get("secret") or {}
        if src.get("secretName") != secret:
            problems.append(f"{LLM_KEY_DIR} comes from secret {src.get('secretName')!r}, expected {secret!r}")
        if src.get("items") != [{"key": "apiKey", "path": "apiKey"}]:
            problems.append(f"{LLM_KEY_DIR}: the Secret volume must project exactly key apiKey to the file apiKey")
    if not problems:
        state = f"mounts secret {secret} key apiKey at {LLM_KEY_DIR}/apiKey" if secret != "-" else "no key mount"
        print(f"chart_checks: llm-key: core {state}")
    return problems


# --------------------------------------------------------------------------- Git host token (PR mode)
GITOPS_TOKEN_DIR = "/etc/kubepulse/gitops"
GITOPS_READ_GROUPS = {
    "argoproj.io": ["applications"],
    "kustomize.toolkit.fluxcd.io": ["kustomizations"],
    "source.toolkit.fluxcd.io": ["gitrepositories"],
}


def check_gitops_token(rendered: str, secret: str) -> list[str]:
    """`remediation.gitops.tokenSecret`: core mounts key token read-only at /etc/kubepulse/gitops/token
    (no subPath, so a rotated token reaches the file). With "-": no mount. Also: core's ClusterRole
    reads Argo CD Applications, Flux Kustomizations and GitRepositories only in pull-request mode,
    read-only."""
    problems: list[str] = []
    docs = load_docs(rendered)
    core = find(docs, "Deployment", "kubepulse-core")
    if core is None:
        return ["no kubepulse-core Deployment"]
    spec = pod_spec(core)
    vols = {v["name"]: v for v in spec.get("volumes") or []}
    mounts = [
        m for c in spec.get("containers") or [] for m in c.get("volumeMounts") or [] if m.get("mountPath") == GITOPS_TOKEN_DIR
    ]
    role = find(docs, "ClusterRole", "kubepulse-core") or {}
    granted = {
        (group, res): rule.get("verbs")
        for rule in role.get("rules") or []
        for group in rule.get("apiGroups") or []
        for res in rule.get("resources") or []
    }
    gitops_rules = {k: v for k, v in granted.items() if k[0] in GITOPS_READ_GROUPS}
    if secret == "-":
        if mounts:
            problems.append(f"{GITOPS_TOKEN_DIR} is mounted although remediation.gitops.tokenSecret is empty")
        if gitops_rules:
            problems.append(f"core reads GitOps objects outside pull-request mode: {sorted(gitops_rules)}")
    else:
        if len(mounts) != 1:
            return [f"expected one mount at {GITOPS_TOKEN_DIR}, found {len(mounts)}"]
        m = mounts[0]
        if not m.get("readOnly"):
            problems.append(f"{GITOPS_TOKEN_DIR} must be mounted read-only")
        if m.get("subPath"):
            problems.append(f"{GITOPS_TOKEN_DIR} must not use subPath (the kubelet would not refresh a rotated token)")
        src = (vols.get(m["name"]) or {}).get("secret") or {}
        if src.get("secretName") != secret:
            problems.append(f"{GITOPS_TOKEN_DIR} comes from secret {src.get('secretName')!r}, expected {secret!r}")
        if src.get("items") != [{"key": "token", "path": "token"}]:
            problems.append(f"{GITOPS_TOKEN_DIR}: the Secret volume must project exactly key token to the file token")
        for group, resources in GITOPS_READ_GROUPS.items():
            for res in resources:
                verbs = gitops_rules.get((group, res))
                if verbs is None:
                    problems.append(f"pull-request mode: core cannot read {res}.{group}")
                elif sorted(verbs) != ["get", "list", "watch"]:
                    problems.append(f"pull-request mode: {res}.{group} must be read-only, got {verbs}")
        extra = set(gitops_rules) - {(g, r) for g, rs in GITOPS_READ_GROUPS.items() for r in rs}
        if extra:
            problems.append(f"pull-request mode grants more than the tracking objects: {sorted(extra)}")
    if not problems:
        state = (
            f"mounts secret {secret} key token at {GITOPS_TOKEN_DIR}/token; reads the GitOps tracking objects"
            if secret != "-"
            else "no token mount, no GitOps object access"
        )
        print(f"chart_checks: gitops-token: core {state}")
    return problems


# --------------------------------------------------------------------------- in-cluster model
# The expected values are written out here on purpose, independent of templates/_localmodel.tpl
# (Hugging Face API, 2026-12-16 and 2026-12-28; config.md, Chart-only values). 3B is never a preset.
# After the alias: the server's memory (request, limit), the size of the volume, and how many minutes the
# server may take to load the file.
LLM_IMAGE = "ghcr.io/ggml-org/llama.cpp:server-b13360@sha256:7a29ee87450829dc927eca94657029b1a62c951acadc4587c91a786b6e7a2c5a"
LLM_PRESETS = {
    "tiny": (
        "Qwen/Qwen2.5-0.5B-Instruct-GGUF", "9217f5db79a29953eb74d5343926648285ec7e67",
        "qwen2.5-0.5b-instruct-q4_k_m.gguf", "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db",
        "qwen2.5-0.5b-instruct", ("3Gi", "3Gi"), "5Gi", 10,
    ),
    "default": (
        "Qwen/Qwen2.5-1.5B-Instruct-GGUF", "91cad51170dc346986eccefdc2dd33a9da36ead9",
        "qwen2.5-1.5b-instruct-q4_k_m.gguf", "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e",
        "qwen2.5-1.5b-instruct", ("3Gi", "3Gi"), "5Gi", 10,
    ),
    "better": (
        "Qwen/Qwen2.5-1.5B-Instruct-GGUF", "91cad51170dc346986eccefdc2dd33a9da36ead9",
        "qwen2.5-1.5b-instruct-q8_0.gguf", "d7efb072e7724d25048a4fda0a3e10b04bdef5d06b1403a1c93bd9f1240a63c8",
        "qwen2.5-1.5b-instruct-q8_0", ("3Gi", "3Gi"), "5Gi", 10,
    ),
    "large": (
        "bartowski/Qwen2.5-7B-Instruct-GGUF", "8911e8a47f92bac19d6f5c64a2e2095bd2f7d031",
        "Qwen2.5-7B-Instruct-Q4_K_M.gguf", "65b8fcd92af6b4fefa935c625d1ac27ea29dcb6ee14589c55a8f115ceaaa1423",
        "qwen2.5-7b-instruct", ("5632Mi", "7Gi"), "10Gi", 30,
    ),
}
LLM_CUSTOM = (
    "https://example.org/models/custom.gguf", "a" * 64, "model.gguf", "custom-model", ("7Gi", "7Gi"), "5Gi", 30,
)
LLM_OBJECTS = (
    ("Deployment", "kubepulse-llm"),
    ("Service", "kubepulse-llm"),
    ("PersistentVolumeClaim", "kubepulse-llm-models"),
    ("Secret", "kubepulse-llm-key"),
    ("NetworkPolicy", "kubepulse-llm"),
)


def container(spec: dict[str, Any], name: str, init: bool = False) -> dict[str, Any]:
    key = "initContainers" if init else "containers"
    return next((c for c in spec.get(key) or [] if c.get("name") == name), {})


def check_localmodel(rendered: str, mode: str) -> list[str]:
    """MODE off: nothing of the in-cluster model renders. MODE on:<preset>|on:custom: the Deployment,
    its non-root securityContext, the pinned image, the verified download, the key mounts, the
    NetworkPolicies and core's wiring."""
    docs = load_docs(rendered)
    problems: list[str] = []
    core = find(docs, "Deployment", "kubepulse-core")
    cm = find(docs, "ConfigMap", "kubepulse-core-config")
    if core is None or cm is None:
        return ["no kubepulse-core Deployment or ConfigMap"]
    config = yaml.safe_load(cm["data"]["config.yaml"])
    if "localModel" in (config.get("remediation") or {}):
        problems.append("remediation.localModel leaked into core's config (core would refuse to start)")
    if mode == "off":
        for kind, name in LLM_OBJECTS:
            if find(docs, kind, name) is not None:
                problems.append(f"{kind}/{name} renders although remediation.localModel.enabled is false")
        if (config["remediation"]["provider"]["baseUrl"], config["remediation"]["provider"]["apiKeySecret"]) != (
            "http://ollama.kubepulse-system.svc:11434/v1", ""
        ):
            problems.append("the provider is not the chart default while the local model is off")
        if not problems:
            print("chart_checks: localmodel: off renders nothing and leaves the provider alone")
        return problems
    if not mode.startswith("on:"):
        return [f"unknown mode {mode!r}"]
    which = mode[3:]
    provider_timeout = config["remediation"]["provider"].get("timeoutSeconds")
    if provider_timeout != 300:
        problems.append(f"core's provider timeoutSeconds is {provider_timeout!r}, want localModel.timeoutSeconds 300")
    if which == "custom":
        url, sha, file, alias, memory, storage, minutes = LLM_CUSTOM
    elif which in LLM_PRESETS:
        repo, commit, file, sha, alias, memory, storage, minutes = LLM_PRESETS[which]
        url = f"https://huggingface.co/{repo}/resolve/{commit}/{file}"
    else:
        return [f"unknown preset {which!r}"]
    objs = {}
    for kind, name in LLM_OBJECTS:
        objs[kind] = find(docs, kind, name)
        if objs[kind] is None:
            problems.append(f"{kind}/{name} is missing")
    if problems:
        return problems
    dep = objs["Deployment"]
    spec = pod_spec(dep)
    if dep["spec"].get("replicas") != 1 or (dep["spec"].get("strategy") or {}).get("type") != "Recreate":
        problems.append("the model server must be one replica with the Recreate strategy")
    psc = spec.get("securityContext") or {}
    if not (psc.get("runAsNonRoot") is True and psc.get("runAsUser") == 65532 and psc.get("fsGroup") == 65532):
        problems.append("the pod must run as non-root UID 65532 (the upstream image runs as root)")
    if (psc.get("seccompProfile") or {}).get("type") != "RuntimeDefault":
        problems.append("seccompProfile must be RuntimeDefault")
    if spec.get("automountServiceAccountToken") is not False:
        problems.append("the model server needs no ServiceAccount token")
    srv, init = container(spec, "llama-server"), container(spec, "fetch-model", init=True)
    for who, c in (("llama-server", srv), ("fetch-model", init)):
        if c.get("image") != LLM_IMAGE:
            problems.append(f"{who}: image {c.get('image')!r}, expected the pinned {LLM_IMAGE}")
        sc = c.get("securityContext") or {}
        if not (
            sc.get("readOnlyRootFilesystem") is True
            and sc.get("allowPrivilegeEscalation") is False
            and (sc.get("capabilities") or {}).get("drop") == ["ALL"]
            and not sc.get("privileged")
        ):
            problems.append(f"{who}: securityContext must be read-only root, no escalation, drop ALL")
        if (c.get("resources") or {}).get("limits", {}).get("memory") is None:
            problems.append(f"{who}: no memory limit")
    got = tuple((srv.get("resources") or {}).get(k, {}).get("memory") for k in ("requests", "limits"))
    if got != memory:
        # A request below real use can place the pod where the memory is not free, and then it is killed.
        problems.append(f"llama-server memory request and limit are {got}, expected {memory}")
    size = objs["PersistentVolumeClaim"]["spec"]["resources"]["requests"]["storage"]
    if size != storage:
        problems.append(f"the model volume is {size}, expected {storage}")
    args = [str(a) for a in srv.get("args") or []]

    def flag(name: str) -> str | None:
        return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else None

    for name, want in (
        ("--model", f"/models/{file}"), ("--alias", alias), ("--host", "0.0.0.0"), ("--port", "8080"),
        ("--parallel", "1"), ("--ctx-size", "12288"), ("--api-key-file", "/etc/kubepulse/llm-key/apiKey"),
        # Without it the server keeps old prompts in memory, up to 8192 MiB: more than its limit.
        ("--cache-ram", "0"),
        # Without it the file is memory-mapped: near the limit the kernel drops its pages, and the server
        # reads them from the disk again for every word instead of failing.
        ("--load-mode", "none"),
    ):
        if flag(name) != want:
            problems.append(f"llama-server {name} is {flag(name)!r}, expected {want!r}")
    if "--api-key" in args:
        problems.append("llama-server must read its key from a file (--api-key-file), never an argument")
    env = {e["name"]: e.get("value") for e in init.get("env") or []}
    for name, want in (("MODEL_URL", url), ("MODEL_SHA256", sha), ("MODEL_FILE", file)):
        if env.get(name) != want:
            problems.append(f"fetch-model {name} is {env.get(name)!r}, expected {want!r}")
    if not str(env.get("MODEL_URL", "")).startswith("https://"):
        problems.append("fetch-model URL must be https")
    script = "\n".join(str(a) for a in init.get("args") or [])
    for needle in ("sha256sum", "--proto '=https'", "exit 1"):
        if needle not in script:
            problems.append(f"fetch-model script lacks {needle!r}")
    if "MODEL_URL" in script and "${MODEL_URL}" not in script:
        problems.append("fetch-model must take the URL from its environment")
    mounts = {m["name"]: m for m in srv.get("volumeMounts") or []}
    if not (mounts.get("models", {}).get("readOnly") and mounts.get("api-key", {}).get("readOnly")):
        problems.append("llama-server mounts the model and the key read-only")
    startup = srv.get("startupProbe") or {}
    if startup.get("httpGet", {}).get("path") != "/health":
        problems.append("llama-server needs a startup probe on /health")
    if startup.get("periodSeconds", 0) * startup.get("failureThreshold", 0) != minutes * 60:
        problems.append(f"the startup probe does not give the server {minutes} minutes to load the model")
    for probe in ("readinessProbe", "livenessProbe"):
        if (srv.get(probe) or {}).get("httpGet", {}).get("path") != "/health":
            problems.append(f"llama-server needs a {probe} on /health")
    key_src = next((v for v in spec.get("volumes") or [] if v["name"] == "api-key"), {}).get("secret") or {}
    if key_src.get("secretName") != "kubepulse-llm-key" or key_src.get("items") != [{"key": "apiKey", "path": "apiKey"}]:
        problems.append("the server's key must come from Secret kubepulse-llm-key, key apiKey")
    if "apiKey" not in (objs["Secret"].get("data") or {}) or len(objs["Secret"]["data"]) != 1:
        problems.append("Secret kubepulse-llm-key must hold exactly the key apiKey")
    port = (objs["Service"]["spec"].get("ports") or [{}])[0].get("port")
    if port != 8080:
        problems.append(f"Service kubepulse-llm port {port}, expected 8080")
    pol = objs["NetworkPolicy"]["spec"]
    ing = pol.get("ingress") or []
    if len(ing) != 1 or rule_ports(ing[0]) != {8080} or not all(selects(p, "core") for p in ing[0].get("from") or [None]):
        problems.append("kubepulse-llm ingress must be 8080 from core only")
    egress_ports = set().union(*(rule_ports(r) for r in pol.get("egress") or [{}]))
    if egress_ports != {53, 443} or any(r.get("to") for r in pol.get("egress") or []):
        problems.append(f"kubepulse-llm egress must be DNS and 443 only, got {sorted(egress_ports)}")
    # core: provider rendered, key mounted from the generated Secret, egress to the llm pods only
    prov = config["remediation"]["provider"]
    want_prov = {"baseUrl": "http://kubepulse-llm.kubepulse-system.svc:8080/v1", "model": alias, "apiKeySecret": "kubepulse-llm-key"}
    for k, v in want_prov.items():
        if prov.get(k) != v:
            problems.append(f"core provider.{k} is {prov.get(k)!r}, expected {v!r}")
    problems.extend(check_llm_key(rendered, "kubepulse-llm-key"))
    netpol = find(docs, "NetworkPolicy", "kubepulse-core")
    core_out = ((netpol or {}).get("spec") or {}).get("egress") or []
    to_llm = [r for r in core_out if r.get("to") and all(selects(p, "llm") for p in r["to"])]
    if len(to_llm) != 1 or rule_ports(to_llm[0]) != {8080}:
        problems.append("kubepulse-core: expected one egress rule to the llm pods on 8080")
    for r in core_out:
        if r.get("to") and any("ipBlock" in p for p in r["to"]) and 8080 in rule_ports(r):
            problems.append("kubepulse-core: port 8080 must not be opened to any address for the in-cluster model")
    if not problems:
        print(f"chart_checks: localmodel: {which}: pinned image, non-root, verified download of {file}, key and policies wired")
    return problems


def check_provider_address(rendered: str, mode: str, minutes: str) -> list[str]:
    """`remediation.provider.address` reaches core, also when the chart renders the provider itself."""
    cm = find(load_docs(rendered), "ConfigMap", "kubepulse-core-config")
    if cm is None:
        return ["no kubepulse-core-config ConfigMap"]
    provider = yaml.safe_load(cm["data"]["config.yaml"])["remediation"]["provider"]
    want = {"mode": mode, "maxStaleMinutes": int(minutes)}
    if provider.get("address") != want:
        return [f"core's provider.address is {provider.get('address')!r}, expected {want}"]
    print(f"chart_checks: provider-address: {want} for {provider['baseUrl']}")
    return []


# --------------------------------------------------------------------------- network policies (bundled)
def selects(peer: dict[str, Any], component: str) -> bool:
    return ((peer.get("podSelector") or {}).get("matchLabels") or {}).get("app.kubernetes.io/component") == component


def rule_ports(rule: dict[str, Any]) -> set[int]:
    return {int(p["port"]) for p in rule.get("ports") or []}


def check_netpols(rendered: str) -> list[str]:
    """Bundled render: core denies ingress except VictoriaMetrics on 8081 and restricts egress;
    VictoriaMetrics admits 8428 only from core, the agent pods and ipBlocks; kube-state-metrics
    admits 8080 only from VictoriaMetrics."""
    problems: list[str] = []
    docs = load_docs(rendered)
    pols = {(d["metadata"]["name"]): d["spec"] for d in docs if d.get("kind") == "NetworkPolicy"}
    want = {"kubepulse-core": "core", "kubepulse-vm": "victoriametrics", "kubepulse-kube-state-metrics": "kube-state-metrics"}
    for name, component in want.items():
        spec = pols.get(name)
        if spec is None:
            problems.append(f"NetworkPolicy {name} is missing")
            continue
        if ((spec.get("podSelector") or {}).get("matchLabels") or {}).get("app.kubernetes.io/component") != component:
            problems.append(f"{name}: podSelector does not select {component}")
        if set(spec.get("policyTypes") or []) != {"Ingress", "Egress"}:
            problems.append(f"{name}: policyTypes must be Ingress and Egress")
        for i, rule in enumerate(spec.get("ingress") or []):
            if not rule.get("from") or not rule.get("ports"):
                problems.append(f"{name}: ingress[{i}] needs both from and ports")
        for i, rule in enumerate(spec.get("egress") or []):
            if not rule.get("ports"):
                problems.append(f"{name}: egress[{i}] allows every port")
    if problems:
        return problems
    for rule in pols["kubepulse-vm"].get("ingress") or []:
        if rule_ports(rule) != {8428}:
            problems.append(f"kubepulse-vm: ingress on ports {sorted(rule_ports(rule))}, only 8428 expected")
        for peer in rule["from"]:
            ok = selects(peer, "core") or "ipBlock" in peer or (
                selects(peer, "agent")
                and ((peer.get("namespaceSelector") or {}).get("matchLabels") or {}).get("kubernetes.io/metadata.name")
                == "kubepulse-agent"
            )
            if not ok:
                problems.append(f"kubepulse-vm: unexpected ingress peer {peer}")
    for rule in pols["kubepulse-kube-state-metrics"].get("ingress") or []:
        if rule_ports(rule) != {8080} or not all(selects(p, "victoriametrics") for p in rule["from"]):
            problems.append("kubepulse-kube-state-metrics: ingress must be 8080 from VictoriaMetrics only")
    core_in = pols["kubepulse-core"].get("ingress") or []
    if any(not all(selects(p, "victoriametrics") for p in r["from"]) or rule_ports(r) != {8081} for r in core_in):
        problems.append("kubepulse-core: without dashboard ingress, only VictoriaMetrics on 8081 may connect")
    core_out = pols["kubepulse-core"].get("egress") or []
    if not any(r.get("to") and all(selects(p, "victoriametrics") for p in r["to"]) and rule_ports(r) == {8428} for r in core_out):
        problems.append("kubepulse-core: no egress rule to VictoriaMetrics on 8428")
    # Egress: only the DNS rule (53, which may be a link-local node-local cache) and the API-server rule
    # (443/6443, no `to`: metadata endpoints serve on port 80) have no `to`. Every other rule with an
    # any-address ipBlock must also carry a namespaceSelector peer (an ipBlock does not match pod or
    # node IPs on every CNI, for example Cilium) and except the link-local ranges, so a URL without
    # a port cannot open port 80 to the cloud metadata service (169.254.169.254).
    saw_api = False
    for i, rule in enumerate(core_out):
        ports = rule_ports(rule)
        if not rule.get("to"):
            if ports == {53}:
                continue
            if ports == {443, 6443}:
                saw_api = True
                continue
            problems.append(f"kubepulse-core: egress[{i}] on {sorted(ports)} is open to every address")
            continue
        if ports & {443, 6443}:
            problems.append(f"kubepulse-core: egress[{i}] puts the API-server ports in a rule with a `to`")
        blocks = [p.get("ipBlock") or {} for p in rule["to"]]
        any_v4 = [b for b in blocks if b.get("cidr") == "0.0.0.0/0"]
        any_v6 = [b for b in blocks if b.get("cidr") == "::/0"]
        for b in any_v4:
            if "169.254.0.0/16" not in (b.get("except") or []):
                problems.append(f"kubepulse-core: egress[{i}] ipBlock 0.0.0.0/0 does not except 169.254.0.0/16")
        for b in any_v6:
            if "fe80::/10" not in (b.get("except") or []):
                problems.append(f"kubepulse-core: egress[{i}] ipBlock ::/0 does not except fe80::/10")
        if (any_v4 or any_v6) and not any(p.get("namespaceSelector") == {} and "podSelector" not in p for p in rule["to"]):
            problems.append(
                f"kubepulse-core: egress[{i}] has an any-address ipBlock but no `namespaceSelector: {{}}` peer "
                "(in-cluster pods would be unreachable on CNIs that do not match pod IPs with ipBlock)"
            )
    if not saw_api:
        problems.append("kubepulse-core: no egress rule without `to` for the API server (443, 6443)")
    if not problems:
        print("chart_checks: netpols: core, VictoriaMetrics and kube-state-metrics admit only their clients")
    return problems


# --------------------------------------------------------------------------- VictoriaMetrics auth
def check_vm_auth(rendered: str, expect: str) -> list[str]:
    """Bundled render. EXPECT: on (basic auth and admin keys from the Secret, by environment variable,
    never a literal; otelcol and core authenticate with it; the Secret exists in both namespaces with
    the same password) or off (no auth flags, no Secret). Never prints a value from the Secret."""
    problems: list[str] = []
    docs = load_docs(rendered)
    vm = find(docs, "StatefulSet", "kubepulse-vm")
    secrets = [d for d in docs if d.get("kind") == "Secret" and d["metadata"]["name"] == "kubepulse-vm-auth"]
    if vm is None:
        return ["no kubepulse-vm StatefulSet"]
    ctr = pod_spec(vm)["containers"][0]
    args = [str(a) for a in ctr.get("args") or []]
    flags = {a.split("=", 1)[0] for a in args}
    if expect == "off":
        if secrets:
            problems.append("kubepulse-vm-auth Secret rendered with platform.metricsAuth off")
        if flags & {"-httpAuth.username", "-httpAuth.password", "-deleteAuthKey"}:
            problems.append("VictoriaMetrics auth flags set with platform.metricsAuth off")
        return problems
    need = {"-httpAuth.username", "-httpAuth.password", "-deleteAuthKey", "-snapshotAuthKey"}
    for flag in sorted(need - flags):
        problems.append(f"VictoriaMetrics lacks {flag}")
    for a in args:
        if "=" in a and a.split("=", 1)[0].endswith(("password", "AuthKey")) and not a.split("=", 1)[1].startswith("%{"):
            problems.append(f"VictoriaMetrics flag {a.split('=', 1)[0]} carries a literal value, not %{{ENV}}")
    if sorted(s["metadata"]["namespace"] for s in secrets) != ["kubepulse-agent", "kubepulse-system"]:
        problems.append("kubepulse-vm-auth Secret must exist in kubepulse-system and kubepulse-agent")
    elif len({s["data"]["password"] for s in secrets}) != 1 or len({s["data"]["adminKey"] for s in secrets}) != 1:
        problems.append("kubepulse-vm-auth differs between the two namespaces")
    elif any(len(base64.b64decode(s["data"]["password"])) < 32 for s in secrets):
        problems.append("kubepulse-vm-auth password shorter than 32 characters")
    ds = find(docs, "DaemonSet", "kubepulse-agent")
    cm = find(docs, "ConfigMap", "kubepulse-otelcol")
    if ds is None or cm is None:
        problems.append("no agent DaemonSet or otelcol ConfigMap to check")
    else:
        otel = next((c for c in pod_spec(ds)["containers"] if c["name"] == "otelcol"), {})
        env = {e["name"]: e for e in otel.get("env") or []}
        for name in ("VM_HTTP_USERNAME", "VM_HTTP_PASSWORD"):
            ref = ((env.get(name) or {}).get("valueFrom") or {}).get("secretKeyRef") or {}
            if ref.get("name") != "kubepulse-vm-auth":
                problems.append(f"otelcol env {name} is not from the Secret kubepulse-vm-auth")
        cfg = yaml.safe_load(cm["data"]["config.yaml"])
        rw = (cfg.get("exporters") or {}).get("prometheus_remote_write") or {}
        if ((rw.get("http") or {}).get("auth") or {}).get("authenticator") != "basicauth/vm":
            problems.append("otelcol remote write does not use the basicauth/vm authenticator")
        if "basicauth/vm" not in (cfg.get("service") or {}).get("extensions", []):
            problems.append("basicauth/vm is not enabled in service.extensions")
        client = ((cfg.get("extensions") or {}).get("basicauth/vm") or {}).get("client_auth") or {}
        if not all(str(client.get(k, "")).startswith("${env:") for k in ("username", "password")):
            problems.append("otelcol basicauth client_auth must read username and password from the environment")
    dep = find(docs, "Deployment", "kubepulse-core")
    cargs = [str(a) for a in pod_spec(dep)["containers"][0].get("args") or []] if dep else []
    if "--metrics-auth-dir" not in cargs:
        problems.append("core is not started with --metrics-auth-dir")
    if not problems:
        print("chart_checks: vm-auth: basic auth and admin keys from env, otelcol and core authenticate, Secrets match")
    return problems


# --------------------------------------------------------------------------- cpuLimit
def check_cpu_limit(rendered: str) -> list[str]:
    """Render with cpuLimit and memoryLimit set on every resources block (markers 777m and 777Mi): every container
    the chart renders for them (core, agent, otelcol, canary, VictoriaMetrics) has these limits, requests unchanged."""
    problems: list[str] = []
    docs = load_docs(rendered)
    seen = 0
    for kind, name, ctr in (
        ("Deployment", "kubepulse-core", "core"),
        ("DaemonSet", "kubepulse-agent", "agent"),
        ("DaemonSet", "kubepulse-agent", "otelcol"),
        ("DaemonSet", "kubepulse-canary", "canary"),
        ("StatefulSet", "kubepulse-vm", "victoriametrics"),
    ):
        obj = find(docs, kind, name)
        container = next((c for c in pod_spec(obj)["containers"] if c["name"] == ctr), None) if obj else None
        if container is None:
            problems.append(f"{kind}/{name} container {ctr} not found")
            continue
        seen += 1
        res = container.get("resources") or {}
        for what, marker in (("cpu", "777m"), ("memory", "777Mi")):
            limit = (res.get("limits") or {}).get(what)
            if limit != marker:
                problems.append(f"{name}/{ctr}: {what} limit {limit!r}, expected {marker} ({what}Limit ignored)")
            if (res.get("requests") or {}).get(what) == marker:
                problems.append(f"{name}/{ctr}: {what}Limit leaked into the request")
    if not problems:
        print(f"chart_checks: cpu-limit: cpuLimit and memoryLimit honoured in {seen} containers")
    return problems


# --------------------------------------------------------------------------- otelcol sidecar config
def check_otelcol(rendered: str, mode: str) -> list[str]:
    """The sidecar config of one render. MODE: bundled (remote write to the bundled store), remote-write
    (existing Prometheus with remoteWriteUrl) or scrape (existing Prometheus without it)."""
    problems: list[str] = []
    docs = load_docs(rendered)
    cm = find(docs, "ConfigMap", "kubepulse-otelcol")
    ds = find(docs, "DaemonSet", "kubepulse-agent")
    if cm is None or ds is None:
        return ["no kubepulse-otelcol ConfigMap or agent DaemonSet"]
    cfg = yaml.safe_load(cm["data"]["config.yaml"])
    recv, exp, svc = cfg.get("receivers") or {}, cfg.get("exporters") or {}, cfg.get("service") or {}
    jobs = {j["job_name"]: j for j in recv.get("prometheus", {}).get("config", {}).get("scrape_configs", [])}
    agent_targets = [t for sc in (jobs.get("kubepulse-agent") or {}).get("static_configs", []) for t in sc.get("targets", [])]
    if agent_targets != ["127.0.0.1:9469"]:
        problems.append(f"prometheus receiver must scrape the agent at 127.0.0.1:9469, got {agent_targets}")
    ks = recv.get("kubelet_stats") or {}
    if ks.get("auth_type") != "serviceAccount":
        problems.append("kubelet_stats must use auth_type serviceAccount")
    if ks.get("insecure_skip_verify") is not False:
        problems.append("kubelet_stats must verify the kubelet certificate by default (insecure_skip_verify: false)")
    names = {"prometheus_remote_write", "prometheus"}
    pipeline = (svc.get("pipelines") or {}).get("metrics") or {}
    if pipeline.get("receivers") != ["prometheus", "kubelet_stats"]:
        problems.append(f"metrics pipeline receivers {pipeline.get('receivers')}")
    if (pipeline.get("processors") or [None])[0] != "memory_limiter":
        problems.append("memory_limiter must be the first processor")
    # The collector's own data is bounded by what the container reserves, not by its (higher) limit.
    otelcol = container(pod_spec(ds), "otelcol") or {}
    reserved = str(((otelcol.get("resources") or {}).get("requests") or {}).get("memory"))
    limiter = (cfg.get("processors") or {}).get("memory_limiter") or {}
    if reserved.endswith("Mi"):
        share = int(reserved.removesuffix("Mi")) * 80 // 100
        gomemlimit = next((e.get("value") for e in otelcol.get("env") or [] if e.get("name") == "GOMEMLIMIT"), None)
        if limiter.get("limit_mib") != share or gomemlimit != f"{share}MiB":
            problems.append(f"memory_limiter ({limiter}) and GOMEMLIMIT ({gomemlimit}) must be 80% of the request, {share} MiB")
    if mode in ("bundled", "remote-write"):
        prw = exp.get("prometheus_remote_write") or {}
        endpoint = (prw.get("http") or {}).get("endpoint")
        # With the store-endpoint init container (collection.storeAddress.mode auto) the endpoint is the
        # file it writes; otherwise the literal Service URL (check_store_endpoint checks the rest).
        resolved = bool(container(pod_spec(ds), "store-endpoint", init=True))
        want = STORE_ENDPOINT_REF if resolved else BUNDLED_REMOTE_WRITE_URL
        if mode == "bundled" and endpoint != want:
            problems.append(f"bundled mode must remote-write to {want}, got {endpoint}")
        if mode == "remote-write" and not str(endpoint or "").startswith("http"):
            problems.append(f"remote-write mode needs an http(s) endpoint, got {endpoint}")
        wal = (prw.get("wal") or {}).get("directory", "")
        if not str(wal).startswith("/var/lib/kubepulse/"):
            problems.append(f"the remote-write WAL must live under /var/lib/kubepulse (queueDir), got {wal!r}")
        if (prw.get("retry_on_failure") or {}).get("enabled") is not True:
            problems.append("retry_on_failure must be enabled")
        if "sending_queue" in prw:
            problems.append("prometheus_remote_write does not support sending_queue in the pinned collector")
        if pipeline.get("exporters") != ["prometheus_remote_write"]:
            problems.append(f"pipeline exporters {pipeline.get('exporters')}")
    elif mode == "scrape":
        if pipeline.get("exporters") != ["prometheus"] or "prometheus_remote_write" in exp:
            problems.append("without remoteWriteUrl the sidecar must expose the prometheus exporter only")
    else:
        return [f"unknown mode {mode!r}"]
    if set(exp) - names:
        problems.append(f"unexpected exporters {sorted(set(exp) - names)}")
    for c in pod_spec(ds).get("containers") or []:
        if c.get("name") == "otelcol":
            mounts = {m["mountPath"] for m in c.get("volumeMounts") or []}
            if "/hostfs" in mounts:
                problems.append("otelcol must not mount the host root (/hostfs)")
            break
    else:
        problems.append("the agent DaemonSet has no otelcol container")
    if not problems:
        print(f"chart_checks: otelcol: {mode} configuration checked")
    return problems


# --------------------------------------------------------------------------- remote-write address
def agent_service_grants(docs: list[dict[str, Any]]) -> list[str]:
    """The Roles and ClusterRoles bound to the agent ServiceAccount that grant anything on services
    (or a services subresource), as Kind/[namespace/]name, sorted."""
    found: set[str] = set()
    for b in docs:
        if b.get("kind") not in ("RoleBinding", "ClusterRoleBinding"):
            continue
        if not any(
            s.get("kind") == "ServiceAccount" and s.get("name") == "kubepulse-agent" and s.get("namespace") == "kubepulse-agent"
            for s in b.get("subjects") or []
        ):
            continue
        ref = b.get("roleRef") or {}
        role_ns = (b.get("metadata") or {}).get("namespace") if ref.get("kind") == "Role" else None
        for r in docs:
            meta = r.get("metadata") or {}
            if r.get("kind") != ref.get("kind") or meta.get("name") != ref.get("name") or meta.get("namespace") != role_ns:
                continue
            for rule in r.get("rules") or []:
                if any(str(res) == "services" or str(res).startswith("services/") for res in rule.get("resources") or []):
                    found.add(ident(r))
    return sorted(found)


def check_store_endpoint(rendered: str, expect: str) -> list[str]:
    """EXPECT on (bundled store, collection.storeAddress.mode auto): the init container store-endpoint
    runs `resolve-remote-write` for the bundled Service with the agent's image and resources, non-root
    with a read-only root, no capabilities and no privilege escalation, and no probes; a memory emptyDir
    is mounted read-write only there and read-only in agent and otelcol; otelcol's endpoint is that
    file; the agent gets the file and the Service; a Role in kubepulse-system grants exactly get on
    services/kubepulse-vm to the agent ServiceAccount, which has no other services grant.
    EXPECT off: none of these, no ${file:} endpoint, and no services grant for the agent."""
    problems: list[str] = []
    docs = load_docs(rendered)
    ds = find(docs, "DaemonSet", "kubepulse-agent")
    spec = pod_spec(ds) if ds else {}
    init = container(spec, "store-endpoint", init=True)
    vols = {v["name"]: v for v in spec.get("volumes") or []}
    role = next(
        (d for d in docs if d.get("kind") == "Role" and d["metadata"].get("namespace") == "kubepulse-system"
         and d["metadata"]["name"] == "kubepulse-agent"),
        None,
    )
    binding = next(
        (d for d in docs if d.get("kind") == "RoleBinding" and d["metadata"].get("namespace") == "kubepulse-system"
         and d["metadata"]["name"] == "kubepulse-agent"),
        None,
    )
    cm = find(docs, "ConfigMap", "kubepulse-otelcol")
    endpoint = None
    if cm is not None:
        cfg = yaml.safe_load(cm["data"]["config.yaml"])
        endpoint = (((cfg.get("exporters") or {}).get("prometheus_remote_write") or {}).get("http") or {}).get("endpoint")
    if expect == "off":
        if init:
            problems.append("init container store-endpoint rendered")
        if "otelcol-endpoint" in vols:
            problems.append("volume otelcol-endpoint rendered")
        if role is not None or binding is not None:
            problems.append("Role or RoleBinding kubepulse-system/kubepulse-agent rendered")
        if endpoint is not None and "${file:" in str(endpoint):
            problems.append(f"otelcol endpoint {endpoint!r} reads a file")
        for c in spec.get("containers") or []:
            if any(str(e.get("name", "")).startswith("KUBEPULSE_REMOTE_WRITE_") for e in c.get("env") or []):
                problems.append(f"container {c.get('name')} has KUBEPULSE_REMOTE_WRITE_* variables")
        if grants := agent_service_grants(docs):
            problems.append(f"the agent ServiceAccount reaches services through {grants}")
        if not problems:
            print("chart_checks: store-endpoint: off (literal endpoint, no init container, no Role)")
        return problems
    if expect != "on":
        return [f"unknown expectation {expect!r}"]
    if ds is None:
        return ["no agent DaemonSet"]
    agent = container(spec, "agent")
    otel = container(spec, "otelcol")
    if not init:
        return ["no init container store-endpoint"]
    want_args = [
        "resolve-remote-write",
        "--namespace=kubepulse-system",
        "--service=kubepulse-vm",
        f"--url={BUNDLED_REMOTE_WRITE_URL}",
        f"--out={STORE_ENDPOINT_FILE}",
        "--timeout=10s",
    ]
    if [str(a) for a in init.get("args") or []] != want_args:
        problems.append(f"store-endpoint args {init.get('args')}, want {want_args}")
    if init.get("command"):
        problems.append("store-endpoint must use the image entrypoint (kubepulse-agent), not a command")
    if init.get("image") != agent.get("image"):
        problems.append("store-endpoint must use the agent image")
    sc = init.get("securityContext") or {}
    uid = sc.get("runAsUser")
    if sc.get("runAsNonRoot") is not True or not isinstance(uid, int) or uid == 0:
        problems.append(f"store-endpoint must run as non-root (runAsNonRoot true, runAsUser non-zero), got {sc}")
    if sc.get("readOnlyRootFilesystem") is not True:
        problems.append("store-endpoint must have readOnlyRootFilesystem: true")
    if sc.get("allowPrivilegeEscalation") is not False:
        problems.append("store-endpoint must have allowPrivilegeEscalation: false")
    if (sc.get("capabilities") or {}).get("drop") != ["ALL"] or (sc.get("capabilities") or {}).get("add"):
        problems.append("store-endpoint must drop ALL capabilities and add none")
    if sc.get("privileged"):
        problems.append("store-endpoint must not be privileged")
    if init.get("resources") != agent.get("resources"):
        problems.append("store-endpoint resources differ from the agent's")
    for probe in ("startupProbe", "livenessProbe", "readinessProbe"):
        if probe in init:
            problems.append(f"store-endpoint has a {probe} (it runs once)")
    if init.get("env") or init.get("envFrom"):
        problems.append("store-endpoint needs no environment (flags only)")
    mounts = {m["name"]: m for m in init.get("volumeMounts") or []}
    if set(mounts) != {"otelcol-endpoint"}:
        problems.append(f"store-endpoint mounts {sorted(mounts)}, want only otelcol-endpoint")
    elif mounts["otelcol-endpoint"].get("mountPath") != STORE_ENDPOINT_DIR or mounts["otelcol-endpoint"].get("readOnly"):
        problems.append(f"store-endpoint must mount otelcol-endpoint read-write at {STORE_ENDPOINT_DIR}")
    vol = vols.get("otelcol-endpoint") or {}
    if (vol.get("emptyDir") or {}).get("medium") != "Memory" or not (vol.get("emptyDir") or {}).get("sizeLimit"):
        problems.append(f"volume otelcol-endpoint must be a memory emptyDir with a sizeLimit, got {vol}")
    for c in (agent, otel):
        m = next((m for m in c.get("volumeMounts") or [] if m["name"] == "otelcol-endpoint"), None)
        if m is None or m.get("mountPath") != STORE_ENDPOINT_DIR or m.get("readOnly") is not True:
            problems.append(f"{c.get('name')} must mount otelcol-endpoint read-only at {STORE_ENDPOINT_DIR}")
    env = {e["name"]: e.get("value") for e in agent.get("env") or []}
    if env.get("KUBEPULSE_REMOTE_WRITE_ADDRESS_FILE") != STORE_ENDPOINT_FILE:
        problems.append("agent KUBEPULSE_REMOTE_WRITE_ADDRESS_FILE is not the address file")
    if env.get("KUBEPULSE_REMOTE_WRITE_SERVICE") != "kubepulse-system/kubepulse-vm":
        problems.append("agent KUBEPULSE_REMOTE_WRITE_SERVICE is not kubepulse-system/kubepulse-vm")
    if endpoint != STORE_ENDPOINT_REF:
        problems.append(f"otelcol endpoint {endpoint!r}, want {STORE_ENDPOINT_REF!r}")
    want_rules = [{"apiGroups": [""], "resources": ["services"], "resourceNames": ["kubepulse-vm"], "verbs": ["get"]}]
    if role is None or role.get("rules") != want_rules:
        problems.append(f"Role kubepulse-system/kubepulse-agent must grant exactly {want_rules}")
    want_ref = {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "kubepulse-agent"}
    want_subjects = [{"kind": "ServiceAccount", "name": "kubepulse-agent", "namespace": "kubepulse-agent"}]
    if binding is None or binding.get("roleRef") != want_ref or binding.get("subjects") != want_subjects:
        problems.append("RoleBinding kubepulse-system/kubepulse-agent must bind that Role to kubepulse-agent/kubepulse-agent only")
    grants = agent_service_grants(docs)
    if grants != ["Role/kubepulse-system/kubepulse-agent"]:
        problems.append(f"the agent ServiceAccount must reach services only through Role kubepulse-system/kubepulse-agent, got {grants}")
    if not problems:
        print("chart_checks: store-endpoint: on (init container, memory emptyDir, ${file:} endpoint, one-Service Role)")
    return problems


# --------------------------------------------------------------------------- workload security
# The one read-write hostPath, and the host sockets no workload may mount (AGENTS.md rule 17).
RW_HOST_PATH = "/var/lib/kubepulse"
FORBIDDEN_HOST_PATHS = ("/var/run/docker.sock", "/run/containerd", "/var/run/containerd", "/run/crio", "/var/run/crio")
# Never mounted whole (agent-protocol.md): the node root and the kubelet's state directory. The
# single files and subdirectories the spec allows beneath them stay allowed, so match exactly.
FORBIDDEN_EXACT_HOST_PATHS = ("/", "/var/lib/kubelet")


# Whose node each workload prefers (ADR-0004): pods on one node still reach each other when the routes
# between nodes are gone (S1, 2026-12-26). Core and the bundled metrics store prefer each other. The
# in-cluster model server prefers core, one way only: a large model must not pull core from the store.
NEIGHBOURS = {"core": "victoriametrics", "victoriametrics": "core", "llm": "core"}


def neighbour_problems(doc: dict[str, Any], docs: list[dict[str, Any]]) -> list[str]:
    """`doc` prefers the node of its neighbour's pods, of no others, and requires nothing."""

    def labels(d: dict[str, Any]) -> dict[str, str]:
        return (((d.get("spec") or {}).get("template") or {}).get("metadata") or {}).get("labels") or {}

    def components(selector: dict[str, str]) -> set[str]:
        """The components whose pods a term with these matchLabels selects, in the pod's own namespace."""
        pods = [labels(d) for d in docs if labels(d) and d["metadata"]["namespace"] == doc["metadata"]["namespace"]]
        return {p.get("app.kubernetes.io/component", "?") for p in pods if selector.items() <= p.items()}

    neighbour = NEIGHBOURS.get(labels(doc).get("app.kubernetes.io/component", ""), "")
    expected = components({"app.kubernetes.io/component": neighbour})  # empty when it is not rendered
    affinity = doc["spec"]["template"]["spec"].get("affinity") or {}
    pod_affinity = affinity.get("podAffinity") or {}
    preferred: set[str] = set()
    problems = []
    for entry in pod_affinity.get("preferredDuringSchedulingIgnoredDuringExecution") or []:
        term = entry.get("podAffinityTerm") or {}
        selected = components((term.get("labelSelector") or {}).get("matchLabels") or {})
        preferred |= selected
        if not selected:
            problems.append("a pod affinity selects no pod of this render")
        if term.get("topologyKey") != "kubernetes.io/hostname":
            problems.append(f"the pod affinity is per {term.get('topologyKey')}, not per node")
    if preferred != expected:
        problems.append(f"prefers the node of {sorted(preferred)}, expected {sorted(expected)}")
    if set(affinity) - {"podAffinity"} or set(pod_affinity) - {"preferredDuringSchedulingIgnoredDuringExecution"}:
        problems.append("only a preference for the neighbour's node is allowed, no other affinity")
    return problems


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
            problems += [f"{who}: {p}" for p in neighbour_problems(doc, load_docs(path))]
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
        if d.get("kind") == "NetworkPolicy"
        and (d.get("metadata") or {}).get("namespace") == "kubepulse-system"
        and (d.get("metadata") or {}).get("name") == "kubepulse-core"
    ]
    if not pols:
        return ["no NetworkPolicy kubepulse-system/kubepulse-core in the default render"]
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
    elif cmd == "write-rules" and len(args) > 1 and args[0] in ("off", "on"):
        problems = check_write_rules(args[0], args[1:])
    elif cmd == "fixer" and len(args) == 1:
        problems = check_fixer(args[0])
    elif cmd == "fix-policies" and len(args) == 1:
        problems = check_fix_policies(args[0])
    elif cmd == "fix-lists" and len(args) == 2:
        problems = check_fix_lists(*args)
    elif cmd == "same-but-config" and len(args) == 2:
        problems = check_same_but_config(*args)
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
    elif cmd == "vm-auth" and len(args) == 2:
        problems = check_vm_auth(args[0], args[1])
    elif cmd == "cpu-limit" and args:
        problems = check_cpu_limit(args[0])
    elif cmd == "ksm" and args:
        problems = check_ksm(args)
    elif cmd == "pinned-images" and args:
        problems = check_pinned_images(args)
    elif cmd == "llm-key" and len(args) == 2:
        problems = check_llm_key(*args)
    elif cmd == "gitops-token" and len(args) == 2:
        problems = check_gitops_token(*args)
    elif cmd == "localmodel" and len(args) == 2:
        problems = check_localmodel(*args)
    elif cmd == "provider-address" and len(args) == 3:
        problems = check_provider_address(*args)
    elif cmd == "netpols" and len(args) == 1:
        problems = check_netpols(args[0])
    elif cmd == "otelcol" and len(args) == 2:
        problems = check_otelcol(*args)
    elif cmd == "store-endpoint" and len(args) == 2:
        problems = check_store_endpoint(*args)
    else:
        print(__doc__, file=sys.stderr)
        return 2
    for p in problems:
        print(f"chart_checks: {cmd}: {p}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
