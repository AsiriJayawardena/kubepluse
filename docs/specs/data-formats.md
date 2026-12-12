# Spec: data formats

These are the contracts between components. Change this file first (plus an ADR if the change is breaking), then the code. Each format carries a `format` or `schema` string with a version suffix, and readers reject unknown major versions.

## 1. Snapshot (`kubepulse-snapshot/v1`)

A snapshot is the pre-change analyzer's only input.

Producers:
- `testbed/snapshot.py`, which uses kubectl
- `kubepulse snapshot`, which uses the Python Kubernetes client
- the core's informer cache, on a schedule and on demand
- `kubepulse snapshot --from-manifests DIR` for Git or rendered Helm manifests
- KB fixtures (YAML form)

### Directory layout

| File | Required | Content |
|---|---|---|
| `meta.json` | yes | See below |
| `objects.jsonl` | yes | One Kubernetes object per line, sorted by (group, kind, namespace, name) |
| `nodefacts.jsonl` | no | One NodeFacts record (§2) per node |
| `helm-releases.jsonl` | no, opt-in | One line per release: `{name, namespace, chart, chart_version, app_version, manifests: [{apiVersion, kind, namespace, name}]}` |

```json
{
  "format": "kubepulse-snapshot/v1",
  "id": "first 16 hex chars of sha256(objects.jsonl + nodefacts.jsonl)",
  "source": "kubectl | client | informer | manifests | fixture",
  "collected_at": "2026-12-11T10:00:00Z",
  "server_version": "v1.23.17",
  "node_versions": {"cp-1": "v1.23.17", "worker-1": "v1.23.17"},
  "context_sha256_12": "3f1c9a0b7d2e",
  "resource_counts": {"pods": 42, "bgppeers.crd.projectcalico.org": 1},
  "excluded_resources": ["secrets", "events", "events.events.k8s.io", "leases.coordination.k8s.io", "endpoints", "endpointslices.discovery.k8s.io", "controllerrevisions.apps", "componentstatuses", "*.metrics.k8s.io"],
  "redaction": {"env_values": true, "configmap_data": "allowlist", "managed_fields": "reduced", "last_applied": "reduced", "nodefacts_flags": "redacted"},
  "warnings": ["bgpfilters.crd.projectcalico.org: forbidden"]
}
```

- `id` hashes `nodefacts.jsonl` too, and NodeFacts carry `collected_at` (§2). An id therefore identifies one collection, not just the cluster state: two collections of an unchanged cluster get different ids when node facts exist. Objects carry `resourceVersion` and `status`, so they rarely match across collections anyway.
- `resource_counts` is keyed by plural resource name (`pods`, `bgppeers.crd.projectcalico.org`) when the producer used discovery. A producer without discovery data keys it by lower-case `kind[.group]` instead.
- `objects.jsonl` holds no duplicate keys. A writer that receives two objects with the same key keeps one and adds a `warnings` entry. Readers reject duplicate keys and unsorted lines.

### Privacy and reduction rules (never weaken without an ADR)

- **Never collected:** Secrets, Events (core stores Events separately), Leases, Endpoints/EndpointSlices, ControllerRevisions, ComponentStatuses, and anything in `metrics.k8s.io` or its subgroups (`custom.metrics.k8s.io`, `external.metrics.k8s.io`). As defence in depth, a resource whose plural is `secrets` is never requested in any API group, and an object of kind `Secret` in any group is dropped during reduction.
- **Helm releases (opt-in):** decoded in memory from release Secrets. Only manifest identities are kept; values and manifest bodies are dropped.
- **ConfigMaps:** data is kept only for the allowlist below. Every other ConfigMap keeps its metadata plus `kubepulseRedactedKeys: [key names]`.
  - `kube-system/kube-proxy`
  - `kube-system/kubeadm-config`
  - `kube-system/coredns`
  - `kube-system/kubelet-config*`
  - CNI configs: `calico-config` and `cilium-config`, only in the namespaces `kube-system`, `calico-system` and `cilium`. A ConfigMap with one of these names elsewhere is treated like any other, so a workload author can't get its data collected by choosing the name.
- **Env values:** the literal `value` of every `env` list of `{name, value}` entries anywhere in an object becomes `"<redacted>"`. That covers pod specs, every pod template (including CronJob and CRD templates) and all three container lists, and also CRD shapes such as Tekton `steps[].env`. `valueFrom` references are kept.
- **`metadata.managedFields`:** reduced to `[{manager, operation, apiVersion, time}]`, with `fieldsV1` dropped.
- **`kubectl.kubernetes.io/last-applied-configuration`:** reduced to `{"apiVersion": …, "kind": …}`.

The managedFields and last-applied reductions keep the API versions that clients used. The `api_removed` check needs them.

**Known gap (open, Phase 1):** container `command` and `args` are not reduced, so a literal credential passed as a flag (`--password=…`) survives into a snapshot. Closing it means applying the NodeFacts flag-value redaction (§2) to `command` and `args` as well. That strengthens the rules, so it needs no ADR.

### Diff (`kubepulse diff A B`)

```json
{"from": "<id A>", "to": "<id B>",
 "added": ["apps/Deployment/shop/web"], "removed": ["…"],
 "changed": [{"key": "crd.projectcalico.org/BGPPeer//peer-with-route-reflectors", "patch": [{"op": "replace", "path": "/spec/peerSelector", "value": "…"}]}]}
```

By default the diff ignores `status`, `metadata.resourceVersion` and `metadata.managedFields`; `--include-status` keeps `status`.

The object key is `group/kind/namespace/name`, with an empty group for core objects and an empty namespace for cluster-scoped ones. The API version is not part of the key, so one object read at two versions of the same group collides on purpose and is stored once.

Objects in different groups never collide. In particular the Calico API server's `projectcalico.org/v3` view and the `crd.projectcalico.org/v1` CRD objects behind it get different keys, so a snapshot taken with the Calico API server installed can hold both. **Decision (2026-12-12, Phase 1):** producers keep collecting both views. The analyzer's Calico adapter de-duplicates by (kind, namespace, name) and keeps the `crd.projectcalico.org` object when both are present; findings name that object.

### Fixture form (KB fixtures)

A fixture is a directory with:
- `meta.yaml`: `description`, `current_version`, `target_version`, and optionally `server_version` and `node_versions`. Versions are quoted strings, because YAML reads an unquoted `1.10` as the number 1.1. Readers reject unknown keys.
- `objects.yaml`: multi-document objects
- `nodefacts.yaml`: a list of §2 records
- `expect.yaml` (§3.4)

## 2. NodeFacts record (`kubepulse-nodefacts/v1`)

```json
{
  "format": "kubepulse-nodefacts/v1",
  "node": "worker-1",
  "source": "agent | kind-docker-exec | vm-ssh | fixture",
  "collected_at": "2026-12-11T10:00:00Z",
  "cgroup": {"fs_type": "cgroup2fs", "version": "v2"},
  "runtime": {"name": "containerd", "version": "2.1.4"},
  "kernel": "6.8.0-45-generic",
  "os_image": "Ubuntu 24.04 LTS",
  "boot_id": "…",
  "kubelet": {"version": "v1.35.2", "config": {"cgroupDriver": "systemd"}, "flags": ["--node-ip=10.0.0.5"]},
  "static_pods": [{"component": "kube-apiserver", "image": "registry.k8s.io/kube-apiserver:v1.35.2", "flags": ["--secure-port=6443"]}],
  "cni": {"config_files": ["10-calico.conflist"], "mtu": 1440},
  "kernel_modules": ["br_netfilter", "overlay"]
}
```

- Unknown values are `null`. An empty list `[]` means known to be empty. If any static-pod manifest can't be parsed, `static_pods` is `null`, not a partial list, so the analyzer reports `missing_facts` and not a false negative.
- Flag values that look like paths to keys or tokens are replaced by `"<redacted>"`. Flag names are always kept. The rule errs towards over-redaction: some harmless values (for example under `--requestheader-*-headers`) are redacted too.
- On kind, every node reports the host's `boot_id`, because kind nodes are containers sharing one kernel. Upgrade-window detection from boot-id changes needs the VM tier.
- The agent publishes this record as the `status` of a `NodeFacts` object (`docs/specs/crds.md`), without `node` and `format`: the object name gives the node and the object's `apiVersion` versions the shape. Readers that turn a `NodeFacts` object back into a record add both fields.

## 3. Knowledge-base entry (`kb/**.yaml`)

### 3.1 Fields

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | `k8s-<minor>-<component>-<slug>`, `addon-<component>-<slug>` or `readiness-<slug>`. Equals the file name |
| `title` | yes | One line |
| `component` | yes | `kubernetes`, `kube-apiserver`, `kubelet`, `kube-proxy`, `kubeadm`, `containerd`, `cri-o`, `calico`, `cilium`, `coredns`, `ingress-nginx`, `metrics-server`, or `other` |
| `change_type` | yes | `label_removed`, `label_renamed`, `taint_added`, `taint_removed`, `api_removed`, `field_removed`, `default_changed`, `flag_removed`, `node_requirement`, `behavior_changed`, `deprecation_warning`, `addon_compatibility`, or `readiness` |
| `applies.trigger` | no | `upgrade_crosses_version` (default): current < version ≤ target. `target_at_least_version`: target ≥ version. `any_upgrade`: every upgrade (readiness rules) |
| `applies.version` | unless `any_upgrade` | The Kubernetes minor in which the change takes effect, like `"1.24"` |
| `severity` | yes | `info`, `low`, `medium`, `high`, or `critical`: the default before analyzer adjustment |
| `check.kind` and `check.params` | yes | §3.2 |
| `message` | yes | Finding text. Placeholders: `{object}`, `{node}`, `{value}`, `{version}`, `{label_key}`, `{taint}`, `{detail}` |
| `remediation_hint` | yes for anything above `low` | Fix guidance; also part of the grounding pack (RQ3) |
| `sources[]` | yes | Each source has `url` (https), `kind`, `retrieved` (date) and an optional `quote` (≤ 300 characters, verbatim). At least one source needs a quote |
| `review` | yes | `status: draft \| verified \| retired`. `verified` also needs `verified_by` (a human) and `verified_on` |
| `fixtures` | yes | `{positive, negative}`: paths relative to `kb/` |
| `notes` | no | Free text, including `UNVERIFIED:` items |

### 3.2 Check kinds (the analyzer implements exactly these)

| Kind | Fires when | Params |
|---|---|---|
| `selector_depends_on_label` | An object's node selection changes when `label_key` is removed from the nodes matching `nodes_losing_label`. This covers nodeSelector, required node affinity and CRD selectors such as Calico `peerSelector` | `label_key`, `nodes_losing_label` (label selector), `replacement_label_key?` |
| `toleration_missing_for_taint` | A workload that can schedule onto the nodes matching `nodes_gaining_taint` today does not tolerate the new taint | `taint{key, value?, effect}`, `nodes_gaining_taint`, `workload_kinds?` |
| `api_removed` | Objects were applied with, or manifests use, a removed group/version/kind. Detected via reduced managedFields, last-applied, Helm releases or manifests | `group`, `version`, `kind`, `replacement?` |
| `field_removed` | Objects of `kinds` set a field at `path` that the target version removes or ignores | `kinds[]`, `path` (dot path; `[]` for lists), `replacement?` |
| `default_changed` | Objects rely on a default that changes: the field at `path` is absent, or equals `value` | `kinds[]`, `path`, `fires_when: absent \| equals`, `value?` |
| `flag_removed` | A component runs with a flag the target version removes. Uses node facts (static pods, kubelet flags) or component ConfigMaps | `component`, `flag` |
| `node_requirement` | A node's status field or node fact satisfies `at_risk_when` | `source: node_status \| node_facts`, `field`, `parse?: raw \| runtime_version \| semver`, `at_risk_when{operator, value, runtime?}` |
| `config_value` | A field in a config object satisfies `at_risk_when` | `object{kind, name, namespace?, apiVersion?}`, `path` (`data.<key>\|yaml.<path>` parses embedded YAML), `at_risk_when` |
| `component_version` | An add-on version (from a workload image) is outside the supported range for the target Kubernetes minor | `component`, `detect{kind, namespace?, name? or name_regex?, container, image_regex}` (named group `version`), `supported[{k8s, versions}]` (semver range) |
| `pdb_blocks_drain` | A PDB allows zero disruptions for pods running on nodes that the upgrade will drain | `ignore_namespaces?` |
| `webhook_blocks_on_failure` | A webhook with `failurePolicy: Fail` intercepts pod or core-resource operations in the at-risk namespaces, and its backend has fewer ready endpoints than `min_ready_backends`, or all of them on one node | `min_ready_backends` (default 2), `namespaces_at_risk` (default `[kube-system]`) |
| `manual` | Never fires. The note is real but not machine-checkable; counted in coverage | `{}` |

Node-selecting params (`nodes_losing_label`, `nodes_gaining_taint`) use the Kubernetes label-selector **string** syntax (`a=b`, `a in (x,y)`, `a`, `!a`, comma for AND). The schema requires a non-empty string, so "every node" is written as `kubernetes.io/hostname`.

Dot paths: segments separated by `.`; `[]` iterates a list; a segment holding dots or slashes is quoted in brackets, as in `metadata.annotations["seccomp.security.alpha.kubernetes.io/pod"]`. In `config_value`, `data.<key>|yaml.<path>` takes everything between `data.` and `|` as the ConfigMap key, so keys such as `config.conf` work.

**Open (slice 2):**
- one `path` cannot reach the pod spec across Pod, Deployment, CronJob and others; a `pod_spec` path mode is proposed
- `nodes_gaining_taint` cannot test for an existing taint
- predicates need explicit boolean and string typing
- §3.1's component enum lacks `kube-controller-manager` and `kube-scheduler` (entries use `kubernetes` for now)
- the fixture form cannot carry manifests or Helm releases, so the 1.25 Event and EndpointSlice removals are withheld
- `manual` entries are forced to carry fixtures
- which object a `flag_removed` finding names

Predicate operators: `eq`, `ne`, `in`, `not_in`, `semver_lt`, `semver_lte`, `semver_gt`, `semver_gte`, `regex`. With `parse: runtime_version`, `containerd://1.7.24` becomes `{runtime: containerd, version: 1.7.24}`, and `runtime` filters by name.

### 3.3 JSON Schema (normative; save as `kb/schema/kb-entry.schema.json`)

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://kubepulse.invalid/schemas/kb-entry.schema.json",
  "title": "KubePulse knowledge-base entry",
  "type": "object",
  "additionalProperties": false,
  "required": ["id", "title", "component", "change_type", "applies", "severity", "check", "message", "sources", "review", "fixtures"],
  "properties": {
    "id": {"type": "string", "pattern": "^[a-z0-9][a-z0-9.-]{2,120}$"},
    "title": {"type": "string", "minLength": 10, "maxLength": 200},
    "component": {"enum": ["kubernetes", "kube-apiserver", "kubelet", "kube-proxy", "kubeadm", "containerd", "cri-o", "calico", "cilium", "coredns", "ingress-nginx", "metrics-server", "other"]},
    "change_type": {"enum": ["label_removed", "label_renamed", "taint_added", "taint_removed", "api_removed", "field_removed", "default_changed", "flag_removed", "node_requirement", "behavior_changed", "deprecation_warning", "addon_compatibility", "readiness"]},
    "applies": {
      "type": "object", "additionalProperties": false,
      "properties": {
        "version": {"type": "string", "pattern": "^1\\.[0-9]{1,2}$"},
        "trigger": {"enum": ["upgrade_crosses_version", "target_at_least_version", "any_upgrade"], "default": "upgrade_crosses_version"},
        "component_version": {"type": "string"}
      },
      "if": {"required": ["trigger"], "properties": {"trigger": {"const": "any_upgrade"}}},
      "else": {"required": ["version"]}
    },
    "severity": {"enum": ["info", "low", "medium", "high", "critical"]},
    "check": {"$ref": "#/$defs/check"},
    "message": {"type": "string", "minLength": 10},
    "remediation_hint": {"type": "string"},
    "sources": {"type": "array", "minItems": 1, "items": {"$ref": "#/$defs/source"}, "contains": {"required": ["quote"]}},
    "review": {"$ref": "#/$defs/review"},
    "fixtures": {"type": "object", "additionalProperties": false, "required": ["positive", "negative"],
                 "properties": {"positive": {"type": "string"}, "negative": {"type": "string"}}},
    "notes": {"type": "string"}
  },
  "$defs": {
    "source": {"type": "object", "additionalProperties": false, "required": ["url", "kind", "retrieved"],
      "properties": {
        "url": {"type": "string", "pattern": "^https://"},
        "kind": {"enum": ["changelog", "kep", "docs", "blog", "release-notes", "mailing-list", "source-code", "postmortem", "vendor-docs", "issue"]},
        "quote": {"type": "string", "minLength": 10, "maxLength": 300},
        "retrieved": {"type": "string", "format": "date"}}},
    "review": {"type": "object", "additionalProperties": false, "required": ["status"],
      "properties": {
        "status": {"enum": ["draft", "verified", "retired"]},
        "checked_by": {"type": "array", "items": {"type": "string"}},
        "verified_by": {"type": ["string", "null"]},
        "verified_on": {"type": ["string", "null"], "format": "date"}},
      "if": {"properties": {"status": {"const": "verified"}}},
      "then": {"required": ["verified_by", "verified_on"], "properties": {"verified_by": {"type": "string", "minLength": 2}, "verified_on": {"type": "string"}}}},
    "selector": {"type": "string", "minLength": 1},
    "predicate": {"type": "object", "additionalProperties": false, "required": ["operator", "value"],
      "properties": {
        "operator": {"enum": ["eq", "ne", "in", "not_in", "semver_lt", "semver_lte", "semver_gt", "semver_gte", "regex"]},
        "value": {"type": ["string", "array"]},
        "runtime": {"type": "string"}}},
    "kinds": {"type": "array", "minItems": 1, "items": {"type": "string"}},
    "check": {"type": "object", "additionalProperties": false, "required": ["kind", "params"],
      "properties": {
        "kind": {"enum": ["selector_depends_on_label", "toleration_missing_for_taint", "api_removed", "field_removed", "default_changed", "flag_removed", "node_requirement", "config_value", "component_version", "pdb_blocks_drain", "webhook_blocks_on_failure", "manual"]},
        "params": {"type": "object"}},
      "allOf": [
        {"if": {"properties": {"kind": {"const": "selector_depends_on_label"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["label_key", "nodes_losing_label"],
          "properties": {"label_key": {"type": "string"}, "nodes_losing_label": {"$ref": "#/$defs/selector"}, "replacement_label_key": {"type": "string"}}}}}},
        {"if": {"properties": {"kind": {"const": "toleration_missing_for_taint"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["taint", "nodes_gaining_taint"],
          "properties": {"taint": {"type": "object", "additionalProperties": false, "required": ["key", "effect"],
            "properties": {"key": {"type": "string"}, "value": {"type": "string"}, "effect": {"enum": ["NoSchedule", "PreferNoSchedule", "NoExecute"]}}},
            "nodes_gaining_taint": {"$ref": "#/$defs/selector"},
            "workload_kinds": {"type": "array", "items": {"enum": ["DaemonSet", "Deployment", "StatefulSet", "ReplicaSet", "Job", "CronJob", "Pod"]}}}}}}},
        {"if": {"properties": {"kind": {"const": "api_removed"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["group", "version", "kind"],
          "properties": {"group": {"type": "string"}, "version": {"type": "string"}, "kind": {"type": "string"}, "replacement": {"type": "string"}}}}}},
        {"if": {"properties": {"kind": {"const": "field_removed"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["kinds", "path"],
          "properties": {"kinds": {"$ref": "#/$defs/kinds"}, "path": {"type": "string"}, "replacement": {"type": "string"}}}}}},
        {"if": {"properties": {"kind": {"const": "default_changed"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["kinds", "path", "fires_when"],
          "properties": {"kinds": {"$ref": "#/$defs/kinds"}, "path": {"type": "string"}, "fires_when": {"enum": ["absent", "equals"]}, "value": {}}}}}},
        {"if": {"properties": {"kind": {"const": "flag_removed"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["component", "flag"],
          "properties": {"component": {"enum": ["kubelet", "kube-apiserver", "kube-controller-manager", "kube-scheduler", "kube-proxy", "etcd"]}, "flag": {"type": "string", "pattern": "^--"}}}}}},
        {"if": {"properties": {"kind": {"const": "node_requirement"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["source", "field", "at_risk_when"],
          "properties": {"source": {"enum": ["node_status", "node_facts"]}, "field": {"type": "string"}, "parse": {"enum": ["raw", "runtime_version", "semver"]}, "at_risk_when": {"$ref": "#/$defs/predicate"}}}}}},
        {"if": {"properties": {"kind": {"const": "config_value"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["object", "path", "at_risk_when"],
          "properties": {"object": {"type": "object", "additionalProperties": false, "required": ["kind", "name"],
            "properties": {"apiVersion": {"type": "string"}, "kind": {"type": "string"}, "namespace": {"type": "string"}, "name": {"type": "string"}}},
            "path": {"type": "string"}, "at_risk_when": {"$ref": "#/$defs/predicate"}}}}}},
        {"if": {"properties": {"kind": {"const": "component_version"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["component", "detect", "supported"],
          "properties": {"component": {"type": "string"},
            "detect": {"type": "object", "additionalProperties": false, "required": ["kind", "container", "image_regex"],
              "properties": {"kind": {"enum": ["Deployment", "DaemonSet", "StatefulSet"]}, "namespace": {"type": "string"}, "name": {"type": "string"}, "name_regex": {"type": "string"}, "container": {"type": "string"}, "image_regex": {"type": "string"}}},
            "supported": {"type": "array", "minItems": 1, "items": {"type": "object", "additionalProperties": false, "required": ["k8s", "versions"],
              "properties": {"k8s": {"type": "string", "pattern": "^1\\.[0-9]{1,2}$"}, "versions": {"type": "string"}}}}}}}}},
        {"if": {"properties": {"kind": {"const": "pdb_blocks_drain"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false,
          "properties": {"ignore_namespaces": {"type": "array", "items": {"type": "string"}}}}}}},
        {"if": {"properties": {"kind": {"const": "webhook_blocks_on_failure"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false,
          "properties": {"min_ready_backends": {"type": "integer", "minimum": 1}, "namespaces_at_risk": {"type": "array", "items": {"type": "string"}}}}}}},
        {"if": {"properties": {"kind": {"const": "manual"}}}, "then": {"properties": {"params": {"type": "object", "maxProperties": 0}}}}
      ]}
  }
}
```

### 3.4 Fixture `expect.yaml`

```yaml
findings:                      # [] for negative fixtures
  - kb_id: k8s-1.24-kubeadm-master-label-removed
    object: {apiVersion: crd.projectcalico.org/v1, kind: BGPPeer, name: peer-with-route-reflectors}
    field: spec.peerSelector   # optional
    min_severity: high
    # optional extra assertions: selection_before, selection_after, nodes_lost, value
```

## 4. Finding (`kubepulse-finding/v1`)

```json
{
  "id": "f_9c2e1a7b4d3f5a60",
  "kb_id": "k8s-1.24-kubeadm-master-label-removed",
  "phase": "pre-change",
  "category": "label_removed",
  "severity": "critical",
  "confidence": 0.95,
  "object": {"apiVersion": "crd.projectcalico.org/v1", "kind": "BGPPeer", "namespace": null, "name": "peer-with-route-reflectors"},
  "field": "spec.peerSelector",
  "evidence": {"selector": "has(node-role.kubernetes.io/master)", "before": ["cp-1"], "after": [], "detail": "selection becomes empty"},
  "message": "…", "remediation_hint": "…", "sources": ["https://…"],
  "snapshot_id": "…", "current_version": "1.23", "target_version": "1.24", "kb_version": "kb-v1",
  "created_at": "2026-12-11T10:00:00Z"
}
```

- `id` is the first 16 hex characters of sha256(kb_id + object key + field), so it is stable across runs.
- `findings.json` wraps findings as `{format: "kubepulse-finding/v1", generated_at, snapshot: {id, source, server_version, collected_at}, current_version, target_version, kb_version, findings[], errors[], skipped_kinds, coverage}`.
  - `skipped_kinds`: `{check kind: [kb ids]}` for applicable entries whose kind the analyzer does not evaluate yet. Never silent.
  - `coverage`: `{applicable_entries, evaluated_entries, fired_entries, manual_entries, skipped_entries, fired[], manual[]}`.
  - `generated_at` honours `SOURCE_DATE_EPOCH`, for reproducible output.
- `kb_version` is the content of `kb/VERSION`, written when `kb-vN` is tagged. Without that file it is `unversioned+<first 12 hex of sha256 over the entry files>`.
- `confidence` is a per-check constant (no learned scores): `selector_depends_on_label` 0.95; `toleration_missing_for_taint` 0.9; `api_removed` 0.95 when the object, a manifest or a Helm release uses the removed version directly, 0.8 when only managedFields or last-applied show it; `field_removed` 0.9; `default_changed` 0.7. Slice-2 kinds add theirs here.
- Errors look like `{object, error: unparsed_selector | unknown_adapter | missing_facts, field?, kb_id?, detail}`. They are never dropped silently.
- Sort findings by severity (descending), then `kb_id`, then object key.
- Objects owned by a controller that is also in the snapshot are reported once, through the controller.

## 5. Runtime formats

**FeatureFrame** (Arrow/Parquet, long format): `ts` (UTC), `entity_kind` (`node`, `workload` or `cluster`), `entity`, `feature`, `value`. A side table maps each entity to attributes: `kubelet_version`, `cohort`, `node_pool`, `zone`, `role`.

**Feature catalogue (v1).** Each feature's PromQL lives in `core/kubepulse/runtime/features.yaml`:

| Feature | Entity | Source |
|---|---|---|
| `node_ready` | node | kube-state-metrics |
| `pod_restart_rate` | node, workload | kube-state-metrics |
| `pending_pods` | cluster, node | kube-state-metrics |
| `probe_cross_node_success` | node | canary via agent |
| `probe_dns_success` | node | canary via agent |
| `probe_large_payload_success` | node | canary via agent (MTU) |
| `net_drops_rate`, `tcp_retrans_rate` | node | otelcol hostmetrics |
| `logtpl_error_rate`, `logtpl_new_templates` | node, workload | agent |
| `apiserver_p99_latency`, `etcd_p99_latency` | cluster | metrics store (when exposed) |
| `cpu_saturation`, `memory_pressure`, `oom_kills_rate` | node | kubeletstats, kube-state-metrics |
| `eviction_failures`, `webhook_failures`, `image_pull_failures` | cluster, node | core Events store |
| `agent_silent` | node | heartbeat Lease age |

**RolloutContext:**

```json
{"rollout_id": "r_…", "kind": "kubeadm | managed-nodepool | cluster-api | manual",
 "from_version": "1.23", "to_version": "1.24", "started_at": "…", "ended_at": null,
 "steps": [{"id": "s_1", "kind": "cp_upgrade | node_cordon | node_drain | node_upgrade | node_uncordon | node_replace", "node": "cp-1", "ts_start": "…", "ts_end": "…"}],
 "cohorts": {"upgraded": ["cp-1"], "pending": ["worker-1", "worker-2"]}}
```

**Detection:**

```json
{"id": "d_…", "ts": "…", "detector": "holt-winters", "mode": "baseline | cohort | step", "entity": "cluster",
 "risk": 0.87, "contributing_signals": [{"feature": "probe_cross_node_success", "entity": "cluster", "delta": -0.92, "weight": 0.7}],
 "explanation": "…", "rollout_id": "r_…", "step_id": "s_1"}
```

**Recommendation:**

```json
{"rollout_id": "r_…", "ts": "…", "action": "continue | pause | investigate", "risk": 0.87,
 "reasons": ["d_…"], "hysteresis": {"state": "pause", "since": "…"}}
```

## 6. Remediation formats

**Grounding pack.** Items carry ids: `F1` (finding), `K1` (KB entry), `G1..Gn` (graph neighbourhood objects, redacted), `R1..Rn` (release-note passages). Every item has `{id, kind, text_or_yaml, source}`.

**Suggestion:**

```json
{"id": "s_…", "finding_id": "f_…", "provider": "openai-compatible", "model": "…", "grounded": true,
 "summary": "…", "probable_cause": "…",
 "patch": {"format": "json-patch | strategic-merge | manifest", "target": {"apiVersion": "…", "kind": "…", "namespace": null, "name": "…"}, "body": {}},
 "risk_of_applying": "…", "rollback": "…", "confidence": 0.8, "assumptions": ["…"],
 "citations": ["F1", "K1", "G2"], "created_at": "…"}
```

**ValidationReport:**

```json
{"suggestion_id": "s_…", "valid": true, "unsafe": [],
 "steps": [{"name": "schema | evidence | kubeconform | dry_run | policy | sandbox", "status": "pass | fail | skipped", "detail": "…"}]}
```

**ProviderCall** (audit log):

```json
{"id": "c_…", "ts": "…", "provider": "…", "model": "…", "params": {"temperature": 0.2, "seed": 7},
 "prompt_sha256": "…", "prompt_redacted": "…", "response": "…", "latency_ms": 2400,
 "tokens_in": 3100, "tokens_out": 420, "cost_usd": null, "suggestion_id": "s_…"}
```

## 7. Run artifacts (scenarios and experiments)

Layout: `results/<scenarios|e1|e2|e3|e4|overhead>/<id>/<run-id>/`.

| File | Content |
|---|---|
| `manifest.json` | `git_sha`, `git_dirty`, `kb_tag`, `scenario`, `mode`, `profile`, `kind_version`, `node_image`, `cni` and version, `tool_versions{}`, `models{}`, `seed`, `written_at` |
| `events.jsonl` | `{"ts", "event", ...}`, where `event` is one of `setup_start`, `setup_done`, `snapshot_pre`, `analyze_start`, `analyze_done`, `analyze_failed`, `step_start`, `step_end`, `inject`, `detect`, `impact`, `no_impact`, `recover`, `remediation_applied` |
| `verify.jsonl` | One line per probe: `{"ts", "metric", "value", "state"}` |
| `snapshot-pre/`, `snapshot-post/` | Snapshots (§1) |
| `findings.json` | §4 |
| `detections.jsonl` | §5 |
| `artifacts/` | Scenario-specific evidence |
| `result.json` | `{"scenario", "mode", "impact_observed", "impact_expected", "pass"}` |
