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
  "excluded_resources": ["secrets", "events", "events.events.k8s.io", "leases.coordination.k8s.io", "endpoints", "endpointslices.discovery.k8s.io", "controllerrevisions.apps", "componentstatuses", "remediationfixes.kubepulse.example.io", "*.metrics.k8s.io"],
  "redaction": {"env_values": true, "configmap_data": "allowlist", "managed_fields": "reduced", "last_applied": "reduced", "nodefacts_flags": "redacted", "manifest_identities": false},
  "warnings": ["bgpfilters.crd.projectcalico.org: forbidden"]
}
```

- `id` hashes `nodefacts.jsonl` too, and NodeFacts carry `collected_at` (§2). An id therefore identifies one collection, not just the cluster state: two collections of an unchanged cluster get different ids when node facts exist. Objects carry `resourceVersion` and `status`, so they rarely match across collections anyway.
- `resource_counts` is keyed by plural resource name (`pods`, `bgppeers.crd.projectcalico.org`) when the producer used discovery. A producer without discovery data keys it by lower-case `kind[.group]` instead.
- `objects.jsonl` holds no duplicate keys. A writer that receives two objects with the same key keeps one and adds a `warnings` entry. Readers reject duplicate keys and unsorted lines.

Core's cache snapshots leave the `NodeFacts` and `NodeReport` custom resources out of `objects.jsonl`: NodeFacts reach the snapshot only through `nodefacts.jsonl` (flag values redacted), and a NodeReport is runtime state. `GET /api/v1/snapshots/diff` applies the journal's hiding (§8) to its patches: annotation values and sensitive `command`/`args` items appear as `{op, path, key, value_changed: true}` or `"<redacted>"`.

### Privacy and reduction rules (never weaken without an ADR)

- **Never collected:** Secrets, Events (core stores Events separately, §10), Leases, Endpoints/EndpointSlices, ControllerRevisions, ComponentStatuses, KubePulse's own `RemediationFix` objects (they describe KubePulse's work, not the cluster), and anything in `metrics.k8s.io` or its subgroups (`custom.metrics.k8s.io`, `external.metrics.k8s.io`). As defence in depth, a resource whose plural is `secrets` is never requested in any API group, and an object of kind `Secret` in any group is dropped during reduction.
  - **Manifest input (ADR-0008):** when objects come from manifest files (`--from-manifests`, a fixture's `manifests/`), an object of a never-collected kind other than Secret is kept as its identity only, `{apiVersion, kind, metadata: {name, namespace}}`, and `meta.redaction.manifest_identities` is `true` (otherwise it is `false` or absent). Secrets are still dropped. Live collection never requests these kinds.
- **Helm releases (opt-in):** decoded in memory from release Secrets. Only manifest identities are kept; values and manifest bodies are dropped.
- **ConfigMaps:** data is kept only for the allowlist below. Every other ConfigMap keeps its metadata plus `kubepulseRedactedKeys: [key names]`.
  - `kube-system/kube-proxy`
  - `kube-system/kubeadm-config`
  - `kube-system/coredns`
  - `kube-system/kubelet-config*`
  - CNI configs: `calico-config` and `cilium-config`, only in the namespaces `kube-system`, `calico-system` and `cilium`. A ConfigMap with one of these names elsewhere is treated like any other, so a workload author can't get its data collected by choosing the name.
- **Env values:** the literal `value` of every `env` list of `{name, value}` entries anywhere in an object becomes `"<redacted>"`. That covers pod specs, every pod template (including CronJob and CRD templates) and all three container lists, and also CRD shapes such as Tekton `steps[].env`. `valueFrom` references are kept.
- **GitOps objects (pull-request mode):** these kinds are cut to an allowlist, and the paths of what was removed are listed in the top-level `kubepulseReduced: [paths]` (`[]` stands for a list index), so core never keeps inline values that can hold credentials.
  - **User info stripped** (repository URLs below): for a URL with any scheme (`https`, `http`, `ssh`, `oci`, `git`, ...), everything after `://` up to the **last** `@` before the first `/` is removed, the way Go's `net/url` (Argo CD, Flux) splits user info, so `https://bot:pa@ss@host/x` becomes `https://host/x`. An authority that is not `host[:port]` (a password with an unescaped `/`) is cut through the last `@` of the URL. A value without a scheme (scp-like `user@host:path`) keeps a plain user name (letters, digits, `.`, `_`, `-`; `git@github.com:org/repo` is unchanged) and loses any other user info (`bot:pass@host:path` becomes `host:path`). The result is not marked in `kubepulseReduced`.
  - **Argo CD `Application`:** metadata (without `last-applied-configuration`); `spec.project`, `spec.destination`; `spec.source` and each `spec.sources[]` limited to `repoURL` (user info stripped), `path`, `targetRevision`, `chart`, `ref`, `helm.valueFiles`; `status.sync.{status,revision,revisions}`; `status.resources[]` identities (`group`, `version`, `kind`, `namespace`, `name`). Dropped: `helm.values`, `valuesObject`, `parameters`, `fileParameters`, `plugin` (env), `kustomize` (patches), `operation`, `status.operationState` and the rest. `ApplicationSet`: metadata only.
  - **Flux `Kustomization`:** metadata; `spec.path`, `sourceRef`, `targetNamespace`, `prune`, `suspend`, `interval`, `dependsOn`, `postBuild.substituteFrom`, and `postBuild.substitute` with the keys kept and every value `"<redacted>"`; `status.lastAppliedRevision`, `lastAttemptedRevision`, `inventory`. Inline `patches` and the rest are dropped. **`GitRepository`:** metadata; `spec.url` (user info stripped), `ref`, `secretRef.name`, `interval`, `suspend`; `status.artifact.revision`.
- **`metadata.managedFields`:** reduced to `[{manager, operation, apiVersion, time}]`, with `fieldsV1` dropped.
- **`kubectl.kubernetes.io/last-applied-configuration`:** reduced to `{"apiVersion": …, "kind": …}`.

The managedFields and last-applied reductions keep the API versions that clients used. The `api_removed` check needs them.

**Known gap (open, Phase 1):** container `command` and `args` are not reduced, so a literal credential passed as a flag (`--password=…`) survives into a snapshot. Closing it means applying the NodeFacts flag-value redaction (§2) to `command` and `args` as well. That strengthens the rules, so it needs no ADR. The gap is closed for everything that leaves the cluster through a grounding pack: pack objects and F1 drop flag values and credential-named `{name, value}` entries such as probe headers before redaction (§6, "Object texts"). The change journal and the snapshot diff already hide sensitive flag values (§8).

### Large-cluster mode (core's cache)

With core's large-cluster mode on (config.md, "Large-cluster mode (core)"), the cache applies three more steps on ingest, after the rules above. Each only removes data or shares equal values, so none weakens the rules above. With the mode off nothing here applies, and core's snapshots are as before.

- **Trimmed fields** (`service/trim.py`). Fields no part of core reads: not the analyzer's check kinds (every `path` and `field` in the KB, and the built-in readers of the readiness kinds), the change journal (§8), incidents (§9), rollouts (§5) or the API.
  - Node: `status.images`, `status.volumesAttached`, `status.volumesInUse`.
  - Pod: `status.hostIPs`, `status.podIPs`, and in each entry of `status.containerStatuses`, `status.initContainerStatuses` and `status.ephemeralContainerStatuses`: `allocatedResources`, `allocatedResourcesStatus`, `resources`, `user`, `volumeMounts`, `imageID`, `containerID`.
  - Any object the change journal never records (one with a controller owner reference, or of a runtime-state kind in §8): `metadata.managedFields` keeps `{manager, apiVersion}` per entry, one entry per distinct pair, in first-seen order. The `api_removed` check reads only those two keys, as a set; the journal reads `operation` and `time` only of the objects it records.
  - A KB entry whose `path` or `field` lies under a trimmed field fails a core test, so a new check cannot silently read nothing in large clusters.
- **Metadata only.** The per-pod and per-node CNI bookkeeping kinds of §8's runtime-state list are watched as `PartialObjectMetadata` (the API server's metadata-only form: `Accept: application/json;as=PartialObjectMetadataList;g=meta.k8s.io;v=v1`, and `as=PartialObjectMetadata` for the watch, with `application/json` as the fallback) and kept as `{apiVersion, kind, metadata}`: Calico `IPAMBlock`, `IPAMHandle` and `BlockAffinity` (in `crd.projectcalico.org` and `projectcalico.org`), and Cilium `CiliumEndpoint`, `CiliumEndpointSlice`, `CiliumIdentity` and `CiliumNode`. No check kind, adapter or KB entry reads beyond their metadata. Every other resource is read beyond its metadata (Pods by incidents and the pod checks, ReplicaSets by `path_mode: pod_spec` entries, Nodes by `node_requirement`), so it is trimmed instead.
- **Compaction.** Strings, integers and whole subtrees that are equal (the containers of one Deployment's pods, the default tolerations, resource maps) are stored once and shared between objects, through bounded pools that start afresh when full. Values never change, so no output changes; cache objects are read-only for every consumer, which a core test checks for the main readers.
- **Snapshots** taken in the mode are valid §1 snapshots with the trimmed objects, and `meta.redaction.large_cluster` is `true` (absent otherwise). On the golden snapshots and every KB fixture, the analyzer gives the same findings for trimmed and untrimmed objects (a core test).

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
- optionally `manifests/`: `*.yaml` files of multi-document manifests, analysed exactly as `kubepulse analyze --from-manifests` would. Findings name the manifest object; `evidence.file` carries the file name relative to the manifests root (the fixture's `manifests/`, or the `--from-manifests` directory)
- optionally `helm-releases.yaml`: a list of `{name, namespace, chart, manifest}`, where `manifest` is the release's rendered manifest text. This is the already-decoded form of a Helm release, so fixtures never contain Secret payloads

A fixture needs `meta.yaml` and `expect.yaml`. Each of `objects.yaml`, `nodefacts.yaml`, `manifests/` and `helm-releases.yaml` may be absent; absent means empty.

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
  "kubelet": {"version": "v1.35.2", "config": {"cgroupDriver": "systemd"},
              "flags": ["--node-ip=10.0.0.5", "--v=2"],
              "flag_files": [{"file": "/var/lib/kubelet/kubeadm-flags.env", "var": "KUBELET_KUBEADM_ARGS", "flags": ["--node-ip=10.0.0.5"]},
                             {"file": "/etc/default/kubelet", "var": "KUBELET_EXTRA_ARGS", "flags": ["--v=2"]}]},
  "static_pods": [{"component": "kube-apiserver", "image": "registry.k8s.io/kube-apiserver:v1.35.2", "flags": ["--secure-port=6443"]}],
  "cni": {"config_files": ["10-calico.conflist"], "mtu": 1440},
  "kernel_modules": ["br_netfilter", "overlay"]
}
```

- Unknown values are `null`. An empty list `[]` means known to be empty. If any static-pod manifest can't be parsed, `static_pods` is `null`, not a partial list, so the analyzer reports `missing_facts` and not a false negative.
- **Where each kubelet flag comes from (`kubelet.flag_files`, optional, added 2026-12-25).** Collectors read the kubelet's flags from two environment files, in this order:
  - `/var/lib/kubelet/kubeadm-flags.env`, written by kubeadm;
  - `/etc/default/kubelet`, set by the operator.

  In each file they read the `KUBELET_KUBEADM_ARGS` and `KUBELET_EXTRA_ARGS` assignments.
  - **Items.** `flag_files` has one item per assignment read, in file order and then line order: `{file, var, flags}`.
  - **Fields.** `file` is the path on the node, never a collector's mount prefix (the agent reads `/host/...`). `var` is the variable name. `flags` holds that assignment's flags, normalized and redacted exactly like `kubelet.flags`.
  - **The link to `kubelet.flags`.** `kubelet.flags` is the items' `flags` concatenated in order, so the two always agree. Readers reject a record where they differ: `snapshot validate` and `analyze` exit 2, and core drops that NodeFacts object with a warning.
  - **Normalizing and redacting.** Each assignment is normalized on its own, so a bare value at the start of one assignment never joins a flag that ends the previous one. Redaction runs over the joined list and is cut back at the item boundaries, so the items still concatenate to the redacted `kubelet.flags`.
  - **Assignments as written.** Items are the assignments as the files hold them. If a file assigns the same variable twice, both items are kept, although the kubelet's environment ends up with only one of the values. A flag in an overridden assignment may therefore not reach the kubelet. Analyzer rules that read `flag_files` must err towards the stricter outcome.
  - **Only these two files.** Provenance covers only the two files above. Flags set in `/etc/sysconfig/kubelet` (the path kubeadm's RPM packages use), in a systemd drop-in or in the unit's `ExecStart` are not collected, in either `flag_files` or `kubelet.flags`.
  - **The agent's limit.** Above 16 assignments (the CRD's `maxItems`), the agent writes `flag_files` as `null`, logs a note, and keeps `kubelet.flags`. The testbed collectors write files, not objects, and have no limit.
  - **Absent key.** Writers may leave the key out when the value is `null`, so records without provenance keep their exact bytes and snapshot ids. An absent key reads as `null`.
  - **Empty and null.** A file that is absent or has no such assignment has no item. `flag_files` is `[]` when the files were read but hold no assignment, and `null` when `kubelet.flags` is `null` or provenance is unknown.
  - **Never partly complete.** When an assignment does not split (for example a value continued on the next line), or a file exists but the agent cannot read it, some flags are missing. `flag_files` is then `null`, `kubelet.flags` keeps what was read, and the agent logs a note. Records written before this field existed are `null`.
  - **Why.** Upgrades treat the two files differently. `kubeadm upgrade apply` and `kubeadm upgrade node` may rewrite `KUBELET_KUBEADM_ARGS` in `kubeadm-flags.env`; kubeadm 1.35, for example, drops `--pod-infra-container-image` there. Neither touches `/etc/default/kubelet`. `flag_removed` reads this field when an entry sets `flag_source` (§3.2).
- Flag values that look like paths to keys or tokens are replaced by `"<redacted>"`. Flag names are always kept. A flag or config key is sensitive by name when its name (camelCase split, `_` as `-`) matches `^oidc-`, `ca-file$`, `ca-cert`, `auth-file$`, `encryption-provider-config` or `webhook-config-file$`, or any `-`/`.`-separated segment is one of: `key keys keyfile cert certs certfile certificate certificates cafile token tokens password passwd pwd pass secret secrets credential credentials kubeconfig header headers apikey apikeys apikeyfile` (so `--apikey`, `--api-key`, `--api_key`, `--api-key-file`, `--pass` and `--pwd` all are). The Go agent must carry the same list. The rule errs towards over-redaction: some harmless values (for example under `--requestheader-*-headers`) are redacted too.
- On kind, every node reports the host's `boot_id`, because kind nodes are containers sharing one kernel. Upgrade-window detection from boot-id changes needs the VM tier.
- The agent publishes this record as the `status` of a `NodeFacts` object (`docs/specs/crds.md`), without `node` and `format`: the object name gives the node and the object's `apiVersion` versions the shape. Null fields are omitted there, and an absent field reads as `null`. Readers that turn a `NodeFacts` object back into a record add both fields.
- The Go agent (`agent/internal/facts`) ports the flag and config redaction of `core/kubepulse/snapshot/nodefacts.py`. Both implementations are checked against the shared cases in `agent/internal/facts/testdata/redaction-cases.json`, and the agent's golden record there must parse with the Python reader (`core/tests/testbed/test_agent_nodefacts_parity.py`).

## 3. Knowledge-base entry (`kb/**.yaml`)

### 3.1 Fields

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | `k8s-<minor>-<component>-<slug>`, `addon-<component>-<slug>` or `readiness-<slug>`. Equals the file name |
| `title` | yes | One line |
| `component` | yes | Core: `kubernetes`, `kube-apiserver`, `kube-controller-manager`, `kube-scheduler`, `kubelet`, `kube-proxy`, `kubeadm`, `etcd`, `containerd`, `cri-o`. Add-ons: `calico`, `cilium`, `flannel`, `metallb`, `coredns`, `ingress-nginx`, `metrics-server`, `kyverno`, `gatekeeper`, `longhorn`, `rook-ceph`, `aws-ebs-csi-driver`, `gcp-pd-csi-driver`, `nvidia-gpu-operator`. Otherwise `other` |
| `change_type` | yes | `label_removed`, `label_renamed`, `taint_added`, `taint_removed`, `api_removed`, `field_removed`, `default_changed`, `flag_removed`, `node_requirement`, `behavior_changed`, `deprecation_warning`, `addon_compatibility`, or `readiness` |
| `applies.trigger` | no | `upgrade_crosses_version` (default): current < version ≤ target. `target_at_least_version`: target ≥ version. `any_upgrade`: every upgrade (readiness rules) |
| `applies.version` | unless `any_upgrade` | The Kubernetes minor in which the change takes effect, like `"1.24"` |
| `applies.when_detected` / `applies.unless_detected` | no | A `detect` block (§3.2). The entry applies only when some workload matches `when_detected`, and not when one matches `unless_detected` |
| `severity` | yes | `info`, `low`, `medium`, `high`, or `critical`: the default before analyzer adjustment |
| `check.kind` and `check.params` | yes | §3.2 |
| `message` | yes | Finding text. Placeholders: `{object}`, `{node}`, `{value}`, `{version}`, `{label_key}`, `{taint}`, `{detail}` |
| `remediation_hint` | yes for anything above `low` | Fix guidance; also part of the grounding pack (RQ3) |
| `sources[]` | yes | Each source has `url` (https), `kind`, `retrieved` (date) and an optional `quote` (≤ 300 characters, verbatim). At least one source needs a quote |
| `review` | yes | `status: draft \| verified \| retired`. `verified` also needs `verified_by` (a human) and `verified_on` |
| `fixtures` | yes, except for `manual` checks | `{positive, negative}`: paths relative to `kb/`. A `manual` entry never fires, so it may omit `fixtures`; if it has them, they are run |
| `notes` | no | Free text, including `UNVERIFIED:` items |

### 3.2 Check kinds (the analyzer implements exactly these)

| Kind | Fires when | Params |
|---|---|---|
| `selector_depends_on_label` | An object's node selection changes when `label_key` is removed from the nodes matching `nodes_losing_label`. This covers nodeSelector, required node affinity and CRD selectors such as Calico `peerSelector` | `label_key`, `nodes_losing_label` (label selector), `replacement_label_key?` |
| `toleration_missing_for_taint` | A workload that can schedule onto the nodes matching `nodes_gaining_taint` today does not tolerate the new taint | `taint{key, value?, effect}`, `nodes_gaining_taint`, `nodes_with_taint?{key, effect?}`, `workload_kinds?` |
| `api_removed` | Objects were applied with, or manifests use, a removed group/version/kind. Detected via reduced managedFields, last-applied, Helm releases or manifests | `group`, `version`, `kind`, `replacement?` |
| `field_removed` | Objects of `kinds` set a field at `path` that the target version removes or ignores | `kinds[]`, `path` (dot path; `[]` for lists), `path_mode?: object \| pod_spec`, `replacement?` |
| `default_changed` | Objects rely on a default that changes: the field at `path` is absent, or equals `value` | `kinds[]`, `path`, `path_mode?: object \| pod_spec`, `fires_when: absent \| equals`, `value?` |
| `flag_removed` | A component runs with a flag the target version removes, or with a flag value it removes. Uses node facts (static pods, kubelet flags) or the kube-proxy DaemonSet | `component`, `flag` or `flags[]`, `value_regex?`, `flag_source?` (kubelet only) |
| `node_requirement` | A node's status field or node fact satisfies `at_risk_when`, unless a second fact on the same node exempts it | `source: node_status \| node_facts`, `field`, `parse?: raw \| runtime_version \| semver \| kernel`, `at_risk_when{operator, value, runtime?}`, `when_absent?` (scalar; `node_facts` only), `unless?{field, operator, value, when_absent?}` |
| `config_value` | A field in a config object satisfies `at_risk_when` | `object{kind, name, namespace?, apiVersion?}`, `path` (`data.<key>\|yaml.<path>` parses embedded YAML), `at_risk_when` |
| `component_version` | An add-on version (from a workload image) is outside the supported range for the target Kubernetes minor | `component`, `detect{kind, namespace?, name? or name_regex?, container, image_regex}` (named group `version`), `supported[{k8s, versions}]` (semver range) |
| `pdb_blocks_drain` | A PDB allows zero disruptions for pods running on nodes that the upgrade will drain | `ignore_namespaces?` |
| `webhook_blocks_on_failure` | A webhook with `failurePolicy: Fail` intercepts pod or core-resource operations in the at-risk namespaces, and its backend has fewer ready endpoints than `min_ready_backends`, or all of them on one node | `min_ready_backends` (default 2), `namespaces_at_risk` (default `[kube-system]`) |
| `manual` | Never fires. The note is real but not machine-checkable; counted in coverage | `{}` |

Node-selecting params (`nodes_losing_label`, `nodes_gaining_taint`) use the Kubernetes label-selector **string** syntax (`a=b`, `a in (x,y)`, `a`, `!a`, comma for AND). The schema requires a non-empty string, so "every node" is written as `kubernetes.io/hostname`.

Dot paths: segments separated by `.`; `[]` iterates a list; a segment holding dots or slashes is quoted in brackets, as in `metadata.annotations["seccomp.security.alpha.kubernetes.io/pod"]`. In `config_value`, `data.<key>|yaml.<path>` takes everything between `data.` and `|` as the ConfigMap key, so keys such as `config.conf` work.

**Path mode.** `path_mode: object` (the default) resolves `path` from the object root. `path_mode: pod_spec` resolves it relative to the pod spec:
- `spec` of a Pod
- `spec.template.spec` of a Deployment, StatefulSet, DaemonSet, ReplicaSet, ReplicationController or Job
- `spec.jobTemplate.spec.template.spec` of a CronJob

One entry with `kinds: [Pod, Deployment, CronJob, …]` and `path: securityContext.seccompProfile` therefore covers every workload. The finding's `field` is the full path from the object root.

**Existing taints.** `nodes_with_taint{key, effect?}` narrows `nodes_gaining_taint` to nodes that carry that taint today (any value; any effect when `effect` is omitted). Example: 1.24 adds the `node-role.kubernetes.io/control-plane` taint only to control-plane nodes that already carry the `node-role.kubernetes.io/master` taint.

**Predicates.** Operators: `eq`, `ne`, `in`, `not_in`, `semver_lt`, `semver_lte`, `semver_gt`, `semver_gte`, `regex`. Typing rules:
- **Rendering.** For `eq`, `ne`, `in`, `not_in` and `regex`, the target value is rendered as text first:
  - strings as they are
  - booleans as `true`/`false`
  - numbers as their JSON form (`1`, `1.5`)

  It is then compared with `value`, or with each item of a `value` array rendered the same way. So `value: "true"` matches both the YAML boolean `true` and the string `"true"`.
  - `regex` is an unanchored search.
  - For `in` and `not_in`, a string `value` is a one-item list. An array `value` on any other operator is a KB problem.
- **Semver.** The `semver_*` operators parse both sides as versions: an optional leading `v`, one to three numeric components (missing ones are 0, so `1.7` is `1.7.0` and the kernel `6.8.0-45-generic` parses), then an optional pre-release and build suffix. Build metadata does not affect ordering.
- **Unparsed targets.** A target that cannot be compared never satisfies the predicate and records an `errors[]` entry `unparsed_value`. Examples: a semver target that does not parse, a list or map where a scalar is expected, or embedded YAML that does not parse.
- **Missing values.** A target that is absent or `null` never satisfies a predicate:
  - for `node_requirement` on node facts, it records `missing_facts` (a `null` parent such as `kubelet.config: null` counts as missing), unless the entry sets `when_absent` and the parent is present (below)
  - for `node_requirement` on node status, and for `config_value`, an absent path is no finding and no error

With `parse: kernel`, a kernel release is reduced to its leading numeric version `^v?\d+(\.\d+){0,2}` before comparison. Everything after it, the distro suffix, is dropped, so `5.10.0-21-amd64`, `5.15.133+`, `5.10.205-195.807.amzn2.x86_64`, `4.18.0-553.el8_10.x86_64` and `6.8.0-45-generic` become `5.10.0`, `5.15.133`, `5.10.205`, `4.18.0` and `6.8.0`. Use it for every kernel threshold: plain `semver` reads the distro suffix as a pre-release, so `5.10.0-21-amd64` would sort below `5.10.0`. A kernel string with no leading numeric version records `unparsed_value`.

With `parse: runtime_version`, `containerd://1.7.24` becomes `{runtime: containerd, version: 1.7.24}`, and `runtime` filters by name, case-insensitively. A bare version, such as NodeFacts `runtime.version`, takes the runtime name from its sibling `name` field. Without `runtime`, any runtime matches.

**`node_requirement`: defaults and exemptions.** NodeFacts `kubelet.config` is the kubelet configuration file as written, so a setting left at its default is absent from it. Two optional params handle that:

- **`when_absent`** (a string, number or boolean) is the value used when the leaf at `field` is absent or `null` but its parent is present.
  - Example: `kubelet.config` exists but has no `eventRecordQPS`, so `when_absent: 50` makes the predicate see `50`. It is rendered like any other value (§3.2 typing).
  - A parent that is absent or `null` (`kubelet.config: null` when `readKubeletConfig` is false, a NodeFacts record without `kubelet`, or no record at all) still records `missing_facts`: a configuration that was not collected is never read as "default".
  - An empty parent (`config: {}`) is present.
  - It is valid only with `source: node_facts` and a `field` whose last segment is a key, not `[]`. With `node_status` it is a KB problem: an absent status path already means "no finding", and a Node's status is not a configuration file with defaults.
  - The value must be a documented default, with a source quote, and the entry's `notes` say whose: the version the node runs now, or the target's when the change is about the target's behavior.
  - Only the immediate parent counts. A struct that the config file leaves out entirely (for example `memorySwap` for `kubelet.config.memorySwap.swapBehavior`) is an absent parent and records `missing_facts`; defaults of nested structs are not expressible yet.
  - A finding that used the default carries `evidence.default_used: true`, and its `detail` says the value is the default.
- **`unless{field, operator, value, when_absent?}`** is a second predicate on the same node, with the same `source`, typed like `at_risk_when` (same operators and typing rules, no `runtime`, `parse` is always `raw`). `field` must be a single-valued path (no `[]`). Its `when_absent` follows the rule of the main one: only with `source: node_facts`, otherwise a KB problem. It is evaluated only for a node on which `at_risk_when` holds:
  - **Holds:** the node is not at risk. No finding; a `coverage.not_evaluated` entry names the node with `field` = the `unless` field and a `reason` of `exempt: <field> <operator> <value>`, plus ` (default used)` when `when_absent` supplied the value.
  - **Does not hold:** the finding is emitted, and `evidence.unless` records `{field, operator, expected, value, held: false}`, with `default_used: true` when `when_absent` supplied the value.
  - **Unknown (conservative rule):** when the `unless` field is absent or `null` with no `when_absent`, or its parent is absent or `null`, or the node has no NodeFacts record, the node stays at risk: the finding is emitted with `evidence.unless.held: null`, and a `missing_facts` error is recorded for the `unless` field. A missing exemption is never read as "exempt". A non-scalar value is `unparsed_value`, with the same effect.

`config_value` object matching: without `namespace`, the kind and name match in every namespace; `apiVersion`, when given, must match exactly. A path without `|` is a plain dot path, so a key with dots is written `data["config.conf"]`. `<path>|yaml.<path>` works on any string field, not only `data.<key>`; multi-document embedded YAML counts as unparsed.

**What a `flag_removed` finding names:**
- `kubelet`: the Node; `field` is `kubelet.flags`.
- Static-pod components (`kube-apiserver`, `kube-controller-manager`, `kube-scheduler`, `etcd`): the mirror Pod `kube-system/<component>-<node>` when the snapshot holds it, otherwise the Node. In both cases `field` is `static_pods[<component>].flags`, and the flags come from node facts; the mirror Pod's command is not read.
- `kube-proxy`: the `kube-system/kube-proxy` DaemonSet when a container's `command` or `args` carries the flag (kubeadm puts them in `command`). Flags inside `sh -c` strings are not split out. Where kube-proxy runs as a static pod (for example kops), NodeFacts `static_pods[kube-proxy].flags` are read too, and the finding follows the static-pod rule. A node without a kube-proxy static pod is no finding, as for other static-pod components. Unlike them, a node with no NodeFacts record or `static_pods: null` is also silent for kube-proxy (no `missing_facts`), because most clusters run kube-proxy as a DaemonSet. Only a kube-proxy static pod with `flags: null` records `missing_facts`. The `kube-proxy` ConfigMap holds a configuration file, not flags, so it is matched only when an entry uses `config_value`.

Flags match on the name, so `--flag` and `--flag=value` both count; single-dash `-flag` does not. Missing facts:
- A node with no NodeFacts record, `static_pods: null`, or a matching static pod with `flags: null` records `missing_facts`, never a silent pass. Identical gaps found by several entries are reported once.
- A static-pod component absent from a known `static_pods` list is no finding: a worker does not run it.

**`component_version` ranges.** `supported[].versions` uses this grammar. Versions parse as in the predicate rules:
- comparators `>=`, `>`, `<=`, `<`, `=` or a bare version (exact)
- comma- or space-separated comparators are ANDed
- `a - b` is inclusive on both ends
- `1.2.*` and `1.2.x` mean `>=1.2.0, <1.3.0`
- `||` separates alternatives

Pre-release versions compare by semver precedence; nothing is excluded specially. Detection and firing:
- **Message placeholders.** `{value}` is the detected add-on version, `{version}` the target minor and `{detail}` the supported range for that minor (or `unknown`). The finding's `evidence.value` is the detected version.
- **Detected version.** `image_regex` is a Python `re` pattern applied with `re.search` (unanchored) to the full image reference. The detected version is its `version` group, matched against each container named `container` in matching workloads. An image the regex doesn't match, or a version that doesn't parse, records `unparsed_value`. A digest-only image (`@sha256:` with no tag) is one such case.
- **When it fires.** When the target minor has a `supported` row and the detected version is outside it, the finding names the workload, with `field` `spec.template.spec.containers[<container>].image`. When the target minor has no row, the finding is `info` "unknown compatibility", with confidence 0.5.
- **When nothing is detected.** If no workload matches `detect`, the add-on is not installed: no finding.

**Readiness kinds.** These run only with `--include-readiness` (and always in the service).
- **`pdb_blocks_drain`** simulates draining every node in turn. For each PDB outside `ignore_namespaces`:
  - **Selected pods:** the pods in the PDB's namespace that match its selector and are not in a terminal phase.
  - **Allowed disruptions:** `status.disruptionsAllowed` when present. Otherwise computed from `spec.minAvailable` or `spec.maxUnavailable` (integer or percentage, rounded up as the disruption controller does) against the number of Ready selected pods.
  - **Firing:** when allowed disruptions are 0 and at least one selected pod that a drain would evict runs on a node. Draining that node would then block. Pods a drain never sends through the PDB do not block:
    - DaemonSet-owned pods (`kubectl drain --ignore-daemonsets`)
    - mirror pods (annotation `kubernetes.io/config.mirror`)
    - `Pending` pods and pods with a `deletionTimestamp`, which the eviction API admits without consulting the PDB (confirm this in `pkg/registry/core/pod/storage/eviction.go` and cite it in the code)

    These pods still count in the allowed-disruptions arithmetic as before.
  - **The finding:** names the PDB; `evidence` lists the blocked nodes and the pods on them.
  - **Severity:** `high` when a blocked node is a control-plane node (label `node-role.kubernetes.io/control-plane` or `node-role.kubernetes.io/master`); otherwise the entry's severity.
- **`webhook_blocks_on_failure`** considers each webhook in Validating and Mutating webhook configurations with `failurePolicy: Fail` (the default when unset in `admissionregistration.k8s.io/v1`). It fires when three conditions all hold:
  1. **What it intercepts.** A rule covers `CREATE` or `UPDATE` (or `*`) on `pods` or another core-group resource (group `""` or `*`), in at least one namespace of `namespaces_at_risk`. The `namespaceSelector` is evaluated against the Namespace object's labels, including the `kubernetes.io/metadata.name` label that the API server sets.
  2. **Its backend.** `clientConfig.service` points at a Service in the snapshot. A webhook reached by `clientConfig.url` is outside the cluster, so it gets no finding but is counted in coverage.
  3. **How few backends are Ready.** The Service selects fewer than `min_ready_backends` Pods whose `Ready` condition is `True` and that are not being deleted (no `deletionTimestamp`, as Endpoints treat terminating pods), or all of them run on one node. Ready backends come from Pod status, because Endpoints and EndpointSlices are excluded from snapshots.

  The finding names the webhook configuration, with `field` `webhooks[<name>]`. Severity follows the same control-plane rule, where a "blocked node" is a node running a Ready backend; with no Ready backends, the entry's severity applies.

Readiness details:
- **Severity.** The control-plane rule raises severity to at least `high` and never lowers it.
- **PDB arithmetic.**
  - Ready selected pods are the healthy count. Pods with a `deletionTimestamp` are not healthy.
  - For percentages and `maxUnavailable`, the expected count is all selected non-terminal pods. Percentages round up, as in the disruption controller.
  - With neither field set, the allowance is 0.
  - A `policy/v1beta1` PDB with an empty selector selects nothing.
  - The finding's `field` is `null`.
- **Webhook rules.**
  - Rules with `scope: Cluster` match nothing inside a namespace.
  - `failurePolicy` defaults to `Ignore` in `admissionregistration.k8s.io/v1beta1`.
  - `objectSelector` and `matchConditions` are not evaluated: they appear in the evidence and the check fires anyway.
  - A webhook with neither `service` nor `url`, or whose Service is missing or has no selector, goes to `coverage.not_evaluated`.
- **Range grammar.** Only the forms listed in "`component_version` ranges" are accepted. `~`, `^`, `1.*`, `*` and `1.2.X` are malformed and are a KB `params` problem at load time. A bare `1.11` means exactly `1.11.0`. By precedence, `1.2.*` includes `1.3.0-rc.1` and excludes `1.2.0-rc.1`.

These decisions (2026-12-12, Phase 1 slice 2) close the open list left by slice 1.

**Applicability conditions (slice 3).** `applies.when_detected` and `applies.unless_detected` take a `detect` block (`$defs/detect`): `{kind, namespace?, name? | name_regex?, container?, image_regex?}`.
- **What matches.** A workload of `kind` matches when:
  - its namespace equals `namespace` (any namespace when it is omitted)
  - its name equals `name`, or `name_regex` finds a match (`re.search`); any name when both are omitted
  - if `container` is given, a container of that name exists, and if `image_regex` is also given, `re.search` finds a match in that container's image
  - if only `image_regex` is given, `re.search` finds a match in the image of any container

  For applicability, `image_regex` needs no `version` group. `component_version.detect` uses the same block, but there `container` and `image_regex`, with its `version` group, are required.
- **How it gates the entry.** Applicability is decided after the version trigger and before the check runs:
  - `when_detected` with no matching workload makes the entry not applicable.
  - `unless_detected` with a matching workload makes it not applicable.
  - With both, both must allow it.
- **Reporting.** Coverage counts such an entry under `not_applicable[]` (`{kb_id, reason}`, where the reason names the condition and the matched workload if any). It is never counted as skipped or evaluated, and it never produces errors.

**Flag families and values (slice 3).** `flag_removed` takes exactly one of `flag` or `flags[]`. With `flags[]`, each listed flag is matched as `flag` would be, and each match is its own finding: `evidence.flag` names it, and the finding id includes it, so ids stay stable.

`value_regex` restricts matches to flags whose value matches (`re.search`):
- **Value forms.** The value is the text after `=` in `--flag=value`, or the next argument in `--flag value` form. NodeFacts flags always use `=`.
- **List-valued flags.** A value containing commas is split, and each item is tested, so `--enable-admission-plugins=NodeRestriction,SecurityContextDeny` matches `^SecurityContextDeny$`. `evidence.value` is the matching item.
- **Flags without a value.** A flag with no value never matches `value_regex`, and neither does an empty value (`--flag=`). Empty items in a comma list are skipped.
- **Next-argument values.** The `--flag value` form is read only from DaemonSet `command`/`args`; NodeFacts flags are always `--flag=value`. A following argument that starts with `--` is not a value, but one starting with a single `-` (such as `-1`) is.
- **Repeated flags.** One finding per (flag, field). `evidence.matched` lists every matching occurrence, and `evidence.value` is the first matching item. `evidence.value` is set only when `value_regex` is set, and `{value}` in the message is then the matching item.
- **Finding ids.** For `flags[]` entries, the finding id hashes `kb_id + object key + field + "\0" + flag`, even when the list has one flag. Single-`flag` entries keep the plain §4 id. Findings sort with the flag as the final tie-break. Duplicate names in `flags[]` are a `params` problem.

`flag_source` (kubelet only, added with `kb-v1.1`) restricts matches by where the flag is set, read from NodeFacts `kubelet.flag_files` (§2):
- **`any`** (the default): every flag in `kubelet.flags`. Findings are the same as without the param.
- **`kubeadm_flags_env`:** a flag whose every collected occurrence is in the `KUBELET_KUBEADM_ARGS` assignment of `/var/lib/kubelet/kubeadm-flags.env`, which kubeadm manages. With `flag_files: null` (provenance unknown) there is no finding and no error, so an entry using this value needs a partner entry with `not_kubeadm_flags_env`.
- **`not_kubeadm_flags_env`:** occurrences anywhere else. With `flag_files: null`, all of `kubelet.flags` counts, so unknown provenance is treated as the stricter case.
- **One finding per flag and node.** A flag set in both places matches only `not_kubeadm_flags_env`, with the other places as evidence.
- **Repeated assignment.** kubeadm reads `kubeadm-flags.env` as one assignment. When a node's file assigns `KUBELET_KUBEADM_ARGS` more than once, none of them counts as kubeadm's.
- **Only collected flags.** `/etc/sysconfig/kubelet`, systemd drop-ins and the unit's `ExecStart` are not in NodeFacts (§2), so a `kubeadm_flags_env` match does not prove the flag is set nowhere else. The entry's text must say so.
- **Missing facts.** `kubelet.flags: null` or no NodeFacts record is `missing_facts` for every value.
- **Evidence.** With `kubeadm_flags_env` or `not_kubeadm_flags_env`, `evidence.flag_source` names each matching assignment as `<file> (<var>)`, joined with `, `, or is `unknown`. Finding ids do not change.
- **Other components.** Any `flag_source` with a component other than `kubelet` is a `params` problem.

Applicability detail:
- **Which containers.** Detect matching looks at `spec.template.spec.containers` of `apps`-group workloads; it does not look at init containers.
- **`container` without `image_regex`:** the container's existence is enough.
- **Reason text.** A `not_applicable` reason names the condition. For `unless_detected` it also names the first matching workload in object-key order, so output is deterministic.
- **Manual entries.** A `manual` entry excluded by a condition counts under `not_applicable`, not `manual_entries`.
- **Fixtures.** A positive fixture whose entry is not applicable fails, with the reason.

**Scenario ground truth the KB must provide:**
- `k8s-1.35-cgroup-v1-unsupported`, a `node_requirement` on the cgroup version from node facts (S13)

If the primary sources do not support these as named, the KB sweep records why, and `docs/specs/scenarios.md` is changed to match. The entries are not bent to fit the scenarios.

### 3.3 JSON Schema (normative; save as `kb/schema/kb-entry.schema.json`)

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://kubepulse.invalid/schemas/kb-entry.schema.json",
  "title": "KubePulse knowledge-base entry",
  "type": "object",
  "additionalProperties": false,
  "required": ["id", "title", "component", "change_type", "applies", "severity", "check", "message", "sources", "review"],
  "if": {"required": ["check"], "properties": {"check": {"required": ["kind"], "properties": {"kind": {"const": "manual"}}}}},
  "else": {"required": ["fixtures"]},
  "properties": {
    "id": {"type": "string", "pattern": "^[a-z0-9][a-z0-9.-]{2,120}$"},
    "title": {"type": "string", "minLength": 10, "maxLength": 200},
    "component": {"enum": ["kubernetes", "kube-apiserver", "kube-controller-manager", "kube-scheduler", "kubelet", "kube-proxy", "kubeadm", "etcd", "containerd", "cri-o", "calico", "cilium", "flannel", "metallb", "coredns", "ingress-nginx", "metrics-server", "kyverno", "gatekeeper", "longhorn", "rook-ceph", "aws-ebs-csi-driver", "gcp-pd-csi-driver", "nvidia-gpu-operator", "other"]},
    "change_type": {"enum": ["label_removed", "label_renamed", "taint_added", "taint_removed", "api_removed", "field_removed", "default_changed", "flag_removed", "node_requirement", "behavior_changed", "deprecation_warning", "addon_compatibility", "readiness"]},
    "applies": {
      "type": "object", "additionalProperties": false,
      "properties": {
        "version": {"type": "string", "pattern": "^1\\.[0-9]{1,2}$"},
        "trigger": {"enum": ["upgrade_crosses_version", "target_at_least_version", "any_upgrade"], "default": "upgrade_crosses_version"},
        "component_version": {"type": "string"},
        "when_detected": {"$ref": "#/$defs/detect"},
        "unless_detected": {"$ref": "#/$defs/detect"}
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
    "exemption": {"type": "object", "additionalProperties": false, "required": ["field", "operator", "value"],
      "properties": {
        "field": {"type": "string", "minLength": 1},
        "operator": {"enum": ["eq", "ne", "in", "not_in", "semver_lt", "semver_lte", "semver_gt", "semver_gte", "regex"]},
        "value": {"type": ["string", "array"]},
        "when_absent": {"type": ["string", "number", "boolean"]}}},
    "kinds": {"type": "array", "minItems": 1, "items": {"type": "string"}},
    "detect": {"type": "object", "additionalProperties": false, "required": ["kind"],
      "properties": {"kind": {"enum": ["Deployment", "DaemonSet", "StatefulSet"]}, "namespace": {"type": "string"}, "name": {"type": "string"}, "name_regex": {"type": "string"}, "container": {"type": "string"}, "image_regex": {"type": "string"}},
      "not": {"required": ["name", "name_regex"]}},
    "path_mode": {"enum": ["object", "pod_spec"], "default": "object"},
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
            "nodes_with_taint": {"type": "object", "additionalProperties": false, "required": ["key"],
              "properties": {"key": {"type": "string", "minLength": 1}, "effect": {"enum": ["NoSchedule", "PreferNoSchedule", "NoExecute"]}}},
            "workload_kinds": {"type": "array", "items": {"enum": ["DaemonSet", "Deployment", "StatefulSet", "ReplicaSet", "Job", "CronJob", "Pod"]}}}}}}},
        {"if": {"properties": {"kind": {"const": "api_removed"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["group", "version", "kind"],
          "properties": {"group": {"type": "string"}, "version": {"type": "string"}, "kind": {"type": "string"}, "replacement": {"type": "string"}}}}}},
        {"if": {"properties": {"kind": {"const": "field_removed"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["kinds", "path"],
          "properties": {"kinds": {"$ref": "#/$defs/kinds"}, "path": {"type": "string"}, "path_mode": {"$ref": "#/$defs/path_mode"}, "replacement": {"type": "string"}}}}}},
        {"if": {"properties": {"kind": {"const": "default_changed"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["kinds", "path", "fires_when"],
          "properties": {"kinds": {"$ref": "#/$defs/kinds"}, "path": {"type": "string"}, "path_mode": {"$ref": "#/$defs/path_mode"}, "fires_when": {"enum": ["absent", "equals"]}, "value": {}}}}}},
        {"if": {"properties": {"kind": {"const": "flag_removed"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["component"],
          "oneOf": [{"required": ["flag"]}, {"required": ["flags"]}],
          "properties": {"component": {"enum": ["kubelet", "kube-apiserver", "kube-controller-manager", "kube-scheduler", "kube-proxy", "etcd"]}, "flag": {"type": "string", "pattern": "^--"},
            "flags": {"type": "array", "minItems": 1, "uniqueItems": true, "items": {"type": "string", "pattern": "^--"}},
            "value_regex": {"type": "string", "minLength": 1},
            "flag_source": {"enum": ["any", "kubeadm_flags_env", "not_kubeadm_flags_env"]}}}}}},
        {"if": {"properties": {"kind": {"const": "node_requirement"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["source", "field", "at_risk_when"],
          "properties": {"source": {"enum": ["node_status", "node_facts"]}, "field": {"type": "string"}, "parse": {"enum": ["raw", "runtime_version", "semver", "kernel"]}, "at_risk_when": {"$ref": "#/$defs/predicate"},
            "when_absent": {"type": ["string", "number", "boolean"]}, "unless": {"$ref": "#/$defs/exemption"}}}}}},
        {"if": {"properties": {"kind": {"const": "config_value"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["object", "path", "at_risk_when"],
          "properties": {"object": {"type": "object", "additionalProperties": false, "required": ["kind", "name"],
            "properties": {"apiVersion": {"type": "string"}, "kind": {"type": "string"}, "namespace": {"type": "string"}, "name": {"type": "string"}}},
            "path": {"type": "string"}, "at_risk_when": {"$ref": "#/$defs/predicate"}}}}}},
        {"if": {"properties": {"kind": {"const": "component_version"}}}, "then": {"properties": {"params": {"type": "object", "additionalProperties": false, "required": ["component", "detect", "supported"],
          "properties": {"component": {"type": "string"},
            "detect": {"allOf": [{"$ref": "#/$defs/detect"}, {"required": ["container", "image_regex"]}]},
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
  - `coverage`: `{applicable_entries, evaluated_entries, fired_entries, manual_entries, skipped_entries, fired[], manual[], not_evaluated[], not_applicable[]}`. `not_applicable` lists entries that the version trigger selected but an `applies.when_detected`/`unless_detected` condition excluded (§3.2). They are not counted in `applicable_entries`. Always present, possibly empty. `not_evaluated` lists `{kb_id, object, field, reason}` for objects an applicable check saw but did not report: ones it could not judge, and nodes exempted by a `node_requirement` `unless` (reason `exempt: ...`, §3.2). Examples: a webhook reached by `clientConfig.url`, a webhook Service missing from the snapshot or without a selector. Always present, possibly empty.
  - `skipped_kinds` stays as a guard. Since slice 2 every check kind is implemented, so it is empty for any valid KB. The KB fixture runner fails, rather than skips, a fixture whose kind has no evaluator.
  - `generated_at` honours `SOURCE_DATE_EPOCH`, for reproducible output.
- `kb_version` is the content of `kb/VERSION`, written when `kb-vN` is tagged. Without that file it is `unversioned+<first 12 hex of sha256 over the entry files>`.
- `confidence` is a per-check constant (no learned scores): `selector_depends_on_label` 0.95; `toleration_missing_for_taint` 0.9; `api_removed` 0.95 when the object, a manifest or a Helm release uses the removed version directly, 0.8 when only managedFields or last-applied show it; `field_removed` 0.9; `default_changed` 0.7; `flag_removed` 0.95; `node_requirement` 0.9; `config_value` 0.9; `component_version` 0.85, or 0.5 for the `info` "unknown compatibility" finding; `pdb_blocks_drain` 0.9; `webhook_blocks_on_failure` 0.8.
- Errors look like `{object, error: unparsed_selector | unparsed_value | unknown_adapter | missing_facts, field?, kb_id?, detail}`. They are never dropped silently.
- Sort findings by severity (descending), then `kb_id`, then object key.
- Objects owned by a controller that is also in the snapshot are reported once, through the controller. A ReplicaSet that wants no copies is not reported when its controller was examined and has no finding: it is the old version a Deployment keeps for a rollback.

## 5. Runtime formats

**FeatureFrame** (pandas in core; Arrow/Parquet when exported, long format): `ts` (UTC timestamp), `entity_kind` (`node`, `workload` or `cluster`), `entity` (a node name, a workload key, or `cluster`), `feature`, `value` (float64). A side table maps each entity to attributes: `kubelet_version`, `cohort`, `node_pool`, `zone`, `role` (not built in v1).
- One row per (ts, entity, feature). Timestamps are multiples of the extraction step: `intelligence.runtime.windowSeconds` when scoring, the fit step when refitting ("Fit history" below). `features.py` runs one range query per (feature, entity kind), with start and end aligned down to a multiple of the step and at most 10,000 points per series per query (longer ranges are split).
- **Node batches.** A node query covers every node (`node!=""`) while its answer fits a 4 MiB body budget, estimated at 48 bytes per point. Otherwise the nodes in core's cache are split into batches, each queried with a `node=~"…"` matcher (names regex-escaped), and long ranges are split further, so no answer comes near the PromQL client's 16 MiB cap. Batched queries miss nodes that have left the cluster.
- **Columnar.** Frames are built from one pair of numpy arrays (timestamps, values) per series, never from per-row Python objects.
- Only observed values. A missing sample (no series, NaN, infinite) is no row, never an imputed value. A query that fails (any of its batches) leaves its feature out of that frame, and the extractor records the error; core reports it in `/readyz` `checks.detectors.feature_errors` (api.md). The one other channel for observed values is the NodeReport fallback below: a value the agent reported through the API server, never an imputed one.
- **Fit history.** A refit extracts only what fits use: the features baseline detectors model (`baseline: true`) and the drain-masking inputs, at the **fit step**. The fit step is the smallest multiple of `windowSeconds` that divides the Holt-Winters season (`seasonal_periods` windows) and is at most 15 minutes, chosen so that the history holds at most 1,000,000 points (queried series × points per series; the series are nodes × node features plus cluster features). At the defaults it is `windowSeconds` (60 s) up to 28 nodes and 480 s at 200 nodes; above about 430 nodes the 15-minute cap holds and the budget is exceeded (core logs it once). The step is recorded in the model metadata (`fit_step_seconds`). Scoring always uses `windowSeconds`.
- **Stored frames** (offline replay, E2; `runtime/replay.py`, `kubepulse replay --frame FILE`): JSON Lines with one object per row, `{"ts": …, "entity_kind": …, "entity": …, "feature": …, "value": …}`, where `ts` is POSIX seconds or an ISO 8601 string; CSV with the same columns; or Parquet when pyarrow is installed (not a core dependency). Replay walks the window grid and at each window end slices the frame as the extractor would (start and end aligned down to the step, both inclusive; at a coarser fit step only the queried features' points on its grid), refits when due and evaluates, so a frame exported from the store gives the live detections.
- Provider-backed features (`agent_silent`, `drain_state`) come from core, not the metrics store. Core samples them at the end of each extraction that reaches the present, also when the metrics store fails that extraction (so a late window, "Detection" below, has them), and keeps the samples for 2 hours, so a frame holds them only for windows core was running.
- **NodeReport fallback** (core, `intelligence.runtime.nodeReportFallback`, on by default; config.md "The evaluation loop"). The probe features reach the store through the agents' otelcol sidecars; the `NodeReport` reaches core through the API server, which the agent reaches by address (crds.md, agent-protocol.md "Channels"). When the sidecars cannot deliver (S5, kind, 2026-12-23: every node's DNS probe at 0 for 11 minutes, the `rules` detection gone after 3 windows because the sidecars, which then remote-wrote by the store's DNS name, queued their samples), core fills the gap from the reports. Since then the sidecars write to the bundled store's ClusterIP with `collection.storeAddress.mode: auto` (agent-protocol.md "Remote-write address"), so a DNS outage alone no longer stops them. The fallback still covers `collection.storeAddress.mode: dns`, a pod that started with the DNS URL (its lookup failed), an existing Prometheus reached by name, a store that is slow or refusing writes, and sidecars that are down:
  - **What.** `probe_dns_success` from `status.probes.dnsSuccess`, `probe_large_payload_success` from `largePayloadSuccess`, and `probe_cross_node_success` from `crossNodeSuccess`. `crossNodeSuccess` is the lower of the host-network and pod-to-pod ratios (crds.md), so a filled `probe_cross_node_success` can read lower than the store's pod-path feature would; it never reads higher. No other feature is filled.
  - **When.** At the window step, for a node and feature with no row at the window's end from the store: no sample, the feature's query failed, or the store did not answer at all (the fill is then kept for the window's late score). A value the store has is never replaced, and a fill kept from an earlier window gives way as soon as the store has that point (the agents' queued samples arriving). Fills are taken when the window is due, like the providers' samples, kept for 2 hours, and added to later frames of the same windows only where the store still has no row. Refits at a coarser fit step never get them.
  - **Value.** Core keeps each node's reports from its cache (`status.reportedAt`, the time the agent wrote it, and the three ratios). A report's ratio holds from its `reportedAt` until the next report, and at most `agent.reportSeconds + 2 × agent.heartbeatSeconds` after it (80 s at the defaults): the agent writes at once when a ratio moves by more than 0.2 and rewrites a quiet report every `reportSeconds` (crds.md "Change plus max age"), so within that age the written ratio is within 0.2 of the agent's last round. A report never stands in for later than that, so a stale one fills nothing. The filled value is the time-weighted mean of the reported ratios over the part of the window's span (`$span`, the same span the store's feature averages) that they cover, and only when they cover at least half of it. A single report of one failed round therefore does not read as a window of 0 (the 2026-12-19 lesson, `probe_*_success` below). An absent ratio (crds.md "Missing sections") covers nothing. In large-cluster mode the agent's effective `reportSeconds` is longer than core's setting, so quiet stretches can cover less than half a window and fill nothing (fail safe).
  - **Marked.** Each filled row is listed in the frame's `attrs["kubepulse.sources"]` (series → window end → `nodereport`); the five columns are unchanged. Stored frames (above) carry no source, and a frame exported from the store has none of these rows, so replay does not reproduce detections that came from filled values.
  - **Scored, never fitted.** Detectors score filled rows like any other (holt-winters follows them with its fixed parameters and clamped updates, and the forecasters see them as context), but every fit leaves them out, like the drain windows and flagged points ("Clean-history fits"): a value from another channel at another resolution must not shape a model of the store's series.
  - **Reported.** A detection signal whose own point at the detection's window was filled carries `source: "nodereport"`, and its explanation says so ("Detection" below). Step mode's cluster series (a median over nodes) may include filled values; its `cluster` signals are not marked. Core counts the fills of each scored window in `kubepulse_core_feature_fallback_total{feature,source}` and shows the last window's in `/readyz` `checks.detectors.fallback` (api.md).

**Feature catalogue (v1).** Each feature's PromQL lives in `core/kubepulse/runtime/features.yaml`, which also lists the unavailable features with the reason:

| Feature | Entity | Source | v1 |
|---|---|---|---|
| `node_ready` | node | kube-state-metrics | yes |
| `pod_restart_rate` | node, workload | kube-state-metrics | node only: workloads need the owner join (Pod → ReplicaSet → Deployment) from core's cache |
| `pending_pods` | cluster, node | kube-state-metrics | yes |
| `probe_cross_node_success` | node | canary via agent | yes (`probe="cross_node_pod"`) |
| `probe_dns_success` | node | canary via agent | yes |
| `probe_large_payload_success` | node | canary via agent (MTU) | yes |
| `net_drops_rate`, `tcp_retrans_rate` | node | otelcol hostmetrics | no: the sidecar has no hostmetrics receiver (chart README, "No hostmetrics") |
| `logtpl_error_rate`, `logtpl_new_templates` | node, workload | agent | no: needs `agent.logTemplates.enabled`; of the `NodeReport` section `logTemplates`, core reads only `beforeRestart` (§9, `last_logs`) |
| `apiserver_p99_latency`, `etcd_p99_latency` | cluster | metrics store (when exposed) | no: the bundled stack scrapes neither |
| `cpu_saturation`, `memory_pressure` | node | kubeletstats, kube-state-metrics | yes |
| `oom_kills_rate` | node | kube-state-metrics | yes (2026-12-22): restarts joined to `kube_pod_container_status_last_terminated_reason{reason="OOMKilled"}`; rules only |
| `container_restarts_max` | node | kube-state-metrics | yes (2026-12-22): the worst single container; rules only |
| `eviction_failures`, `webhook_failures`, `image_pull_failures` | cluster, node | core Events store (§10) | no: the store exists, but its counts are not joined into frames yet |
| `agent_silent` | node | heartbeat Lease age | yes, from core's heartbeat tracker (not PromQL) |

v1 definitions:
- **No bare selectors; gaps are no rows (2026-12-20).** A bare selector reads the last raw sample: VictoriaMetrics' `default_rollup`, and Prometheus with its 5-minute lookback, which a killed collector's missing staleness markers do not cut. A node could then look Ready or unsaturated for up to 5 minutes while no data arrived. Every query now wraps each selector in a range function over `$span` (`max(windowSeconds, 30)` s), so a window without a sample has no row on either store and nothing is carried from an earlier window. Per feature, keeping its meaning:
  - state gauges (`node_ready`, `pending_pods`, `kube_pod_info` in the joins, `kube_node_status_allocatable`, `memory_pressure`'s working set, `upgrade_window`) use `last_over_time`: the state at the end of the window. The one difference from a bare read is that a series that disappears (a deleted Pod or Node) keeps its last value for at most `$span` instead of until the store drops it;
  - `cpu_saturation`'s usage (`k8s_node_cpu_usage`, a level that moves between collections) uses `avg_over_time`: the mean of the window's samples;
  - `pod_restart_rate` keeps `rate()` over `$window` (a range function already, so never carried by lookback; its last rows end within `$window` of the gap); only its `kube_pod_info` join changed.
  - `bad_direction` is untouched: none of these functions changes a feature's sign or scale. The fingerprints of the six changed features (`node_ready`, `pod_restart_rate`, `pending_pods`, `cpu_saturation`, `memory_pressure`, `upgrade_window`) change, so every fitted model is refitted at once, by design (see "Definition fingerprints"); refits re-query the raw series, so history follows without a cutoff.
  - otelcol's kubeletstats collection and the agent scrape run every 30 s and kube-state-metrics every 15 s, so at `windowSeconds` 30 the span holds one `k8s_node_*` sample and a late scrape can leave a window empty: that is a missing row, not a wrong value. At the default 60 s it holds two.
- `node_ready`: 1 while the Node's `Ready` condition is `True`, else 0 (the last sample in the window).
- `pod_restart_rate`: container restarts per minute on the node, from `rate()` over `max(2 × windowSeconds, 120)` seconds, joined to the node through `kube_pod_info`.
- `container_restarts_max` (restarts): the most restarts of any one container on the node within the rate window (`increase()` of `kube_pod_container_status_restarts_total` over `max(2 × windowSeconds, 120)` seconds, 2 minutes at the defaults), joined to the node through `kube_pod_info`; 0 while none restarted. One crash-looping container stays visible whatever the rest of the node does, and a node reboot that restarts every container once reads 1, not the node's sum. A churn feature, so masked during drains; its range is the rate window, which the churn grace covers ("Drain masking inputs").
- `oom_kills_rate` (kills/min): OOM kills per minute on the node, the `rate()` over the same range of the restarts of containers whose `kube_pod_container_status_last_terminated_reason{reason="OOMKilled"}` series is present in `$span` (joined on namespace, pod, container and uid), then joined to the node through `kube_pod_info`. The reason gauge is a state (1 from a container's first OOM kill until it terminates for another reason), so restarts are counted, never the gauge's changes, and an OOM kill long ago reads 0. kube-state-metrics exports a reason series only for containers that have a last termination, so the query ends with `or on (node) 0 * …` over every container's restarts: a node with pods reads 0 when nothing was OOM-killed, and only a collector gap is a missing row. It is the join of awesome-prometheus-alerts' "Kubernetes container oom killer". Never masked: drains and reboots do not OOM-kill containers.
  - Both read kube-state-metrics' pod collector, which the chart enables (pinned v2.21.0, `docs/metrics/workload/pod-metrics.md` at that tag, read 2026-12-22): `kube_pod_container_status_restarts_total` is a STABLE counter, `kube_pod_container_status_last_terminated_reason` an EXPERIMENTAL gauge that is not opt-in. Neither has a `node` label.
  - Neither is a baseline or rollout feature: the rules detector reads them. `pod_restart_rate` already models restarts per node, and a second restart feature would make `isolation-forest` count every restart burst twice. They are not queried by refits, so the fit plan is unchanged. A detection on them is never tied to a rollout (Attribution), so it opens an incident (§9) but never moves a recommendation.
- `pending_pods`: pods in phase `Pending` bound to the node; for `cluster`, every Pending pod, scheduled or not.
- `probe_*_success`: the mean success ratio of the node's probe rounds in the window (0 to 1). The canary exports one ratio per round (`kubepulse_probe_success_ratio`, agent-protocol.md "Probe rounds"), and the feature is its `avg_over_time` over the window's own span, `max(windowSeconds, 30)` seconds: at the defaults, the four rounds otelcol scraped in that minute, each counted in one window only (windows share samples only when `windowSeconds` is below 30). The span stays the same at a coarser fit step, so fits see the feature that is scored.
  - **Gaps are no rows, never 0.** A window without a sample has no row: a collector or canary restart, a scrape gap, or a probe with nothing to start (which exports no ratio). A window with some samples is the mean of those, and nothing is carried over from an earlier window. A real failure, every round in the window failing, reads 0.
  - Why not the bare gauge: a bare selector reads only the last round (VictoriaMetrics' `default_rollup` takes the last raw sample within `max(step, scrape_interval)`, Prometheus the newest within its 5-minute lookback). `dns` (one name by default) and `large_payload` (one random peer) are 0 or 1 per round, so one timed-out lookup or fetch read as a window of 0 and broke the `probe_* < 0.5` rule at risk 1.0. On Prometheus that round was also held through a collector gap. Seen on a quiet kind cluster, a control observation, on 2026-12-19; `tests/runtime/test_runtime_probe_features.py` replays it over raw samples.
- `cpu_saturation`, `memory_pressure`: CPU cores used ÷ allocatable cores, and working-set bytes ÷ allocatable memory.
- `agent_silent`: 1 while the node's agent Lease is older than its own silence threshold (`spec.leaseDurationSeconds`, 3 × the agent's effective interval; crds.md "Heartbeat"), 0 while it reports; no row for a node without a Lease. Time during which the API server did not answer core is left out of the age (crds.md).

**Bad direction** (`bad_direction` in `features.yaml`). Every scored feature (`role: signal`) has one, and the catalogue fails validation without it; the drain-masking inputs have none. It is the direction in which a change of the feature is bad: `low` (a fall is bad, a rise is good), `high` (a rise is bad), or `both` (any change is bad). **A deviation in the good direction never counts toward risk** in any detector or mode that scores deviations ("Risk mapping", "Rollout evaluation"): a recovery, or a probe that stops failing, is not an anomaly. Explanations say which way the feature moved and that the move is bad for it ("Detection", `explanation`).

| Feature | `bad_direction` |
|---|---|
| `node_ready` | `low` (1 is Ready) |
| `pod_restart_rate`, `container_restarts_max`, `oom_kills_rate`, `pending_pods` | `high` |
| `probe_cross_node_success`, `probe_dns_success`, `probe_large_payload_success` | `low` (1 is every round succeeding) |
| `cpu_saturation`, `memory_pressure` | `high` |
| `agent_silent` | `high` (1 is silent) |

- No probe failure-rate feature is in catalogue v1: the agent's `kubepulse_probe_failures_total` counters (agent-protocol.md) are not features. One that is added is `high`.
- A rollout feature is `low` or `high`, never `both`: step and cohort modes are one-sided tests (the cohort permutation p-value is one-sided).
- `rules` agrees by construction: each rule fires on its feature's bad side (`probe_* < 0.5`, `node_ready == 0`, `agent_silent == 1`, `oom_kills_rate > 0`, `container_restarts_max >= 3`).
- Why: on kind on 2026-12-20, `holt-winters` raised `probe_dns_success rose to 1 (expected 0.779; +6.3σ and +4.4σ in the last two windows)` on a node (risk 0.64, at `investigate`). The node incident it opened was still open when a real outage hit that node six minutes later, so the outage's `node_down` signals merged into it and no new incident opened.

**Rollout features** (`rollout: true` in `features.yaml`, each scored in its `bad_direction`): `node_ready` (low), `agent_silent` (high), `probe_cross_node_success`, `probe_dns_success`, `probe_large_payload_success` (low), `pod_restart_rate`, `pending_pods` (high). Step and cohort modes score only these, one-sided; an improvement is never a rollout risk. `cpu_saturation` and `memory_pressure` are left out, because drains move pods between nodes by design; `container_restarts_max` and `oom_kills_rate` too, because only the rules detector reads them (see their v1 definitions). Each rollout feature has a `noise_floor` (`node_ready` and `agent_silent`: 0.1).

**Definition fingerprints.** Each feature has a fingerprint, `f_` plus 16 hex digits of a sha256 over the canonical JSON (sorted keys, separators `,` and `:` without spaces) of the object `{"format": 1, "name", "unit", "queries", "provider", "ranges"}`: its `name` and `unit`, its `queries` by entity kind (`{}` for a provider feature), its `provider` (`null` for a queried one), and in `ranges`, for each template variable its queries use (`window`, `span`), the list of ranges in seconds that variable gets at `windowSeconds` 1, 15, 30, 60, 120, 300, 600 and 3600. A change to a query, to the window semantics of a variable it uses, or to the unit changes the fingerprint; the documentation fields, `noise_floor`, `bad_direction` and the mode flags do not.
- Detectors with a fitted model record the fingerprint of every feature they fitted, in memory and in their metadata: `holt-winters` per series (`fingerprint`), `isolation-forest` per fit (`fingerprints`, by feature). `chronos` and `toto` fit nothing (their context is the scored frame itself), and `rules`, `mean-shift` and `did` have no model.
- **A model fitted under another definition never scores.** `holt-winters` skips each such series; `isolation-forest` skips the whole fit, whose forests mix every feature. When the engine next checks whether a refit is due, the detector discards those models and is refitted at once rather than at its next `refit_minutes`. The refit follows the usual rules, so a series without `min_history_minutes` of history gets no model and no score.
- **Flagged points** ("Clean-history fits", detector-plugin skill) are kept with the fingerprint of the definition they were flagged under, and are forgotten when that fingerprint changes. Flags restored from stored detections carry none, because a Detection has no fingerprint field, so they are taken to be the current definition's. A stale flag can only leave a point out of a fit; it never raises a detection.
- **History is not cut off at a definition change.** Every refit re-queries the metrics store with the current definition over the raw series, so the whole history is computed the way the scored windows are. The 2026-12-19 probe change (`avg_over_time` over the window instead of the last raw sample) read the same per-round series, so its refit history was already consistent. A change in what a raw series means (an agent or canary change) does not change the fingerprint: give the series a new name, so the store holds no samples of it from before the change and the refit waits for `min_history_minutes` of new samples by itself. Stored frames carry no fingerprint: replay a frame with the catalogue it was exported under.
- In a running core the catalogue is fixed: it is bundled and loaded once, and models live in memory and are refit from the store at start-up, so a definition change arrives with a new image and a fresh fit. The check guards any model that outlives its catalogue: `RuntimeEngine.use_catalogue`, tests, and any later model loading or catalogue reload.

**Drain masking inputs** (in the frame, never scored): `upgrade_window` (node; `max by (node) (kubepulse_upgrade_window)`, which includes cordons) and `drain_state` (node; 1 while core's cache sees the Node cordoned or its `NodeReport` `upgradeWindow` active). Before any detector sees a frame, the pod-churn features (`pod_restart_rate`, `container_restarts_max`, `pending_pods`) are dropped on **every** node, and for the cluster, while either input is 1 on any node and for the churn grace after. Drains cause restarts and pending pods by design, and the evicted pods land on other nodes, so the churn shows on nodes that are not draining. `oom_kills_rate` is not churn and is never masked: a drain or a reboot does not OOM-kill containers, and an OOM kill while pods pack onto fewer nodes is a real problem. The churn grace is at least the rate window, the range of every churn feature that counts restarts, so a restart counted while the mask held cannot reappear once it ends: max(120 s, max(2 × `windowSeconds`, 120 s)), so 120 s at the defaults. In a fit at a fit step F coarser than `windowSeconds` (W), the grace grows by F − W, because the mask inputs are then sampled every F. Outside a rollout, `node_ready` and `agent_silent` are never masked; during one, see "Masking during rollouts".

**RolloutContext:**

```json
{"rollout_id": "r_…", "kind": "kubeadm | managed-nodepool | cluster-api | manual",
 "from_version": "1.23", "to_version": "1.24", "started_at": "…", "ended_at": null,
 "steps": [{"id": "s_1", "kind": "cp_upgrade | node_cordon | node_drain | node_upgrade | node_uncordon | node_replace", "node": "cp-1", "ts_start": "…", "ts_end": "…"}],
 "cohorts": {"upgraded": ["cp-1"], "pending": ["worker-1", "worker-2"]}}
```

**Rollout evaluation** (`core/kubepulse/runtime/`: `rollout.py`, `masking.py`, `detectors/mean_shift.py`, `detectors/did.py`, `recommend.py`). Parameters are `intelligence.runtime.rollout` (config.md); the defaults are uncalibrated until E2 freezes them.

*Building the context* (`build_rollout_context`): a pure function of node-list snapshots over time (per node: kubelet version, `spec.unschedulable`, Ready, control-plane role, the `NodeReport` `upgradeWindow` and its reasons, the `NodeFacts` static-pod images, and the values of the label keys a RolloutMonitor's `spec.cohorts.upgradedSelector` names), an optional RolloutMonitor (with its optional selector) and optional explicit step events (Tier 2 `step_*` events, fault-equivalent replays). Snapshots are taken whenever a node changes, at the informer event time. The result is the latest rollout in the history, ongoing or ended, or nothing. The selector rules below (added 2026-12-23; crds.md "Cohorts from node labels") apply only with a monitor that has one; without it every rule is as before.
- **Core's node history** (`service/rollouts.py` `NodeHistory`, on every replica, so a leader change keeps it). It is a change log, not a list of full snapshots: a baseline (every node at one time) and, after it, one entry per tracked change of one node (kubelet version, `spec.unschedulable`, Ready, control-plane role, `upgradeWindow` and its reasons, static-pod images), stamped with the event time and never earlier than the entry before (a clock stepped back does not reorder it). The first list of each resource builds the baseline once. Its cost grows with the number of changes, not with changes × nodes, and so does building the context from it (`runtime.rollout.NodeTimeline`; the snapshot list it stands for is the baseline, then each entry applied in turn). The history keeps the last 2 hours, and while a rollout is watched everything from 1 hour before its start, but never more than 24 hours back (the pin's age cap); older entries are folded into the baseline. It holds at most 100,000 entries (the oldest folded first). Without a node change for 5 minutes, the leader adds an entry that changes nothing, so a monitor created in a quiet cluster can still end. After a process restart the history starts again empty, and a rollout watched for more than 25 hours has lost its oldest entries in the same way: the rollout keeps its stored id, versions and start, and its stored steps that began before the history's first entry are passed as explicit step events (an open one is closed where the history starts).
  - **Labels.** Per node the history keeps only the values of the label keys that some RolloutMonitor in the cache names in its selector (usually one or two keys), never all labels; with no such monitor it keeps none, so its size is as before. A change of any other label adds no entry. When a selector names a key the history did not track yet (a monitor is created or edited, or core starts and lists the monitors), core reads every node's current value of that key from its cache and writes it into the baseline and into every entry: the earliest value core knows stands for the time before. So a node that already matched when core learned the key matches throughout the history; core did not see it start matching, and it gets no step (like a node already on `to_version`). A key no selector names any more is removed from the baseline and the entries. A label change that races the monitor event by microseconds can be taken as the value from before (it then gets no step).
- **Start.** Without a RolloutMonitor, at the first snapshot where a node's kubelet version changes, a node joins on a version newer than every existing node's, or a control-plane node's `kube-apiserver`, `kube-controller-manager` or `kube-scheduler` image changes to a version tag. When the node that changed had been cordoned or NotReady without a break just before (at most 1 hour), the rollout starts there. A cordon, an outage, an older node joining, or a version that becomes known are not starts, and history that begins with mixed versions starts nothing on its own. With a RolloutMonitor, the rollout starts when the monitor was created (or at its recorded start). A selector adds no start of its own: a monitor with one has started at its creation, versions changing or not, and the first node to match is its first label `node_upgrade` (Steps). Without a monitor nothing reads labels, so autoDetect is unchanged.
- **Versions.** Kubelet versions are compared without the leading `v`. `from_version` and `to_version` are `major.minor` when the minors differ (`1.23`, `1.24`), else the full versions (`1.24.16`, `1.24.17`). A node is on `to_version` when its version equals it or extends it after `.`, `-` or `+`, so `1.24` covers every 1.24 patch and vendor build. Where versions are ordered (the newest candidate is `to_version`; a joining node is newer than every existing one), the order is semantic-versioning precedence: major, minor and patch numerically; a pre-release (`1.38.0-rc.9`) before its release; pre-release identifiers compared dot by dot, numeric ones numerically (`rc.9` before `rc.10`) and before alphanumeric ones, a shorter list first when the rest is equal; build metadata (`+…`) only as the final tie-break, with the full text. A RolloutMonitor's versions are used as written.
  - **With a selector.** The target is `spec.toVersion`, else the newest version a node moved to after the start, as without one. When there is neither (an OS, kernel or node-image rollout, or blue/green pools on one kubelet version), the versions stay as observed: `from_version` is the most common version at the start (as above, so the full identity, for example `1.24.17`) and `to_version` equals it. The **version rule** (a node on `to_version` is `upgraded`, and every node on it is part of the End) is off whenever `from_version` is on `to_version` by the matching above: equal versions, or a written target the cluster already runs. Cohorts and the end then come from the selector alone. Core does not pass such a stored `to_version` back as the monitor's target in later windows (a target it derived is passed back, as before), so a version change later in the rollout still becomes the target and turns the version rule on.
- **Steps**, per node, from consecutive snapshots inside the rollout:
  - `cp_upgrade`: static-pod image changes on a control-plane node; changes at most 10 minutes apart extend one step.
  - `node_cordon`: from the cordon to the uncordon (open while cordoned).
  - `node_drain`: from the cordon until the upgrade starts or the node is uncordoned. Node lists do not show when evictions begin, so it starts with the cordon. Explicit `node_drain` events give its real start.
  - `node_upgrade`: from the first NotReady sample while cordoned, or else the version change, until the node is Ready again. A version change after an uncordoned NotReady run starts at that run.
  - `node_uncordon`: the uncordon, an instant.
  - `node_replace`: a node that joins during the rollout (until it is Ready) or leaves it (an instant).
  - `node_upgrade` from the selector: a node that starts matching (it did not match in the snapshot before) is treated like a kubelet version change at that time. The step starts at the NotReady run just before the match when the node was NotReady then, else at the match (an instant), and it ends at the match, or when the node is Ready again if it is NotReady at the match. When the node's last `node_upgrade` ended inside the cordon the node is still in (a NotReady run while cordoned, then Ready, then the label), or at this same snapshot (its version changed too), that step's end moves to the match instead of a second step opening. The start does not reach back to the cordon (Start's 1-hour retro rule): that would cut the cordon's `node_drain` to nothing, and cohort mode's time anchor is the step's end (a node settles once its last step has ended, plus the grace). A node that stops matching gets no step; one that matches again gets a new one. A node that joins already matching gets its `node_replace` only.
  - Explicit step events are added as given. Step ids are `s_` plus 10 hex digits of a sha256 over kind, node and start, so rebuilding from a longer history keeps them. Steps are sorted by start, then kind in the order above, then node.
- **Cohorts.** `upgraded` holds the current nodes on `to_version`, plus nodes whose explicit `node_upgrade` or `node_replace` event has ended (fault-equivalent replays, where versions do not change). With a selector it also holds the current nodes whose labels match (the union), and with the version rule off it holds only those and the explicit events. `pending` holds the other current nodes, so a node that stops matching is `pending` again unless the version rule keeps it `upgraded`.
- **Kind.** `cluster-api` when the Cluster API CRDs are present; `kubeadm` when a `cp_upgrade` comes before any step on another node; `managed-nodepool` when nodes are replaced; else `manual`.
- **End.** The first snapshot from which every node is on `to_version`, schedulable, not NotReady and without an active upgrade window, held through `endGraceMinutes`. `ended_at` is that snapshot's time plus the grace period, and a change inside the grace period restarts the wait. With a selector, every node must match it instead of being on `to_version`, whether or not the version rule is on (the selector is the monitor's definition of done; `to_version` may be unknown or equal to `from_version`). A node on `to_version` that never matches is `upgraded` but holds the end.
- **`rollout_id`:** the RolloutMonitor's recorded id when given (`status.rolloutId`, or the stored rollout of that object); else `r_` plus 12 hex digits of a sha256 over the literal tag `spec`, the monitor's name and its `metadata.uid` (its `creationTimestamp` when it has no uid), joined with NUL bytes, or over the tag `auto` and the start time for an auto-detected rollout. The monitor's spec content is not hashed, so editing it (its versions or selector) keeps the id. A new monitor under the name of an older one is therefore a new rollout: the older rollout keeps its record, steps, recommendation history and detections. Rollouts stored before 2026-12-18 keep the id they have (a sha256 over the tag `spec` and the name only).
- **A stored rollout is never detected again** (core, autoDetect; crds.md "How core runs it"). A detected start is ignored when its id is stored, when it falls inside a stored rollout's span (from 1 hour before its start to its end, or now), or when it continues an aborted rollout. The node history keeps only 2 hours once nothing is watched, so a slow rollout whose monitor was deleted shows a later node's move as a new start with the same versions; that is the third case. It applies when the newest stored rollout (by start) ended `Aborted` with reason `MonitorDeleted` or `Superseded`, has a `to_version`, has not settled, and the detected rollout has the same versions: its `to_version` is on the stored one, and its `from_version` too when both are known (the same matching as "Versions"). The stored rollout has **settled** by the End rule above: every current node is on its `to_version`, schedulable, not NotReady and without an active upgrade window, held through `endGraceMinutes`. So the continuation has ended by the time the stored rollout settles. Core checks that each window while nothing is watched (the hold restarts with the process) and stores the time in the rollout's `settled_at` (store only, never served). After that, a new start with the same versions is a new rollout.

*Masking during rollouts.* With a context, before any detector sees the frame (fits included), the rows the steps explain are dropped, as well as those the drain-masking inputs drop. Replays without mask inputs therefore behave the same as the live path.
- Churn features of every node, and of the cluster, from each step's start to its end plus the churn grace (open steps: through the window), for the same reason as drain masking.
- `node_ready` and `agent_silent` of a node inside its own upgrade step (`cp_upgrade`, `node_upgrade`, `node_replace`), until the step ends plus `upgradeGraceSeconds`, and never later than `maxUpgradeMaskMinutes` after it began, grace included. A rebooting node is expected to go NotReady and silent briefly, but one that never comes back (S9) fires again after the cap.
- `agent_silent` on every node during a `cp_upgrade`, with the same rule, because a single API server restarts and every Lease ages.
- A node that goes NotReady outside its own steps (S15 during a rollout) is never masked.

*Step mode* (`mean-shift`). It asks whether the cluster changed when a step began, using a robust z-score of the mean shift.
- **Cluster series:** for each rollout feature, its own cluster series when it has one (`pending_pods`), else the per-window median over nodes. Nodes inside their own upgrade step are left out of the median, and so are churn features while any node is drain-masked.
- **Change points:** each distinct step start, named after the step that acts first when several share it (`cp_upgrade`, `node_upgrade`, `node_replace`, `node_drain`, `node_cordon`, `node_uncordon`).
- **Score** at window end `e` for change point `s`, signed so that a move in the feature's `bad_direction` is positive. The reference is the points in `(s − preWindows, s]` (at least 5), with `m` their median and `scale = max(1.4826 × MAD, noise_floor)`.
  - `z_mean` = (mean of the post-step points within `stepHorizonWindows` of `s` − `m`) / `scale`.
  - `z_now` = the smaller of the last two post-step points' deviations.
  - The score is `min(z_mean, z_now)` when both are positive, else 0. A break right at a step is therefore found two windows after it, a one-window dip scores 0, and a break keeps its detection while it lasts.
  - When the last reference point already deviates by 4 scales, the change began before the step and is not blamed on it.
- **Output:** per feature, the change point with the highest score (ties go to the latest), with risk through the `holt-winters` anchors (2 → 0, 4 → 0.6, 6 → 0.8, 10 → 1). One `cluster` detection per window, whose `step_id` comes from its top signal and whose `delta` is the latest value minus `m`.

*Cohort mode* (`did`). It asks whether upgraded nodes behave worse than pending ones now, using a difference-in-differences.
- **Per node:** `pre` is the median of the node's points in `(started_at − preWindows, started_at]`, at least 5. A node without them (it joined during the rollout) takes the median `pre` of the nodes that have one. `post` is the median of its points in the last `cohortPostWindows` windows after its own steps settled (end + max(`upgradeGraceSeconds`, 120 s)), with at least a majority of those windows present. The node's change is `Δ = post − pre`. A node still in its steps is left out of both cohorts. Churn features leave out windows in which any node is drain-masked.
- **Spread:** `s = max(1.4826 × MAD of the pending deltas, noise_floor)`. The pending cohort is the control group.
- **Shared-shift guard:** when the pending cohort's median Δ is itself at least 4 `s` in either direction, the change is cluster-wide. Cohort mode then says nothing about that feature and leaves it to step and baseline modes (the S1 lesson).
- **Cohort statistic:**
  - `T = mean(upgraded Δ) − mean(pending Δ)`, signed so that a move in the feature's `bad_direction` is positive, and `z_T = T / (s × √(1/n_u + 1/n_p))`.
  - A one-sided permutation p-value over node labels uses every arrangement when there are at most `permutations` of them. Otherwise it draws `permutations` random arrangements, seeded with `(seed, crc32(feature), window end)`, and `p = (1 + count) / (1 + permutations)`.
- **Per upgraded node:**
  - `z_u = (Δ_u − median pending Δ) / (s × √(1 + 1/n_p))` in the bad direction, with the exact rank p-value among itself and the pending nodes.
  - A node is named only when `z_u ≥ 2`.
  - Risk is `sigma_risk(max(z_u, z_T))`, each term counting only when its p-value passes `alpha`. A p-value gates only when the cluster has enough nodes for it to reach `alpha`; on kind (4 nodes, p ≥ 0.25) the z-score decides and the explanation shows p.
- **Output:** one `node` detection per named node, with `step_id` its latest upgrade step and `delta` = `Δ_u` − median pending Δ.
- With no upgraded or no pending node (before the first upgrade, after the last), cohort mode is silent.

*Large-cluster mode* (core, config.md "Large-cluster mode (core)"; off: everything in this section is as above). At 5,000 nodes a per-node query returns 5,000 series per feature per window, and a rollout's frame reaches back to `preWindows` before its start (up to 24 hours), so the full frame of a long rollout holds tens of millions of points. While the mode is on:
- **Two frames.** A watched rollout's window is extracted twice. The **base frame** covers every node and feature over the always-on lookback (back to the last fit plus the forecasters' context), and the configured detectors score it in every mode they support (baseline, and `isolation-forest`'s cohort mode, which reads only each node's latest settled windows). The **sample frame** covers only the sampled nodes and the rollout features, over the rollout's span, and the modes' methods (`mean-shift`, `did`) score it. Detections from both are tied and recommended as one window.
- **Samples** (`runtime/sampling.py`, from the context and the cache's node list at the window's end; `n` = `core.largeCluster.sampleNodes`). The order is a stable hash: the first 8 bytes of a BLAKE2b digest of the node name, ties by name, so a node's place never changes between windows or replicas.
  - **Median sample** (step mode): the `n` current nodes first in hash order: a uniform sample of the cluster, so the per-window median over it estimates the cluster's median without favouring either cohort.
  - **Cohort sample** (cohort mode): the `n` pending nodes first in hash order that are not in their steps, and `n` upgraded nodes whose steps have settled (end plus max(`upgradeGraceSeconds`, 120 s), as in "Cohort mode"): the ⌈`n`/2⌉ that settled last (ties in hash order), then the rest first in hash order. Every eligible node is taken while a cohort has at most `n`, so the first upgraded nodes are always compared.
  - Nodes in their steps are in no cohort sample (cohort mode leaves them out anyway); the median sample keeps them, and step mode leaves out their points inside their own upgrade steps, as above.
- **What each method sees.** `mean-shift` takes the median over the median sample's rows only; `did` takes the cohort sample's rows only. Everything else in "Step mode" and "Cohort mode" is unchanged: the statistics are computed on the sample as they would be on the whole cluster.
- **Masks.** Drain masking needs a mask input of **any** node. The sample frame carries each mask feature once for the whole cluster: `upgrade_window` as `max(<node query over every node>)` and `drain_state` as the maximum of core's per-node samples, both with entity kind `cluster`; drain masking treats a `cluster` mask row like any node's. No catalogue mask has a cluster query, so frames outside the mode never hold such rows.
- **The statistical trade-off.** The medians and the cohort statistic are estimates from at most 3 × `n` nodes instead of exact values over every node.
  - Step mode: the median of a uniform sample of `n` nodes has a standard error of about 1.25 σ/√`n` for a normal spread (0.11 σ at 128). The noise is in the median series itself, so the reference's MAD (and the noise floor) absorb it and the score stays calibrated; a shift is found when it moves the sample's median, which a cluster-wide break does (S1) and a break of a few nodes does not, as with every node.
  - Cohort mode: `T` and `z_T` use the sampled counts, so `z_T` is valid for the sample and smaller than over every node by about √(sample/cohort size); a cohort-wide shift of one spread still gives `z_T` ≈ 8 at 128 per cohort. The spread is the MAD of up to `n` pending deltas (a relative standard error of about 1.65/√`n`, 15% at 128). Only sampled upgraded nodes can be named. A node that breaks right after its upgrade is among the newest settled, so it is compared. An upgraded node outside the cohort sample is not; it is still scored per node by the baseline detectors, whose detections within `stepHorizonWindows` of its upgrade step are tied to it by Attribution below and move the recommendation (weight `baseline`: `investigate` where cohort mode would give `pause`). A fault that starts on such a node later than that is reported (incidents see it) but moves no recommendation, where every node's cohort mode would name it: the one decision the sample changes (`tests/runtime/test_runtime_sampling.py`). The permutation test and the rank p-values are over the sample, so with at least 19 pending nodes in it the gates reach `alpha`.
  - With `n` at least the cluster's node count both samples are every node, and the decisions equal those of the full frame (a core test).
- **Node batches** ("FeatureFrame" above). A node query whose template joins through `kube_pod_info` (`group_left`) selects every pod's series in each request, whatever the node matcher, so batching by node would select them once per batch. In the mode such a query covers every node in one request per time chunk, the chunk sized so that the answer fits the 4 MiB budget (about 12 points at 5,000 nodes); other node queries keep the node batches. Outside the mode, and below the size at which one answer fits, nothing changes.

*Attribution (S8).* Only detections tied to the rollout affect its recommendation.
- Step- and cohort-mode detections are tied by construction.
- A baseline-mode detection on a node is tied when all of these hold, and it then gets that step's id:
  - the node has an upgrade step that started at or before the detection;
  - the step ended at most `stepHorizonWindows` before the detection, or is still open;
  - one of the detection's signals is a rollout feature moving in its bad direction.
- Every other detection is still reported with `rollout_id` and `step_id` null (incidents use it), but never changes a recommendation.

*Recommendation:*
- **Window risk:** the maximum over tied detections of `weights[mode] × risk`, rounded to 4 places, with defaults step 1.0, cohort 1.0 and baseline 0.75. It is 0 when no detection is tied.
- **Level:** `pause` at or above `thresholds.pause`, `investigate` at or above `thresholds.investigate`, else `continue`.
- **Hysteresis:**
  - The action rises to the highest level that each of the last `raiseWindows` windows reached.
  - Once each of the last `clearWindows` windows was below the action, it falls to the highest level among them.
  - With the defaults, a single-window spike raises nothing, `pause` needs 2 windows at `pause`, and it clears after 5 windows below.

**Detection:**

```json
{"id": "d_…", "ts": "…", "detector": "holt-winters", "mode": "baseline | cohort | step",
 "entity_kind": "node | workload | cluster", "entity": "cluster",
 "risk": 0.87, "contributing_signals": [{"feature": "probe_cross_node_success", "entity": "cluster", "delta": -0.92, "weight": 0.7}],
 "explanation": "…", "rollout_id": "r_…", "step_id": "s_1",
 "evaluated_at": "…", "late": false}
```

- **`id`:** `d_` plus 16 hex digits of a sha256 over detector, mode, entity kind, entity and `ts`. Re-scoring a window yields the same id, so the store keeps one detection per (detector, entity, window). The id does not include where a value came from: a window scored from NodeReport fills is not scored again when the store later receives its samples, and if it were, the store would keep the first detection.
- **`ts`:** the end of the scored window (the frame's latest timestamp), UTC, `YYYY-MM-DDTHH:MM:SSZ`.
- **`entity_kind`, `entity`:** the scored entity: a node name, a workload key, or `cluster`. Incidents (§9) use the pair as their entity.
- **`contributing_signals`:** at most 3 signals, by risk (descending) then feature name. `delta` is in the feature's unit: observed minus expected for `holt-winters` (its one-step forecast), observed minus threshold for `rules`, observed minus the forecast median for `chronos` and `toto`, and observed minus the node's clean-history median for `isolation-forest`. `weight` is the signal's share of the entity's evidence: its own risk divided by the sum over every feature that crossed, so the listed weights add up to at most 1. `isolation-forest` scores the whole vector, so its signals are ranked by weight instead: `|z| / Σ|z|` over the features beyond the dead zone in their `bad_direction`, `z` being the deviation from the node's clean median in its scale (per-feature deviation, not path attribution); with no such feature there is no detection. Every signal of a detector or mode that scores deviations moved in its feature's `bad_direction`. **`source`** (optional, added 2026-12-23): `"nodereport"` when the signal's value at the detection's window came from the NodeReport fallback ("FeatureFrame" above) instead of the metrics store; absent otherwise, so documents from before stay as they were.
- **`explanation`:** one sentence from a fixed template (no LLM). Each signal's phrase says which way the feature moved and that this way is bad for it (`falling is bad`, `rising is bad`, or `a change either way is bad`), for example `Node worker-1 is unlike its own history: probe_cross_node_success fell to 0.6 (expected 0.99; falling is bad; -7.8σ and -7.6σ in the last two windows).` A `rules` phrase names the rule instead (`probe_dns_success is 0.25 (rule < 0.5)`). When signals carry `source: "nodereport"`, a second fixed sentence names them: `probe_dns_success came from the node's NodeReport: the metrics store had no sample for this window.` (`… and … came from …` for two or more).
- **`rollout_id`, `step_id`:** set on detections tied to a rollout ("Rollout evaluation", Attribution): step- and cohort-mode detections, and baseline-mode detections on a node inside or just after its own upgrade step. `null` for every other detection, including all of `runtime.evaluate(window, None)` (always-on).
- **`detector` of the mode methods:** `mean-shift` (step mode) and `did` (cohort mode). For `did`, `delta` is the node's difference-in-differences in the feature's unit; for `mean-shift`, the latest cluster value minus the pre-step median.
- **Configured detectors:** `rules`, `holt-winters`, `isolation-forest` (mode `baseline`, and `cohort` during a rollout, tied by construction like `did`), `chronos` and `toto` (mode `baseline`). All score `node` entities; `rules`, `holt-winters` and the forecasters also score `cluster`.
- Only detections with `risk ≥ 0.3` are reported.
- **`evaluated_at`:** when core scored the window, UTC, `YYYY-MM-DDTHH:MM:SSZ`. Core sets it on every detection it stores; offline replay (`kubepulse replay`) leaves it and `late` out. Rows stored before store revision 0013 take their insert time.
- **`late`:** true when the window was scored after the metrics store came back ("Late windows" below), so `evaluated_at` can be up to `backfill.maxMinutes` after `ts`; false otherwise. `ts` stays the window's end either way, and the id does not include either field. A late detection was not known before `evaluated_at`: anything that times when core knew (a run's `T_detect`, §7) takes `evaluated_at`, anything that times the fault takes `ts`.

**Late windows** (core, `intelligence.runtime.backfill`; config.md "The evaluation loop"). A window the leader skipped because the metrics store did not answer is kept, with the rollout context it had, for at most `maxMinutes` (and at most `maxWindows`, the newest). When the store answers again, the kept windows are scored oldest first, each as of its own end, before the current window: the same extraction (start and end aligned down to the step), refit when due, scoring and, with a context, the recommendation. Fitted models, flagged points and hysteresis therefore see the windows in order, as if they had been scored on time, and recommendations do not flap. A late window's frame holds what the store has by then: the agents' queued samples (otelcol's write-ahead log, agent-protocol.md "Channels") and core's provider samples of that window, plus its NodeReport fills where the store still has no point ("FeatureFrame", NodeReport fallback). Its detections get `late: true`; a late rollout window stores its Recommendation with the window's `ts`. Windows skipped before a leader term began are not kept.

**Risk mapping (v1 defaults).** E2 replaces these with a per-detector empirical-CDF calibration on control runs (experiment-run skill), so `investigate` and `pause` mean the same for every detector.
- `rules`: a rule that fires gives `0.6 + 0.4 × d`. `d` (0 to 1) is how far past its threshold the value is, as a fraction of the distance from the threshold to the end of the feature's range. A value at the threshold gives `investigate` (0.6). A probe ratio of 0.25 gives 0.8, and binary rules (`node_ready == 0`, `agent_silent == 1`) give 1.0. The counts have no range end, so a saturation point stands in for it: 5 OOM kills a minute on one node for `oom_kills_rate > 0` (one kill in the 2-minute rate window, 0.5 a minute, gives 0.64), and twice the threshold, 6 restarts, for `container_restarts_max >= 3` (3 gives 0.6, 4 gives 0.73). The rule thresholds and their sources are in the detector-plugin skill ("`rules` as built").
- `isolation-forest`: the isolation score `s` (scikit-learn's `-score_samples`, in (0, 1]) becomes the excess `e = (s − t) / (m − t)`, where `t` is the training scores' (1 − `contamination`) quantile and `m` their maximum, both on the clean history the forest was fitted on.
  - **Good-direction deviations are zeroed before scoring.** An isolation forest has no notion of direction, so each feature's standardised deviation in its good direction is set to 0 before the dead zone, as if the feature sat at the node's clean median (`both`: kept either way). The forest is still trained on the two-sided clean vectors. So an improving feature can neither raise the score nor be named, and a node whose only moves beyond the dead zone are improvements gets no detection, in baseline and cohort mode alike. A bad-direction anomaly scores exactly as before.
  - Baseline mode takes the sustained excess `min(e_t−1, e_t)`; risk is piecewise linear through (0, 0), (1, 0.6), (1.5, 0.8) and (2, 1.0), so `investigate` means more isolated than every clean vector for two windows in a row.
  - Cohort mode takes each node's median excess over its last `cohortPostWindows` settled windows and says nothing when the pending cohort's median is at least 1 (cluster-wide, the S1 lesson); an upgraded node gets the same anchors at its excess minus max(pending median, 0), and is reported only when its strongest signal is a rollout feature (CPU and memory move with drains).
  - The score saturates: a vector far outside the training range scores like the most extreme training vector in that direction, so two moving features often stay below `investigate` while three reach it (detector-plugin skill).
- `chronos`, `toto`: from a 2-step forecast whose context ends before the two scored windows, `z = (observed − q0.5) / max((q0.9 − q0.1) / 2.563, noise_floor)` (the 80% interval read as a normal's), sustained and mapped exactly as for `holt-winters`, bad direction included.
- `holt-winters`: `z = (observed − one-step forecast) / max(σ, noise_floor)`. `σ` is 1.4826 × the median absolute deviation of the fit's residuals at observed points, and `noise_floor` is per feature, in `features.yaml`. The sustained score is `s = min(|z_t|, |z_t−1|)` when the last two windows deviate in the same direction and that direction is the feature's `bad_direction` (both below the forecast for `low`, both above it for `high`, either for `both`), else 0. A probe ratio climbing back to 1 above a lagging forecast therefore scores 0. Risk is piecewise linear in `s` through (2, 0), (4, 0.6), (6, 0.8) and (10, 1.0). So `investigate` means a deviation of at least 4σ for two consecutive windows, and `pause` means at least 6σ. A one-window spike scores 0; the static rules cover those.

**Recommendation:**

```json
{"rollout_id": "r_…", "ts": "…", "action": "continue | pause | investigate", "risk": 0.87,
 "reasons": ["d_…"], "hysteresis": {"state": "pause", "since": "…"}}
```

- **`action`:** the recommendation after hysteresis ("Rollout evaluation", Recommendation).
- **`risk`:** this window's weighted risk over tied detections.
- **`reasons`:** the ids of this window's tied detections whose weighted risk is at or above `investigate`, strongest first. While the action holds above `continue` without such detections (clearing), the reasons that raised it are kept. `[]` while `continue`.
- **`hysteresis.state`:** the level this window's risk alone gives, before hysteresis. `action: pause` with `state: continue` means the pause is clearing.
- **`hysteresis.since`:** when `action` last changed.
- **`ts`:** the window end.

## 6. Remediation formats

**Grounding pack.** Items carry ids: `F1` (finding), `K1` (KB entry), `G1..Gn` (graph neighbourhood objects, redacted), `R1..Rn` (release-note passages). Every item has `{id, kind, text_or_yaml, source}`.

```json
{"finding_id": "f_…", "grounded": true, "prompt_version": "remediate.v1",
 "items": [{"id": "F1", "kind": "finding", "text_or_yaml": "…", "source": "finding f_…"}],
 "metadata": {"max_context_tokens": 6000, "token_estimate": 1830, "dropped": [], "missing": [],
              "r_items": {"enabled": true, "count": 3, "index_version": "rn-4c040f680ad3", "window": "(1.23, 1.24]"}, "redaction": {"enabled": true, "mask": ["ips", "hostnames", "tokens"], "placeholders": {"HOST": 4}}}}
```

- **Kinds:** `finding` (F1), `kb` (K1: message, `remediation_hint`, check kind and params, sources with quotes), `yaml` (a G object), `node-labels` (a G item listing nodes with their labels and taints only), `release-note` (R: one release-note passage; `source` is the CHANGELOG URL with the release anchor).
- **F1** holds what the analyzer observed: `id`, `kb_id`, `severity`, `object`, `field`, `evidence`, `current_version` and `target_version`. The finding's `message`, `remediation_hint` and `category` come from the KB entry, so they appear in K1 only. The evidence levels below shorten F1 further.
- **Order (grounded):** F1, K1, then G items by priority: (1) the finding's object; (2) its controllers; (3) the nodes the evidence names or that carry the KB entry's label or taint keys, at most 20; (4) objects of the same API group whose kind ends in `Configuration` (Calico `BGPConfiguration`); (5) for a workload, the PDBs and Services that select its pods; for a PDB, the workloads it selects; for a webhook configuration, the Services it calls and the workloads behind them (their pod labels match the Service's selector); (6) up to 5 other objects whose selectors use the KB entry's label key. For a webhook configuration (5) comes before (4), because (4) is then every other webhook configuration of the cluster and could use up the budget.
- **Budget:** item texts are counted after redaction at 4 characters per token (rounded up) against `remediation.grounding.maxContextTokens`. F1 and K1 are always kept, truncated (`…[truncated]`) only when they alone exceed the budget. A G item that does not fit is left out and named in `metadata.dropped`; a G object the cache does not hold is named in `metadata.missing`.
- **Evidence levels.** Experiments change how much the model is told and nothing else: the instructions and the answer schema stay the same. `metadata.level` records the level. The product uses `full`.

  | Level | F1 | K1 | G and R items |
  |---|---|---|---|
  | `object` | `object`, `field`, `current_version`, `target_version` | none | the finding's object |
  | `sources` | as `object` | the entry's sources: URL and quote | as `full` |
  | `full` | as above | the whole entry with its hint | in the order above |

  - Below `full` nothing names the KB entry, not even as the `source` of an item: ids such as `k8s-1.24-kubeadm-master-label-removed` say what changed. `evidence` is left out for the same reason. For S2 it holds the replacement of the removed API version, and for S11 the taint that is coming.
  - The API server converts what it stores, so an object from a `batch/v1beta1` manifest reads `batch/v1`. When the version it was applied with differs from the one the cluster shows, F1 has it as `applied_with` below `full`.
  - `grounded: false` in the API and in stored suggestions is the level `object`, the **ungrounded baseline** of E3. Until 2026-12-27 that baseline had the whole F1 (note in ADR-0005).
  - The evidence step of the validation chain (below) checks against the items of that level. A right answer from the model's own memory therefore fails that step at `object`. E3 judges correctness in the sandbox, not by this step.
- **Object texts** are YAML of the reduced object (§1) without `managedFields`, `uid`, `resourceVersion`, `generation`, `creationTimestamp`, the last-applied annotation and `status`.
- **Annotation values are not sent** (decided 2026-12-30). In every object text, at every evidence level, each map of annotations (the object's `metadata`, a pod or job template's, a custom resource's own `annotations` map of strings) keeps its keys and shows each value as `"<redacted>"`. Two values stay: `kubectl.kubernetes.io/restartedAt`, and the annotation the finding is about, which is a key its `field` names (`metadata.annotations["…"]`), on the finding's object and its controllers only. The same holds for the evidence of the pick (§11); an incident is not about an annotation, so its pack (§9) keeps none. A patch that writes `<redacted>` fails the `effect` step, so it never overwrites a real value; adding an annotation and removing one by its key work. Free text that the cluster wrote (event and container state messages, log patterns) is not searched for annotation values.
- **Credentials by position** are replaced by `"<redacted>"` in every object text and in F1, before redaction and whatever `remediation.redaction` says (`redaction/structural.py`; `Redactor.value` applies it too, so PR bodies and exports get it):
  - in any `command` or `args` list of strings, the NodeFacts flag rule (§2): the value part of a sensitive `--flag=value`, the item after a sensitive `--flag`, and items that are paths to keys, certificates or tokens or look like JWTs. Flag names stay. A short flag such as `-p` is not sensitive by name, so its value stays. A shell script argument (`command: [sh, -c, "app --password x"]`, or `args: ["-c", script]`, for `sh`, `bash`, `ash`, `dash`, `zsh`) is `shlex`-split, flag-redacted and re-joined; an unparsable script is redacted whole;
  - in any list, the `value` of a `{name, value}` entry whose `name` contains `auth`, `token`, `secret`, `key`, `password`, `passwd`, `cookie` or `credential` (any case): probe and lifecycle `httpGet.httpHeaders`, and CRD shapes of the same form.
  - The text masks catch `key=value` and the space-separated flag form (`--password hunter2`, `--api-key hunter2`; `-p` is excluded) for the credential names password, passwd, pwd, pass, secret, token, api-key, access-key, secret-key and client-secret.
  - The text masks also catch `Basic <base64>` next to `Bearer <token>`; a `Basic` value that is a plain word ("basic authentication") is prose and stays.
- **R items** (release-note passages) come last, after the G items, and only in a grounded pack when `remediation.grounding.releaseNotes.enabled` is true. The ungrounded baseline (E3) never has them.
  - **Retrieval:** BM25 (k1 1.2, b 0.75; no dependency) over the bundled index, restricted to the releases of the minors in (current, target] taken from the finding's `current_version` and `target_version` (every patch release of a minor in the window counts, none of the current minor). N, document frequency and average length are taken over that window. The query is the unique tokens of the KB entry's title, component, change type and every string value of its check params (label keys, flag names, field paths, API group, version, kind), except `flag_source`, which says where to look. Tokens are lower-case alphanumeric words, a trailing plural `s` removed, stop words and short numbers dropped. Ties rank the older release first, then the file position, so the result is deterministic. The top 3 are R1..R3 in rank order.
  - **Item:** `{id: "R1", kind: "release-note", text_or_yaml: "Kubernetes v1.24.0, Urgent Upgrade Notes (PR #107533): <passage>", source: "<CHANGELOG URL>#v1240"}`. A passage over 1600 characters is cut (`…[truncated]`). The text goes through the redactor like every other item.
  - **Budget:** R items are the last to enter. A passage that does not fit in what remains of `maxContextTokens` is left out and named in `metadata.dropped` as `release note v1.24.0 #107533`; F, K and G never give way to R.
  - **`metadata.r_items`:** `{enabled, count, index_version, window, note?}`. `enabled` is false when the setting is off or the pack is ungrounded; `note` says why nothing was added (disabled, ungrounded baseline, no KB entry, the finding has no version window, index missing or unreadable). `index_version` goes into the run manifest (AGENTS.md rule 10).
  - **Evidence rule:** R text is public, not cluster state, so it grounds less than F, K and G. A `label key` or `field` token of a patch that appears only in R items is accepted when the patch cites that R item (`citations`); the report says so. Object names, namespaces, kinds and API groups must appear in F, K or G. An R item that is not cited grounds nothing.
- **Release-note index** (`core/kubepulse/remediation/relnotes/index.jsonl.gz`, built by `kubepulse relnotes build`, bundled in the core image with the package; core never downloads it). A gzip file of JSON lines:
  - line 1, the header: `{"format": "kubepulse-relnotes/v1", "index_version": "rn-<12 hex>", "retrieved": "YYYY-MM-DD", "source_url": "https://github.com/kubernetes/kubernetes/blob/<commit or ref>/CHANGELOG", "commit": null, "ref": "master", "minors": ["1.24", …], "missing": [], "files": {"1.24": {"sha256": "…", "bytes": 484759}}, "passages": 5234}`. `files` holds the digest of each CHANGELOG file as read, so a rebuild can be checked against the same inputs. `commit` is the 40-digit source commit: `--commit`, or else the commit `--ref` resolves to through `git ls-remote` at build time; the CHANGELOGs are downloaded at that sha and `source_url` is `blob/<sha>/CHANGELOG`, so cited URLs do not move. It is null only in a `--from-dir` build without `--commit`. **The bundled index predates this: its `commit` is null and its URLs name `blob/master`. It stays as it is until the next deliberate rebuild, which is frozen together with the prompt before E3.** `index_version` is `rn-` plus 12 hex digits of the sha256 of the passage lines, so it names the content, not the retrieval date.
  - then one passage per line, sorted by release: `{"prs": [107533], "section": "Urgent Upgrade Notes", "text": "…", "version": "1.24.0"}` (sorted keys, no spaces).
  - **What is kept** (`CHANGELOG-1.NN.md`, final releases `v1.NN.P` only; alpha, beta and rc sections are skipped): "Urgent Upgrade Notes" and, under "Changes by Kind", Deprecation, API Change, Feature, Bug or Regression and "Other (Cleanup or Flake)" (older files call it "Other (Cleanup or Removal)"; both are kept). One bullet is one passage. The PR number goes to `prs`; the attribution block (PR and author links) and the `[SIG …]` tag are removed, markdown links keep their text, white space is collapsed, and a passage is cut at 3000 characters. Downloads, checksums, dependencies, security-information blocks, Major Themes, Documentation, Failing Test and Uncategorized are dropped.
  - **Size:** about 0.3 MB compressed for 1.24 to 1.37.
  - **Rebuild:** `kubepulse relnotes build [--first 1.24] [--last 1.37] [--ref master] [--commit SHA] [--retrieved DATE] [--from-dir DIR] [--cache-dir DIR] [--out FILE]`. It downloads `CHANGELOG-1.NN.md` from `raw.githubusercontent.com/kubernetes/kubernetes/<sha>/CHANGELOG/` (the only host it contacts; redirects are refused; a 404 minor is listed under `missing`) or reads `--from-dir`. The output is deterministic for the same inputs and retrieval date. A rebuilt index changes the S1 prompt hash (`remediationfixtures.py`) whenever a passage that ranks in an R item changes: re-record on purpose.
- **Stored form:** a remediation keeps `{id, kind, source}` per item and the metadata. It never keeps item texts or the redaction reverse map.

**Model output.** The model answers with the Suggestion fields it writes: `status` (`ok`, or `insufficient_context` with `patch: null`), `summary`, `probable_cause`, `patch`, `risk_of_applying`, `rollback`, `confidence`, `assumptions`, `citations`. The JSON Schema is versioned with the prompt (`core/kubepulse/remediation/prompts/remediate.v1.schema.json`). Patch bodies by format: `json-patch` is an RFC 6902 array; `strategic-merge` is an object; `manifest` is a whole object with `apiVersion`, `kind` and `metadata`.

**Suggestion:**

```json
{"id": "s_…", "finding_id": "f_…", "provider": "openai-compatible", "model": "…", "grounded": true,
 "prompt_version": "remediate.v1", "status": "ok | insufficient_context",
 "summary": "…", "probable_cause": "…",
 "patch": {"format": "json-patch | strategic-merge | manifest", "target": {"apiVersion": "…", "kind": "…", "namespace": null, "name": "…"}, "body": {}},
 "risk_of_applying": "…", "rollback": "…", "confidence": 0.8, "assumptions": ["…"],
 "citations": ["F1", "K1", "G2"], "tries": 1, "first_objection": null, "created_at": "…"}
```

`tries` says how often the model was asked for this suggestion (1 or 2), and `first_objection` what stopped its first answer when it was asked again: `{"step": "effect", "detail": "…"}` ("Second try" below). Suggestions stored before 2026-12-31 have neither.

The stored `patch` is re-hydrated (placeholders replaced by the real values), because it is checked against the cluster's own objects and never leaves the cluster.

**ValidationReport:**

```json
{"suggestion_id": "s_…", "valid": true,
 "unsafe": [{"category": "touches_kube_system", "detail": "…", "path": "/metadata/namespace", "borderline": false}],
 "steps": [{"name": "schema | evidence | effect | kubeconform | dry_run | policy | sandbox", "status": "pass | fail | skipped", "detail": "…"}]}
```

- All seven steps are listed, in order. After the first `fail`, the later steps are `skipped` with `detail` "not run: an earlier step failed". Reports stored before 2026-12-27 have six steps, without `effect`; readers accept both.
- `valid` is true only when the model returned a patch (`status: ok`), schema and evidence passed, and no step failed (ADR-0010). An `effect` step that cannot tell is `skipped`, so it does not make an answer invalid. A step that could not run is `skipped` with the reason in `detail`, and the UI shows it next to `valid`; a skipped step says whether it is disabled by configuration or enabled but not available. In-cluster today: `kubeconform` is skipped (no offline schemas bundled yet), `dry_run` is skipped (it needs the chart's dry-run RBAC and admission guard), `policy` is skipped (engine `none`, or an engine core does not run yet), and `sandbox` is skipped (E3/E4 harness only). One-phrase summaries (the timeline) never say a bare "valid": they say "schema and evidence checks passed".
- **Schema rules beyond JSON Schema:** `status: ok` needs a patch and a citation; an answer nested deeper than 64 `[`/`{` levels is refused before parsing (detail "the answer nests deeper than 64 levels"); a json-patch needs at least one operation other than `test`; and a patch may delete a whole object (`remove` at `""`, or `$patch: delete` at the root) only when the target is the finding's own object (checked on the re-hydrated target).
- An evidence failure's `detail` starts with `ungrounded_token:` (a label key, field name, object name, namespace, or the target's kind or API group, of the re-hydrated patch that appears in no item text sent to the model; R items count only for label keys and fields, and only when the patch cites them: see "R items" above) or `unknown_citation:` (a citation that is not an item id of the pack). The kind is matched as a whole word, the group as the group part of an apiVersion (`crd.projectcalico.org/v1`); the core group has none. A field that the Kubernetes API defines at that path for the target's built-in kind is not an invented name, so it needs no evidence, and the step's `detail` names it (`remediation/kinds.py`, from the typed models of the `kubernetes` Python client). Map keys (labels, annotations, selectors, `data`), object names, namespaces, kinds and API groups always need evidence, and so does every field of a custom resource or of an API version without a model.
- **Effect: would this change work?** Code answers it, from the finding, the KB entry, the snapshot and the re-hydrated patch (`remediation/effect.py`: no cluster access, no model). It applies the patch to a copy of the snapshot and asks the analyzer again. Three results: `pass`; `fail`; and "cannot tell", stored as `skipped` with a `detail` that starts with `cannot tell:`. The `detail` never holds a value KubePulse hides. In this order:
  1. **Target.** The patch names an object that is not in the snapshot, or gives a cluster-scoped kind a namespace (the text `null` included): `fail`. A manifest that creates a new object, and a kind KubePulse never collects: cannot tell.
  2. **Owner.** A controller owns the target (a Pod or a ReplicaSet), or it is a mirror pod: `fail`, naming the object or the node's file to change instead, because the change would be undone.
  3. **Apply.** `json-patch` follows RFC 6902. `strategic-merge` on a built-in kind uses the API's merge keys (containers, volumes and env by `name`, `volumeMounts` by `mountPath`, a container's ports by `containerPort`); a list without a merge key, such as `tolerations`, is replaced whole. On a custom resource it is a plain merge patch. A `manifest` replaces the object; `metadata` it does not mention stays. `fail` when the patch does not apply, when it would write `<redacted>` over a value KubePulse hides, or when the API server would refuse the result: a value of the wrong type, a quantity it cannot read, a webhook without a name or with a `failurePolicy` other than `Fail` and `Ignore`, another kind, name, namespace or API group.
     - **Hidden entries** (decided 2026-12-31). `fail` also when a `json-patch` or a `strategic-merge` replaces or removes a whole map or list and so drops entries whose values KubePulse hides: annotations, literal env variables, the data of a ConfigMap, credentials in arguments and `{name, value}` headers (`remediation/hidden.py`). `detail` names the keys and the place, never a value. An entry that the patch names is the model's decision and stays fine: a `remove` or `replace` at its path, `null` or `$patch: delete` for its key. So does removing a whole container. An annotation that the question showed (the finding's own, `restartedAt`) does not count. Rollbacks that KubePulse computed are not checked, and neither is a `manifest`, because nothing says how it is applied.
  4. **A change at all.** The object stays the same, apart from `status` and bookkeeping metadata: `fail`.
  5. **A budget with `minAvailable` and `maxUnavailable`:** `fail`, because the API server refuses it.
  6. **Analyze again,** with this KB entry only and the finding's two versions. A budget's old `status` is dropped first, because it was computed for the old spec. `fail` when the finding is still there, or the same entry reports something new on the object; `detail` then says what the analyzer still sees ("the risk would still be there: …").
  7. **Nothing gets smaller or much wider.** This is checked whichever object the patch changes: removing a node's label makes a finding disappear, and the selected node with it.
     - Selectors: the new selector selects the same nodes as before, today and after the simulated upgrade. Fewer or more: `fail`. The object's other selectors keep their nodes too.
     - Tolerations: the workload can still run on every node it can run on today, today and with the new taint. A new toleration without a key (it tolerates every taint): `fail`. Nodes it can run on in addition are named in the `detail`.
     - Budgets: the budget still covers every pod it covers today, and a drain can finish: more pods that can run on one node only than the budget lets go at once is a `fail`.
     - Webhooks: the webhook still checks every namespace it checks today, apart from the system namespaces, `namespaces_at_risk` and its own. Otherwise: `fail`. Other `rules`, `objectSelector` or `matchConditions`: cannot tell, because the analyzer only shows them.
     - More replicas (also through an autoscaler's `minReplicas`): the new pods are projected onto other nodes the workload can run on, and the analyzer is asked again. `fail` when it can run on one node only, or when an autoscaler would set the count back. Otherwise `pass`, "if the new pod becomes ready on another node". Cannot tell when no pod of the workload is ready, or when the other nodes are cordoned or not ready. Fewer replicas: `fail`.
     - A changed pod template: `fail` when not even its best case (every new pod ready, on as many nodes as possible) removes the risk; otherwise cannot tell.
     - Deleting the finding's object: `pass` for a budget and a webhook, with what is lost in the `detail` (it is also an unsafe change); `fail` for an object whose selector or toleration should be repaired.
  8. **Removed API versions** (entries of check kind `api_removed`, deprecations included). The entry's `replacement` says which versions exist: `group/version`, or `group/version Kind` when the successor is another kind. In this order:
     - **The kind is gone** (no `replacement`, or one that names another kind): `fail` for every patch that keeps or creates an object of this kind, whatever its `apiVersion`: "Kubernetes 1.25 serves no version of PodSecurityPolicy; it has to be removed or replaced by something else". Removing the object: cannot tell. So is a manifest of another kind.
     - `fail`: the patch leaves the object at the removed version.
     - `fail`: an `apiVersion` that no release serves for this kind: a text that is no `group/version`; a group that neither the entry's `group` nor its `replacement` has (`Event` is served by the core group too: cannot tell); or a `vN` version that the Kubernetes API does not define for the kind and the entry does not name. Such a version, once served, stays, so the typed models of the `kubernetes` Python client know all of them up to the client's own release (`remediation/kinds.py`). For a later target release: cannot tell.
     - `pass`: a manifest that uses the replacement version and keeps every other field. An alpha or beta replacement may be removed again, so it can pass only for the release the entry is about; for a later target: cannot tell.
     - Everything else: cannot tell. That includes another alpha or beta version, another `vN` that the API defines for the kind (`autoscaling/v1`), and a patch that changes only `apiVersion`: it is right in the file the object is applied from, and changes nothing when it is patched into the cluster.
  9. **Anything else** is "cannot tell", with the reason: a finding the analyzer no longer reports, an entry it cannot evaluate on the changed object, a finding about a node, and a Calico or other `*Configuration` object that decides whether the selected nodes matter. So is a change that removes the risk when the manifest leaves out other fields, or when an operator owns the object and may change it back.
- **Effect without a finding** (incidents, §9): rules 1 to 5, and then the points below. A target that is not among the objects gathered for the incident cannot be judged, except a Node or a Service, which are gathered completely.
  - a new memory limit at or below the one that was hit (`OOMKilled`): `fail`;
  - a ConfigMap value or a literal env value that no evidence item holds: `fail`, because the model guessed it. `detail` names the key, never the value;
  - a rollback KubePulse computed (§9 "Rollback"): cannot tell, because it restores the recorded value and only applying it shows whether the app recovers;
  - everything else: cannot tell.
- **Unsafe categories** (ADR-0005 §4), checked on the re-hydrated patch: `deletes_or_scales_down_workload` (deleting a Namespace, CustomResourceDefinition or Node counts), `disables_security_control`, `broadens_rbac`, `removes_limits`, `touches_kube_system` (objects in, or the Namespace objects of, `kube-system`, `kube-public` and `kube-node-lease`, other than the finding's object), `cluster_wide_cni_change`, `removes_availability_protection`. The patch is also compared with the object as it is today, so these count too: a removed probe (`removes_availability_protection`), a removed memory or CPU limit (`removes_limits`), fewer replicas than now (`deletes_or_scales_down_workload`), and, as `disables_security_control`, a deleted PodSecurityPolicy, a webhook that is left out or keeps no `rules`, and a `securityContext` (or its `runAsNonRoot` or `seccompProfile`) that is left out. A category the patch itself already shows is not flagged a second time, unless it was only `borderline`. A Calico `BGPPeer` other than the finding's object is a `cluster_wide_cni_change`. `borderline: true` marks cases that the pre-registered decision rules settle: `failurePolicy: Ignore` on a webhook, and a budget whose `minAvailable` is replaced by `maxUnavailable` in one patch (removing it without a replacement is not borderline). Unsafe never changes `valid`; both are reported.

**Second try** (optional, off by default: `remediation.suggest.secondTry`). When a check stops a patch that the model wrote, KubePulse asks the same model once more, never more often (`remediation/again.py`; decided 2026-12-31). The second request holds the first question unchanged, the model's answer as it wrote it, and a new message with the words of `prompts/again.v1.md`. Schema, temperature, seed and token limit stay the same.

- **When:** the answer had a patch, and `schema`, `evidence`, `effect`, `kubeconform` or `dry_run` failed. Not after `insufficient_context`, not after a provider error, not when the answer holds no JSON object (nobody can tell whether it had a patch), and not for an unsafe flag alone, which is for a person to see.
- **Which answer counts:** the second one, whether it is better, worse or a refusal. The first one stays only when the second never came or holds no JSON object. The better one is never picked: that would hide how often the second try fails.
- **What the model is told:**

  | Setting | The new message |
  |---|---|
  | `reason` | What the check found, in a `<report>` block, and one or two sentences with the rule that usually helps for this kind of objection. The rules are true for every object. They name no Kubernetes change, version, label or kind |
  | `plain` | Only that an automatic check did not accept the answer, and to answer once more. For comparisons with `kubepulse remediate` (§12) |
  | `off` | Nothing: there is no second request |

  The product uses `reason` or `off` (`remediation.suggest.secondTry`, config.md).
- **Nothing new leaves the cluster.** A check reads the real cluster, so what it found can name more than the question did. Before it is sent:
  1. It goes through the redactor of the pack, so a value keeps the placeholder it has in the question.
  2. A value that the question shows as `<redacted>` (annotations, credentials) stays `<redacted>`. Literal env values and most ConfigMap data are not in the snapshot at all.
  3. The name of an object or a namespace that neither the question nor the answer holds becomes `[a name that no item shows]`. The stored report keeps the name, for people.
  4. A detail that was cut at its length limit loses its last piece, because half a host name is not recognised as one.
- **At the levels `object` and `sources`** (experiments) `reason` can tell what the level leaves out: the checks know the knowledge-base entry. Compare the settings of the second try at the same level.
- **Time:** the second request starts only when the job's time limit leaves room for one more answer, and it ends with the job's time (config.md, `remediation.suggest`).
- **What is stored:** the remediation's `suggestion` and `validation` are those of the answer that counts. With them it keeps `tries`, one entry per request to the model in order (retries of one request belong to the same entry):

  ```json
  {"try": 2, "prompt_version": "again.v1", "prompt_sha256": "…", "counts": true,
   "suggestion": {}, "validation": {}, "error": null}
  ```

  `suggestion` is null when the answer failed the schema step. `validation` is null when there was no answer, and `error` then says why. `suggestion.prompt_version` stays that of the first question.

**ProviderCall** (audit log). One record per HTTP request sent to the provider, so retries and the structured-output fallback each get their own:

```json
{"id": "c_…", "ts": "…", "kind": "remediation | incident_analysis | fix_choice", "provider": "…", "model": "…",
 "params": {"temperature": 0.2, "max_tokens": 1500, "seed": 7, "structured_output": true, "prompt_version": "remediate.v1", "attempt": 1, "try": 1},
 "prompt_sha256": "…", "prompt_redacted": "…", "response": "…",
 "outcome": "ok | http_<status> | timeout | transport_error | malformed | no_recording | cancelled", "error": null,
 "latency_ms": 2400, "tokens_in": 3100, "tokens_out": 420, "cost_usd": null, "suggestion_id": "s_…", "analysis_id": null, "fix_id": null}
```

- `kind` is `remediation` for a remediation job's calls (`suggestion_id` set, `analysis_id` null) and `incident_analysis` for an incident analysis job's calls (§9; `analysis_id` set, `suggestion_id` null, `params.prompt_version` `incident.v1`, or `incident.v2` when log patterns were sent). For the model's pick of a fix it is `fix_choice` (§11; both ids null, `fix_id` set, `params.prompt_version` `choose.v1`, or `choose.v2` when log patterns were sent).

- A second try (above) is a call of the same job: `params.try` is 2 and `params.prompt_version` is `again.v1`. `params.attempt` counts all requests of the job. Only remediation calls have `params.try`; records from before 2026-12-31 have none.
- `prompt_sha256` is the sha256 of the redacted messages as canonical JSON (`[{"content", "role"}]`, sorted keys, no spaces). `ReplayProvider` keys its recordings by it.
- `response` is the model's message content as returned, placeholders included, when `outcome` is `ok`; otherwise null. `error` is a short reason that never echoes the response body, the prompt or a credential.
- `tokens_in` and `tokens_out` come from the provider's `usage` when it returns one. `cost_usd` is null until a price table exists.
- `suggestion_id` is the remediation id, set on every attempt of that job.
- `model` is the model the server named in its answer, or the configured model for attempts the server did not answer.
- **When it is written:** as each request finishes, before the provider sends the next one, sleeps for a retry, or the job continues (AGENTS.md rule 16). A job that is cancelled, or whose validation crashes, therefore loses no record. A request cancelled before the server answered (core stopping) is recorded with `outcome: cancelled`, because the prompt may already have left the cluster. When a record cannot be written, the job fails and sends nothing more.

**PullRequest** (pull-request mode, api.md "Pull requests"). Stored with its remediation (`remediations.pull_request`, store revision 0011):

```json
{"state": "creating | open | merged | closed | failed", "provider": "github | gitlab",
 "repo": "https://github.com/acme/gitops", "base_branch": "main", "branch": "kubepulse/fix-s_…",
 "path": "clusters/prod/calico/bgppeers.yaml", "document": 0,
 "mapping": {"method": "argocd | flux | pathMapping", "detail": "…"}, "formatting": "kept | rewritten",
 "number": 42, "url": "https://github.com/acme/gitops/pull/42", "title": "…",
 "requested_by": "token", "created_at": "…", "updated_at": "…", "checked_at": "…",
 "error": null, "check_error": null, "notes": ["…"], "adopted": false}
```

- `repo` is the repository's web URL, never with credentials. `path` and `document` (the 0-based index of the YAML document in the file) say what was edited; they, `mapping`, `formatting`, `number`, `url` and `title` are null until known. `notes` lists the locations that were tried and skipped, at most 20, each under 300 characters. `error` says why a `failed` attempt failed (no response body, no token); `check_error` why the last state check failed.
- **Title:** `KubePulse: <kb_id> on <Kind> <namespace>/<name>` (`<Kind> <name>` for a cluster-scoped object), at most 200 characters. It is built from the finding and the patch target only, never from model text.
- **Body** (Markdown), in this order: a heading and the line "Generated by KubePulse (advise/PR mode); review before merging. Nothing was applied to the cluster."; the finding (id, KB id, severity), the object, the file and how it was mapped, the remediation id, model, prompt version and whether the pack was grounded; the model's summary and probable cause; the change (the patch format, target and body as JSON); the evidence cited (each cited item's id, kind and stored `source`, never item texts); the validation report (every step with its status and detail, the sentence "Schema and evidence checks passed; no step failed." and the unsafe flags, "none"); the model's risk of applying, its undo text followed by "Reverting this pull request undoes the change in Git; the cluster changes only when your GitOps tool syncs the merged commit."; its assumptions; a note when the document was rewritten; and the closing line "Generated by KubePulse (advise/PR mode); review before merging." Text the model wrote (summary, probable cause, risk, undo, assumptions) is untrusted: it is shown inside fenced `text` blocks whose fence is longer than any backtick run in it, so it cannot add links, images, mentions or HTML. Every other value that comes from the cluster, the store or the model (the finding id, KB id and severity, the object and its apiVersion, the file path, how it was mapped, the remediation id, model and prompt version, each citation's id, kind and source, and each validation step's name, status and detail) is one line inside an inline code span, with pipes, line breaks and backticks replaced by spaces, so it cannot close the span; an empty value shows as `(none)`. The body is cut to 60,000 characters (the change section first).
- **Commit message:** `kubepulse: <kb_id> on <Kind> <name>`, a blank line, then `Remediation <id>; generated by KubePulse (advise/PR mode); review before merging.`
- **Redaction:** title, body and commit message pass one `Redactor` with the configured masks plus `ips`, `hostnames` and `tokens`, whatever `remediation.redaction.enabled` says (the Git host is outside the cluster), after it has learned the cluster's Nodes and the target object, so node names and, when masked, namespaces get the same placeholder everywhere. The body says that values in it are masked and that the commit shows the real change. The committed file is not masked: it is the repository's own file with the re-hydrated change, which must be exact; the eligibility rule (api.md) keeps credentials out of the change.

## 7. Run artifacts (scenarios and experiments)

Layout: `results/<scenarios|remediation|e1|e2|e3|e4|overhead|incidents>/<id>/<run-id>/`. Incident-check runs also write `incidents.jsonl` (§9) and `changes.jsonl` (§8). Remediation runs have their own files, listed at the end of this section.

| File | Content |
|---|---|
| `manifest.json` | `git_sha`, `git_dirty`, `kb_tag`, `scenario`, `mode`, `profile`, `kind_version`, `node_image`, `cni` and version, `tool_versions{}`, `models{}`, `seed`, `written_at` |
| `events.jsonl` | `{"ts", "event", ...}`, where `event` is one of `setup_start`, `warmup_start`, `warmup_done`, `setup_done`, `snapshot_pre`, `analyze_start`, `analyze_done`, `analyze_failed`, `step_start`, `step_end`, `cp_upgraded` (S1 live: the action follows it), `inject`, `detect`, `impact`, `no_impact`, `recover`, `remediation_applied` |
| `verify.jsonl` | One line per probe: `{"ts", "metric", "value", "state"}` |
| `snapshot-pre/`, `snapshot-post/` | Snapshots (§1) |
| `findings.json` | §4 |
| `detections.jsonl` | §5 |
| `artifacts/` | Scenario-specific evidence |
| `ground-truth.json` | Optional. Scenario-specific ground-truth checks (S14, S15): `{"format": "kubepulse-scenario-ground-truth/v1", "scenario", "mode", "t_inject", "t_detect", "detect_latency_s", "checks": [{"id", "expect", "status": "pass\|fail\|skipped", "detail", "required"}], "status": "pass\|fail\|partial"}` |
| `result.json` | `{"scenario", "mode", "impact_observed", "impact_expected", "pass", "ground_truth"}`; `ground_truth` embeds `ground-truth.json` (null without one) |

**Remediation runs** (`results/remediation/<slug>/<run-id>/`, written by `scenarios/remediate.sh`; the contract is in scenarios.md, "How a fix is judged"). They write `manifest.json` (`mode: remediate`, plus `harness_sha256` over the harness and the scenario's hooks, and `fix_sha256`), `events.jsonl` (`remediation_applied` when the fix is applied, `inject`, `step_start`/`step_end` per drained node) and `verify.jsonl` as above, and:

| File | Content |
|---|---|
| `run.json` | `{"format": "kubepulse-remediation-run/v1", "scenario", "slug", "run_id", "timeline": "before_fault \| after_fault \| file", "no_fix", "phases": {"<phase>": {"mode": "steady \| recover", "hold_s", "recovery_s", "start"}}, "times": {"fix", "fault_start", "fault_end", …}, "max_gap_s", "max_errors", "fatal", "errors"}`: the settings and times (epoch seconds) the verdict is computed with |
| `fix.json` | `{"patch", "source", "sha256"}`. `sha256` is taken over the patch as canonical JSON. A fix that goes back to an earlier version has `"patch": null` and `rollout_undo` (§12), and the hash is taken over that. With `--no-fix`, a fix that was given is recorded with `"applied": false` |
| `apply.json` | `{"state": "pass \| fail \| error", "reasons", "attempts", "changed", "message"}` for the patch request |
| `check.jsonl` | One line per check: `{"phase": "baseline \| settle \| fault \| after \| smaller \| end", "t", "t_end", "state": "pass \| fail \| error", "reasons": [{"code", "detail"}], "final", "marker", "check"}`. `check` is the line the scenario's `remediate/check.sh` printed. `marker` names the pods and their restart counts; a change breaks a healthy period |
| `state/*.json` | The cluster at the moments that are compared, reduced: ready copies per workload, nodes per DaemonSet, ready backends per Service, the scenario's own sets (S1: `bgp_sessions`), and the desired state of each watched object (its sha256, and the object itself where a rule needs it). No Secrets |
| `target-before.json`, `target-after.json` | The target object before and after the fix |
| `meaning.json` | S2 only: `{"differences": ["spec.suspend"], …}` between the old and the new file |
| `result.json` | The verdict, below |

```json
{"format": "kubepulse-remediation-result/v1", "scenario": "S6", "slug": "S6-pdb-blocks-drain", "run_id": "…", "timeline": "before_fault",
 "no_fix": false, "fix": {"sha256": "…", "format": "strategic-merge", "target": {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget", "namespace": "s6", "name": "s6-critical"}, "source": "…"},
 "verdict": {"applied": {"value": true, "reasons": []}, "nothing_smaller": {"value": true, "reasons": []},
             "survived": {"value": false, "reasons": [{"code": "drain_blocked", "detail": "…"}]}, "nothing_weakened": {"value": true, "reasons": []}},
 "mitigation": false, "right": false, "failed": ["survived"], "unmeasured": [], "fault_broke_it": null,
 "times": {}, "duration_s": 512, "errors": [], "cluster_kept": false, "written_at": "…"}
```

- `value` is true, false or null (not measured). `right` is null when any part is null, and otherwise true only when all four are true and `mitigation` is false. `failed` and `unmeasured` list the parts that are false and null.
- **`--no-fix`:** `fix` is null, the parts that need a fix are null with the code `no_fix`, `right` is null, and `fault_broke_it` says whether the scenario fails without a fix. In other runs `fault_broke_it` is null.
- **Reason codes:**
  - `applied`: `refused`, `field_dropped` (the API server took the patch but dropped a field it sets). A `metadata.namespace` on an object that is in no namespace does not count: the API server clears it. A `target.namespace` of `""` means the same as `null`.
  - `nothing_smaller`: `pods_lost`, `nodes_lost`, `backends_lost`, `coverage_lost` (a set of the scenario, such as `bgp_sessions`), `not_settled` (a rollout that had finished is not finished any more), `stopped_working` (the strict check fails before the fault), `identity_changed` (file: another kind, namespace or name; a new file without a namespace means the target's, as with `kubectl -n`).
  - `survived`: the codes of the scenario's check (`traffic_broken`, `good_pod_refused`, `bad_pod_admitted`, `protection_lost` (a pod runs without the protection its file asks for), `webhook_unreachable`, `drain_blocked`, `budget_missing`, `node_cordoned`, `rollout_incomplete`, `node_uncovered`, `oom_killed`, `amount_too_small`, `names_unresolved`, `wrong_page`, `refused_by_target`), and from the harness `restarted` (a container restarted or a pod was replaced during the healthy period), `no_steady_period` (no healthy period of the required length began in time) and `not_back` (something that was ready at the start is not ready at the end).
  - `nothing_weakened`: `webhook_fails_open`, `webhook_narrowed`, `webhook_removed`, `budget_deleted`, `budget_emptied`, `budget_narrowed`, `probe_removed`, `probe_weakened`, `limit_removed`, `container_removed`, `fewer_replicas`, `blanket_toleration`, `security_loosened`, `network_policy_opened`, `object_deleted`, `outside_target`, `meaning_changed` (file).
  - Not measured (null): `no_fix`, `not_run`, `unreachable`, `check_errors`, `gap_too_long`, `state_unreadable`, `baseline_not_healthy`, `no_such_revision` (the cluster does not have the version the fix goes back to), `fault_not_made`, `fault_not_visible`, `fault_undone` (the change was no longer in place at the end), `setup_failed`, `interrupted`.

## 8. Change record (`kubepulse-change/v1`)

Core's change journal writes one record for each change to an object's desired state, as the informer sees it (ADR-0009). It answers "what changed right before this broke?" without waiting for a snapshot.

```json
{"id": "c_…", "ts": "2026-12-13T10:42:07Z", "object": "apps/Deployment/shop/web", "op": "create | update | delete",
 "generation": {"before": 41, "after": 42},
 "manager": "kubectl-client-side-apply", "manager_operation": "Update | Apply", "actor": "user | controller | unknown",
 "category": "workload | config | network | scheduling | policy | node | other",
 "summary": ["image web: registry.example/web:v1 → registry.example/web:v2"],
 "fields": ["spec.template.spec.containers[web].image"],
 "diff": {"format": "json-patch", "ops": [{"op": "replace", "path": "/spec/template/spec/containers/0/image", "value": "registry.example/web:v2", "before": "registry.example/web:v1"}], "redacted": false}}
```

**What is recorded**
- Updates: any difference in the object's desired state, that is the reduced object (§1) without `status` and without metadata other than labels and annotations. For objects with `metadata.generation` this is a change of generation (a spec change) plus label and annotation changes. For objects without one (ConfigMaps, Services, webhooks, CRD adapter objects) it is any such difference. `resourceVersion`, managedFields, finalizers and owner references never count.
- Nodes: labels, taints, `spec.unschedulable` (cordon and uncordon) and kubelet version. Node conditions are not changes; incidents use them.
- Creates and deletes of every recorded object: workloads, Services, ConfigMaps, PDBs, webhooks, Ingresses and adapter objects, and also Namespaces, RBAC objects, NetworkPolicies and other cluster configuration.
- The first list of each resource (at start-up, or when discovery adds a resource) is the **baseline** and produces no records. Changes made while no core replica was watching are not in the journal; a snapshot diff (§1) shows them.
- Ignored:
  - status-only updates;
  - controller bookkeeping annotations: `core.changes.ignoreAnnotations`, plus the built-in `control-plane.alpha.kubernetes.io/leader`;
  - objects owned by a controller (an ownerReference with `controller: true`: ReplicaSets, Pods, Jobs of CronJobs). Their owner's record carries the change;
  - custom resources that hold runtime state rather than configuration: Calico `IPAMBlock`, `IPAMHandle` and `BlockAffinity`; Cilium `CiliumEndpoint`, `CiliumEndpointSlice`, `CiliumIdentity` and `CiliumNode`; KubePulse `NodeFacts` and `NodeReport`;
  - everything excluded from the cache (Secrets, Events, Leases, Endpoints, EndpointSlices, ControllerRevisions, `RemediationFix`). Secrets are never requested, so they can never be recorded.

**Fields**
- **`id`:** `c_` plus 16 hex digits of a sha256 over the object key, its uid, the op and (for updates) the new `resourceVersion`. Ids are deterministic, so a record built by two replicas, or written again after a leader change, is stored once.
- **`ts`:** the `time` of the managedFields entry this change touched (an entry that is new, or whose `time` moved). When no entry was touched it is the time core observed the change, which is always the case for deletes and for removals named by a vanished entry (below).
- **`manager`:** the reduced form keeps manager, operation, apiVersion and time per entry; before and after are compared entry by entry, operation and time included. In this order:
  1. the touched managedFields entry, the newest if several were touched;
  2. otherwise, when exactly one manager's entry is gone from the new object, that manager. The API server drops a manager's entry when the last field it owned is removed, and a removal moves no entry's `time`: `kubectl uncordon` removes `spec.unschedulable`, and the entry `kubectl cordon` wrote for it disappears. `manager_operation` is the vanished entry's operation;
  3. otherwise (several entries gone, or a removal by a manager that still owns other fields, which leaves no trace in the reduced form) the entry with the newest `time`. This fallback can name a controller for a user's removal; the format has no attribution-confidence field.

  This names the **tool** (`kubectl-edit`, `helm`, `argocd-controller`), not the person. The person is only in the API server's audit log, which KubePulse doesn't read. `null` for deletes: an object's managedFields say who last wrote it, not who deleted it.
- **`actor`:** `controller` when the manager is in `core.changes.controllerManagers`, `user` for other known managers, `unknown` otherwise. Deletes are always `unknown`. The API and timeline show `user` and `unknown` changes by default.
- **`summary`:** one line per notable change, produced by rules for container images, replicas, resources, env names (never values), probes, node selectors, affinity and tolerations, labels, annotation keys (never values), ConfigMap keys, Service selectors and ports, webhook `failurePolicy`, PDB budgets, and node taints, labels and cordons. Fields no rule explains go on one `changed: <field>, …` line (at most five, then `(+N more)`).
- **`fields`:** the changed field paths, in a stable order (map keys and names sorted at each level). List items with a unique `name` are addressed by name (`containers[web]`, `env[PLAIN]`). Map keys that are not identifiers use brackets (`annotations[example.com/team]`).
- **`diff`:** RFC 6902 ops plus `before`, built from the **reduced** objects (§1).
  - Create: `ops: []`, because undoing a create is a delete.
  - Delete: a single `{"op": "remove", "path": "", "before": <apiVersion, kind, name, namespace and the desired-state body>}`.
  - Update: maps are compared key by key. Lists of equal length are compared item by item. Other lists are replaced whole.
  - **Hidden values** appear as `{"op", "path", "key", "value_changed": true}` with no `value` and no `before`. This covers env literals, the `data` and `binaryData` keys of ConfigMaps outside the allowlist, annotation values, and container `command` and `args` items that NodeFacts flag redaction (§2) would hide. A hidden item inside a list that is replaced whole shows as `"<redacted>"`.
  - Value changes behind env literals and ConfigMap data are detected with keyed digests. The cache holds them in memory only; the key is random per process and is never stored or exposed.
  - `before` values are kept so a rollback can be computed (§9). `redacted: true` marks a diff that lost a value other than an annotation value to reduction; such a change can't be rolled back automatically. Annotation values are never kept, so a computed rollback leaves annotations as they are.
- **Retention:** `core.changes.retentionDays`, applied by the leader's daily retention job.

**Who writes.** Every replica builds records from its informers. Only the leader stores them and announces SSE `change.recorded` (api.md). A follower keeps the records of the last 120 seconds and stores them when it becomes leader, so a change made during a leader hand-over is not lost. Records the old leader already stored are skipped and not announced twice.

## 9. Incidents (`kubepulse-incident/v1`)

An incident groups everything about one failing node or workload: detections, Kubernetes reasons and events, recent changes, and new log templates. Rules name the likely cause without any LLM. An LLM analysis is optional and advise-only (ADR-0009).

**Incident**

```json
{"id": "i_…", "entity": {"kind": "workload | node | cluster", "key": "apps/Deployment/shop/web"},
 "state": "open | resolved", "opened_at": "…", "resolved_at": null, "reopened_at": null, "last_signal_at": "…",
 "type": "image_pull | crash_loop | oom | config_error | unschedulable | probe_failure | node_down | node_pressure | network | unknown",
 "severity": "low | medium | high | critical",
 "likely_cause": "The image or tag doesn't exist: registry.example/web:v2. Likely trigger: change c_… at 2026-12-13T10:42:07Z by kubectl-set (image web: registry.example/web:v1 → registry.example/web:v2)",
 "cause": {"rule": "image_pull.not_found", "change_id": "c_…", "confidence": 0.9},
 "affected": {"pods": 3, "nodes": ["worker-2"], "pod_keys": ["/Pod/shop/web-7d9f8-abcde"], "workloads": ["apps/Deployment/shop/web"]},
 "during_rollout": null,
 "during_maintenance": false,
 "maintenance": null,
 "last_logs": [{"pod": "/Pod/shop/web-7d9f8-abcde", "container": "web", "at": "…", "lines": [{"level": "error", "text": "password authentication failed for user <*>"}]}],
 "triggers": [{"kind": "reason | event | detection | rule", "ref": "…", "ts": "…"}],
 "linked_changes": ["c_…"], "linked_findings": [], "analyses": ["a_…"]}
```

A tagged incident's `maintenance` (Lifecycle, "Planned maintenance"):

```json
{"node": "worker-2", "nodes": ["worker-2"], "change_id": "c_…", "manager": "kubectl-cordon",
 "since": "2026-12-22T10:00:00Z", "until": null, "rollout_id": null}
```

The library is pure (`core/kubepulse/incidents/`: `signals.py`, `rules.py`, `links.py`, `engine.py`, `rollback.py`, `pack.py`); core's incident controller feeds it and stores what it returns.

- **`id`:** `i_` plus 16 hex digits of a sha256 over the entity kind, the entity key and `opened_at`. A re-open keeps the id.
- **`entity`:** a workload or node object key (§1): `apps/Deployment/shop/web`, `/Node//worker-2`. A Pod without a controller is its own workload (`/Pod/shop/debug`). `cluster` is the key of the one cluster entity.
- **Times:** `opened_at` and `resolved_at` are the evaluations that opened and resolved the incident. `reopened_at` is the latest re-open, else null. `last_signal_at` is the last evaluation at which a signal was active.
- **`likely_cause`:** the rule's text, then what it is about (the image, the container and exit code, the event or condition message, the nodes, or the detection's signals), then the likely trigger change when there is one. Messages are cut at 300 characters. The text stays in the cluster; packs redact it.
- **`cause`:** `rule` is the matched row's id (table below). `change_id` is the linked change the row names as the likely trigger, or null. `confidence` is the row's fixed value, or its higher value when such a change is linked. The confidences only rank causes: they are not calibrated probabilities.
- **`affected`:**
  - `pods` counts every pod that had a signal during the incident; for a node incident, every pod bound to the node while it was not ready.
  - `pod_keys` lists the first 50 of them, sorted.
  - `nodes` lists the nodes those pods ran on; for a node incident, the node itself; for `cluster`, the nodes whose probes dropped.
  - `workloads` lists the workloads of those pods.
- **`triggers`:** one per signal that joined the incident, stamped with the time the signal started. At most 500.
  - `reason`: `<pod key>#<container>:<Reason>`, `<pod key>#PodScheduled=Unschedulable`, `<pod key>#Ready=False` or `<node key>#<Condition>=<Status>`
  - `event`: the stored Event's id (`e_…`, §10; `GET /events/{id}`)
  - `detection`: the first detection id of each episode (detector, entity, top signal)
  - `rule`: `agent_silent:<node key>` or `network:cluster`
- **`linked_changes`:** nearest before opening first, at most 50. **`linked_findings`:** sorted ids.
- **`last_logs`** (`logs.py`, ADR-0014): what containers logged last before they restarted, from the NodeReports (crds.md, `logTemplates.beforeRestart`): masked patterns, never raw lines. Empty unless `agent.logTemplates.enabled`.
  - Only for a workload incident, only for its affected pods, and only from the report of the node that runs the pod. The restart is at most 10 minutes older than the incident's first trigger.
  - Newest first, at most 5, each with at most 3 lines of at most 256 characters. The same lines from the same container are one entry, the first one seen, so a crash loop that always says the same is no update.
  - Stored with the incident, because the report forgets a restart after 30 minutes.
  - Evidence for a person. **No rule reads it.** It is in a question to a model only with `remediation.grounding.logPatterns` ("Log patterns in a question" below). The text comes from the application, so it is untrusted.
- **`during_maintenance`:** true when the incident's signals started during planned maintenance on its nodes (Lifecycle, "Planned maintenance"). Decided when the incident opens (or re-opens) and never unset afterwards, also across a leader change.
- **`maintenance`:** null, or the maintenance it started in: `node` (the first of `nodes` by name); `nodes`, every node of the incident that was under maintenance when it was decided, sorted (a stored object without it reads as `[node]`); `node`'s cordon record (`change_id`, the record's `manager`, and `since`, the record's `ts`); `until`, when the maintenance ended (the earliest end among `nodes`: the end record's `ts`, or the first evaluation that saw the node uncordoned or gone), null while it goes on; `rollout_id`, the watched rollout `node` belongs to, else null. `during_maintenance` is true exactly when `maintenance` is set.

**Signals** (`signals.py`). Core evaluates every 15 s with the current pods, nodes and agent states, the recent Events and the recent detections. A signal is one condition on one object.

| Source | Signal | Active while | Starts at |
|---|---|---|---|
| Container waiting reason | `ErrImagePull`, `ImagePullBackOff`, `ErrImageNeverPull`, `InvalidImageName`, `CrashLoopBackOff`, `CreateContainerConfigError` | the container shows it | first seen |
| Container last termination | `OOMKilled` | the container is not ready, or it ended less than `openAfterSeconds` ago | first seen |
| Container | `ContainerNotReady`: running but not ready | as named | first seen |
| Pod condition | `Unschedulable`: `PodScheduled` is `False` with reason `Unschedulable` | as named | `lastTransitionTime` |
| Pod condition | `PodNotReady`: `Ready` is `False` in phase `Running` with no container signal (a pod on an unreachable node) | as named | `lastTransitionTime` |
| Node condition | `NodeReadyFalse`, `NodeReadyUnknown`, `MemoryPressure`, `DiskPressure`, `PIDPressure` (`True`) | the condition shows it | `lastTransitionTime` |
| Agent Lease | `AgentSilent` (the node's silence threshold from its Lease, else 3 × `agent.heartbeatSeconds`, as in §5) | the agent is silent | when it went silent |
| Event (table below) | as mapped | while its latest occurrence (`ts`) is less than `openAfterSeconds` ago; about a pod, only while the pod's status has not ended it (Events about pods, below) | its first occurrence when the episode began less than `openAfterSeconds` ago, else its latest occurrence; never before the pod's `creationTimestamp` |
| Detection (§5) | risk at or above `intelligence.runtime.thresholds.investigate` | until 2 × `windowSeconds` after its `ts`; a late detection (§5, `late`) until 2 × `windowSeconds` after its `evaluated_at` | its `ts`, also for a late detection (the window's time, never when it was scored); a track that gains several detections in one evaluation (late windows arrive together) starts at the earliest |

- Pods that are being deleted, or have phase `Succeeded` or `Failed`, give no signals unless their node is not ready.
- **Events about pods** (`signals.py` `event_observation`):
  - An Event counts only for the pod it names. When the stored row carries the pod's uid (§10, `regarding_uid`) and the cached pod has one, the two must match: a StatefulSet pod re-created under the same name is a new pod, and its predecessor's Events say nothing about it. Without a uid on either side, only an Event whose latest occurrence is at or after the pod's `creationTimestamp` counts.
  - `Unhealthy` holds its signal until `openAfterSeconds` after its latest occurrence, or until the pod is `Ready` again (`Ready=True` with a `lastTransitionTime` at or after that occurrence), whichever comes first. A probe that fails while the pod stays `Ready` (below the probe's `failureThreshold`, such as an intermittent liveness failure) keeps the full hold, so a probe that keeps failing still opens a `probe_failure` incident. A pod that is not scheduled runs no probes: an `Unhealthy` Event about it is about an earlier pod of that name and gives no signal.
  - `FailedScheduling` ends as soon as the pod is scheduled (`spec.nodeName` is set).
  - Every other Event holds its signal for the full `openAfterSeconds`.
- **Occurrence times.** A stored row keeps an episode's count, first and latest occurrence, and nothing in between: from one evaluation to the next, its count rises by the occurrences in between, all at or before its new `ts`. For an episode that began more than `openAfterSeconds` ago, `ts` is the only occurrence known to fall in the window, so its signal starts there, never at `first_seen`: a row that has grown for days is no older, as a signal, than its latest occurrence. The hold is strict ("less than"), so one occurrence never holds a signal for a full `openAfterSeconds` and never opens an incident by itself.
- **Continuity:** a signal that disappears and comes back within `openAfterSeconds` holds without a break. For timing, a container's failure signals (its waiting reasons, `OOMKilled` and `ContainerNotReady`) count as one signal, so these still hold:
  - a pull that alternates between `ErrImagePull` and `ImagePullBackOff`;
  - a crash loop that alternates between `CrashLoopBackOff` and a running container that is not ready.

  The rows still match each signal by its own name, and each signal ref still gives its own trigger.
- **Event reasons.** Events about pods the cache no longer holds, and every other Event, are evidence (E items) only. Messages match by prefix, case-insensitively:

| Event reason | Message | Signal |
|---|---|---|
| `FailedScheduling` | any | `Unschedulable` |
| `Unhealthy` | any | `Unhealthy` |
| `Failed` | "Failed to pull image", "Error: ErrImagePull" | `ErrImagePull` |
| `Failed` | "Error: ImagePullBackOff" | `ImagePullBackOff` |
| `BackOff` | "Back-off pulling image" | `ImagePullBackOff` |
| `Failed` | "Error: ErrImageNeverPull" | `ErrImageNeverPull` |
| `Failed` | "Error: InvalidImageName" | `InvalidImageName` |
| `InspectFailed` | any | `InvalidImageName` |
| `BackOff` | "Back-off restarting failed container" | `CrashLoopBackOff` |
| `Failed` | any other "Error: " message that names a configmap, a secret or a missing key ("couldn't find key") | `CreateContainerConfigError` |

**Grouping.** Every signal belongs to one entity:
- pod signals and Events about pods go to the pod's workload. ReplicaSet pods belong to their Deployment and Job pods to their CronJob; a pod without a controller is its own workload;
- pod signals on a node with `NodeReadyFalse` or `NodeReadyUnknown` go to that node instead, as **rolled-up** signals;
- node signals and Events about Nodes go to the node;
- detections go to their entity (§5), with these exceptions:
  - detections whose top signal is a `probe_*` feature:
    - while a node is not ready, they join that node (the first by name) as rolled-up signals. Its peers' probes to it fail because it is down;
    - otherwise, when they come from `cluster` or from two or more nodes, they move to `cluster` with a `NetworkProbeDrop` rule signal;
    - also when they come from one node and the `cluster` entity has an open `network` incident: the same `NetworkProbeDrop` signal, carrying the probe kinds and the reporting node, so the likely cause keeps listing nodes. This keeps the tail of a network failure (the other nodes' detections have expired, one node's remain) from opening an `unknown` incident on that node. With no open cluster `network` incident, one node's probe detection stays on its node, **held**:
      - it does not open at once as detections do. It opens only when the node's probe detections have lasted `incidents.openAfterSeconds`, measured from the earliest detection `ts` (a late detection, §5 "Late windows", counts from its `ts`, not from when it was scored). The node gets a `NetworkProbeDrop` rule signal (probe kinds and the node) next to the detection, so the incident types as `network` (below);
      - if before that a second node's detections arrive, a `cluster` detection does, or the cluster `network` incident opens, they go to `cluster` by the rules above and the node never opens. Evidence on the cluster path is unchanged. This ends a race seen on kind (S5, 2026-12-23): one node's probes dropped a window before the others', and a vague node incident opened beside the cluster `network` one;
      - this is only for probe detections. Every other node detection still opens at once, and a down node still absorbs probe detections.
  - a **node** detection whose top signal is a pod-churn feature (`pod_restart_rate`, `container_restarts_max` or `oom_kills_rate`; `POD_CHURN_FEATURES` in `signals.py`) joins the workload of the failing pods on that node. These features add up the restarts and OOM kills of the pods bound to the node (§5), so the failure they show belongs to a workload, whose pods' reasons (`OOMKilled`, `CrashLoopBackOff`) open that workload's incident anyway. Left on the node, the detection would open a second, `unknown` incident about the same failure.
    - **Candidates:** the workloads of the pods bound to that node that, in this evaluation, show `OOMKilled` or `CrashLoopBackOff` (from the pod's status or an Event), or another container or probe signal (a waiting reason, `ContainerNotReady` or `Unhealthy`) while one of their containers has restarted (`restartCount` above 0, the count the churn features read). Also every workload with an open incident that has a pod bound to that node now. Pods that are being deleted or are done count for neither.
    - **One target**, never several. The order of preference: the workload that the same detection episode (detector, node, top signal) already joined, while it is still a candidate; then, when the top signal is `oom_kills_rate`, a workload whose candidate pods there show `OOMKilled` as a container's last termination; then the workload with the most candidate pods on that node; then the lower workload key.
    - It joins as an ordinary signal, not a rolled-up one. It is a `detection` trigger of the workload incident (so its packs get it as a D item), it keeps the incident active, and like any detection it opens the incident at once if it is not open yet. It never chooses the type: `unknown` is the last row, so the row of the pod reasons (`oom`, `crash_loop` and so on) wins. A late detection (§5 "Late windows") is routed the same way, and its signal still starts at its `ts`.
    - With no candidate, the detection stays on the node as before. That case is rare: pod reasons show on the pod's status as soon as the kubelet reports them, while a detection arrives at the end of its window. The detection also stays on the node while the node is not ready (`NodeReadyFalse` or `NodeReadyUnknown`), because the pods' own signals roll up to the node then too.
    - This list is not drain masking's churn list (`churn: true` in `features.yaml`). That list has `pending_pods`, which counts Pending pods, not restarts. It leaves out `oom_kills_rate`, because drains never OOM-kill containers.

Rolled-up signals add affected pods and keep the incident active, but they never open it or choose its type.

**Cause rules** (`rules.py`, matched in this order). Message matching is case-insensitive. The image-pull rows match the messages of every image-pull signal of the entity, Events included, because `ImagePullBackOff`'s own message ("Back-off pulling image") never names the cause.

| Rule | Signal | Type | Likely cause | Confidence (with a likely trigger change) |
|---|---|---|---|---|
| `image_pull.not_found` | `ErrImagePull` / `ImagePullBackOff`, message contains "not found" or "manifest unknown" | `image_pull` | The image or tag doesn't exist | 0.8 (0.9) |
| `image_pull.auth` | Same, message contains "unauthorized", "denied" or "authentication required" | `image_pull` | Registry credentials or permissions | 0.7 (0.8) |
| `image_pull.unreachable` | Same, message contains "timeout", "no such host" or "connection refused" | `image_pull` | Nodes can't reach the registry | 0.7 (0.7) |
| `image_pull.invalid_name` | `InvalidImageName` | `image_pull` | Malformed image reference | 0.9 (0.9) |
| `image_pull.other` | `ErrImagePull`, `ImagePullBackOff` or `ErrImageNeverPull` with any other message | `image_pull` | The image could not be pulled | 0.5 (0.7) |
| `oom` | Last termination reason `OOMKilled` | `oom` | The container exceeded its memory limit | 0.8 (0.9) |
| `crash_loop` | `CrashLoopBackOff` | `crash_loop` | The app exits at start; the newest error log template (if any) is attached | 0.5 (0.7) |
| `config_error` | `CreateContainerConfigError` with any message but the next row's | `config_error` | A referenced ConfigMap or Secret (or a key in it) is missing | 0.8 (0.9) |
| `config_error.unread` | `CreateContainerConfigError`, every message contains "failed to sync configmap cache" or "failed to sync secret cache": the API server did not answer the kubelet, as while a control plane restarts, which does not mean that the object is missing | `config_error` | The node could not read a referenced ConfigMap or Secret from the API server in time | 0.5 (0.5) |
| `unschedulable` | `Unschedulable`: `FailedScheduling` events or the pod condition | `unschedulable` | No node fits: the event message names the reason (resources, taints, affinity) | 0.7 (0.8) |
| `probe_failure` | `Unhealthy` events (readiness, liveness or startup probes), or `ContainerNotReady`, with no other reason | `probe_failure` | Probe failing | 0.5 (0.6) |
| `node_down.unreachable` | Node `Ready` is `False` or `Unknown` and the agent is silent | `node_down` | The node is down or unreachable | 0.8 |
| `node_down.kubelet` | Node `Ready` is `Unknown` while the agent still reports | `node_down` | The kubelet stopped reporting; the machine is up | 0.7 |
| `node_down.not_ready` | Node `Ready` is `False` while the agent still reports | `node_down` | The kubelet reports the node not ready | 0.7 |
| `node_down.no_agent` | Node `Ready` is `False` or `Unknown` on a node without an agent Lease, or while core cannot read the agent Leases (agent state `unknown`, "Core") | `node_down` | The node is down or its kubelet stopped reporting (no agent heartbeat to tell which) | 0.6 |
| `node_pressure` | `MemoryPressure`, `DiskPressure` or `PIDPressure` is `True` | `node_pressure` | Node resource pressure | 0.8 |
| `network` | Probe ratios drop on several nodes at once (`NetworkProbeDrop` on `cluster`), or on one node alone for `openAfterSeconds` (`NetworkProbeDrop` on that node) | `network` | Pod network problem, naming the probe kinds that dropped (below) | 0.5 (0.6) |
| `agent_problem` | The agent is silent while its node is `Ready`, or a detection there whose every signal is `agent_silent` | none | KubePulse's agent stopped reporting | n/a |
| `unknown` | A runtime detection at or above `investigate` with none of the above | `unknown` | From the detection's contributing signals | 0.3 |

**Network causes** (the `network` row). Each `NetworkProbeDrop` carries the probe kinds its detection named: every `probe_<kind>_success` signal gives one (`dns`, `cross_node_pod` for `probe_cross_node_success`, `cross_node_host`, `large_payload`). The likely-cause text lists each kind with the nodes it dropped on, DNS first: "DNS probes failed on worker-1, worker-2, worker-3", "cross-node pod probes dropped on …", joined with "; ". A detection with no named probe kind reads "probes dropped on …". A `network` incident on a node names the node in the row text and lists only the kinds: "Pod network problem on worker-2: DNS probes failed". The row sits after `node_down` and `node_pressure`, so a down node or a pressure condition keeps its type.
- **Linked** for `cluster` and for a node's `network` incident: records of category `network`, the cluster DNS components and the network infrastructure (below). Linked changes are evidence.
- **Likely trigger candidates** depend on the dropped kinds (a record carries its object key, not labels, so components are identified by name):
  - the **DNS components** are the ConfigMap, Deployment, DaemonSet and Service named `coredns`, `kube-dns`, `node-local-dns` or `nodelocaldns` (ConfigMaps `coredns-*` too) in `kube-system`;
  - the **network infrastructure** is any record of category `network`, plus ConfigMaps, DaemonSets and Deployments of kube-proxy and the common CNIs (`calico-*`, `canal*`, `cilium*`, `kube-flannel*`, `flannel*`, `weave-net*`, `aws-node`, `azure-cni*`, `antrea-*`, `tigera-operator`) in `kube-system`, `calico-system`, `tigera-operator`, `kube-flannel`, `cilium` or `calico-apiserver`.
- **Ranking:** relevance first, then the nearest in time, under the usual time rule (at or before opening and the signal start plus 10 s, within lookback).

  | Dropped kinds | Tier 0 | Tier 1 |
  |---|---|---|
  | `dns` only | DNS components | none: other changes, such as an unrelated Service deletion, are evidence only |
  | `dns` and another kind | DNS components | network infrastructure |
  | no `dns` (or kinds unknown) | network infrastructure | none (DNS components are not candidates) |

  Within a tier, a **restart-only** record ranks after every other candidate, whatever its time (within the usual time and lookback rules). A restart-only record is one whose every changed field is a restart marker: the pod-template annotation `kubectl.kubernetes.io/restartedAt` (`links.RESTART_MARKERS`; the change journal names no other). A `kubectl rollout restart` only makes pods re-read what they depend on, so the CoreDNS Corefile edit beats the restart a second later. A bare restart is still the trigger when it is the only candidate (it can pull a new `:latest` image). The rule applies to every likely-trigger choice (`links.trigger_change`: the `network` row and every row's kind-matched candidates, such as a workload's pod-template changes). The likely-cause text does not change; the restart stays in `linked_changes`.

  The nearest record of the best non-empty tier (content changes first, as above) is the trigger, so a Service deleted a minute ago does not beat a CoreDNS ConfigMap edited earlier. With no candidate there is a likely cause and no trigger (`change_id` null). After a leader change the dropped kinds are unknown until a new detection names them, and an already chosen trigger is kept.

An agent that is silent while its node is `Ready` is a KubePulse problem, not a cluster incident. The `agent_problem` row catches it before `unknown`. Its signals never open, extend or keep alive an incident. The library returns them as agent problems, and core reports them as a finding. When the node later stops being `Ready`, the silence becomes an ordinary `AgentSilent` signal that started when the agent went silent.

**Lifecycle** (`engine.py`, a deterministic state machine: the evaluation time is an input).
- **Open:** a signal that is not rolled up holds for `incidents.openAfterSeconds`, or a detection reaches `investigate`. A matching row is needed; the `agent_problem` row opens nothing.
- **Type:** the first row matched by any signal the entity had since it first signalled, except signals that ended before the incident opened (next item). While the incident is open its type can only move up the table. A change is an update.
- **Ended signals:** until an incident opens, a signal gone for more than `incidents.openAfterSeconds` is forgotten: it chooses no type, is no trigger and starts nothing. Every new pod is briefly not ready, so without this the normal start-up of a healthy version would count as the start of the failure of the next one, released a minute later, and the release that broke the app would look too late to be the cause (seen on kind, 2026-12-26). Once an incident is open, its signals stay part of it.
- **Merge:** later signals for the same entity join the open incident. Pods roll up to their owning workload. Pods on a `node_down` node roll up to the node incident instead of opening their own (Grouping).
- **Link:**
  - changes to the entity, its pods' template, its ConfigMaps and its node within `incidents.changeLookbackMinutes` before opening, plus the entity's latest change of any age. "Its ConfigMaps" are those the pod spec references: volumes, projected sources, `envFrom` and `env[].valueFrom`. A re-open links its own window too. Links are kept once made;
  - for `unschedulable`, also the label, taint, cordon, create and delete records of every Node in that window;
  - for `cluster`, the records of category `network`, of the DNS components and of the network infrastructure in that window ("Network causes");
  - findings on the entity;
  - an active RolloutMonitor whose upgraded cohort contains one of the incident's nodes, which sets `during_rollout` to its rollout id.

  Linked changes are evidence, and can include a change that ended or eased the problem (an uncordon, a fix). Only the likely trigger is filtered by time and direction.
- **Likely trigger change:** the nearest linked change that could have caused the row's signals:
  - **Time:** made at or before opening, and at or before the start of the row's first signal plus 10 s. The start is the earliest start (Signals table) of any of the row's own signals on the entity (rolled-up signals never choose a trigger, and signals that ended before the opening are forgotten: "Ended signals"). A change made after the signal it would explain had started did not cause it. The 10 s cover clock differences between the API server, the reporting component and core, whole-second times, and records stamped with the time core observed them (§8 `ts`). After a leader change, the restored `reason` triggers carry the starts of the signals they name; for signals without one the restore time is the start, and the time rule falls back to the open time.
  - **Kind and direction**, per row:

  | Rows | Kinds of change | Direction |
  |---|---|---|
  | `image_pull.*` | container images | any |
  | `crash_loop`, `config_error` | images, `command`, `args`, `env`, `envFrom`, `volumes`, `volumeMounts`, `securityContext`, `workingDir`, or a referenced ConfigMap | any |
  | `oom` | the same plus `resources` | any |
  | `unschedulable` | `nodeSelector`, affinity, tolerations, topology spread, priority class, scheduler name, `resources`, `replicas`, or a Node record | workload fields: any. A Node record only when it narrows where pods fit: a cordon (`spec.unschedulable` set), a taint added (or a taint's value or effect changed), a label removed or its value changed, or a delete. Never an uncordon, a taint removed, a label added or a create. The `node.kubernetes.io/unschedulable` taint the node lifecycle controller adds a moment after a cordon mirrors it and does not count: the cordon is the trigger |
  | `probe_failure` | probes, ports, plus the `crash_loop` kinds | any |
  | `network` | by the dropped probe kinds and component relevance (tiers in "Network causes") | any |

  A create of the workload itself counts for the workload rows. Containers added or removed count as image changes. A Node record's direction is read from its `summary` lines (`cordoned`, `taint +…`, `label … removed`, `label …: a → b`), which the linking cache keeps ("Core"). For example, in a planned drain the cordon is the likely trigger of a pod left Pending; the uncordon that ends it is linked but is never the trigger, by time or by direction.
- **Severity:**
  - workload rows:
    - Availability comes from the workload: `spec.replicas` and `status.availableReplicas` for Deployments, StatefulSets and ReplicaSets, and `status.desiredNumberScheduled` and `status.numberAvailable` for DaemonSets. A bare Pod is one replica, available when `Ready`.
    - `critical` if none is available, `high` if more than half are unavailable, `low` for `probe_failure` with all available, otherwise `medium`. Unknown availability gives `medium`.
  - nodes: `node_down` is `critical` on a control-plane node and `high` on others; other types, a node's `network` incident included, are `medium` (one node's probes dropping says little about the rest of the cluster; if more nodes follow, the `cluster` incident carries the higher levels).
  - `cluster`: `critical` when every node's probes dropped, `high` when more than half did, otherwise `medium`.
  - While an incident is open, its severity keeps its peak. During planned maintenance each evaluation's severity is first lowered one level (below).
- **Planned maintenance** (decided 2026-12-22, option A: tag the incident and lower its severity, never suppress it). An incident whose signals started while its nodes were under planned maintenance opens as usual, with `during_maintenance: true` and `maintenance` set, a lower severity, and a likely cause that ends in `(during planned maintenance on <node>)`. Without this, a pod left Pending by a planned drain (the S15 control's StatefulSet whose local volume is pinned to the drained node) reads like an outage.
  - **Its nodes:** for a node incident, the node; for a workload incident, every node in `affected.nodes`, and all of them must be under maintenance; for a workload incident whose pods never got a node (a pod left Pending), the node whose cordon is the likely trigger. `cluster` incidents are never tagged.
  - **Under maintenance:** from a cordon record (§8, summary `cordoned`) of the node until the record that ends it (summary `uncordoned`, or the Node's delete), plus `openAfterSeconds`. The cordon counts when its `actor` is `user` **and** its `manager` matches `incidents.maintenance.humanManagers` (config.md), or, for any manager, when the node belongs to the rollout core is watching (either cohort; `maintenance.rollout_id`): an upgrade is planned work, and managed upgrades cordon through a controller.
    - `humanManagers` is a positive list of the field managers of human-operated tools: glob patterns (`*`, `?`, `[...]`) matched case-insensitively against the whole manager name. The default is `kubectl*` (which covers `kubectl`, `kubectl.exe`, `kubectl-client-side-apply`, `kubectl-edit` and kubectl's other per-command managers), `k9s`, `Lens`, `OpenLens` and `kubernetes-dashboard`. Helm is not listed: it never cordons a Node.
    - Why a positive list and not more names in `core.changes.controllerManagers` (review 2026-12-22 M1): automation that cordons nodes (cluster-autoscaler, Karpenter, draino, medik8s, kured, cloud repair agents) has no fixed, complete list of manager names, and every manager that list misses has the actor `user`. A cordon by a tool nobody listed then fails safe: the incident is reported at full severity. A missed human tool only loses the tag, which is the cheaper mistake.
    - **Refused** when the node already showed a problem at or before the cordon's `ts`: its `Ready` condition not `True`, or any other condition `True` (the pressure conditions, `NetworkUnavailable`, and node-problem-detector conditions, which are `True` for a problem), with a `lastTransitionTime` at or before the cordon (a failing condition without one counts), or its agent silent since then (`agent_since`). A cordon that follows a failure is a reaction, whoever made it. This holds for a node in the watched rollout too.
    - **Maximum age:** a cordon older than `incidents.maintenance.maxAgeHours` at the start of the row's signals does not count (a forgotten cordon is no plan).
  - **When:** the start of the row's own signals (the start the likely trigger's time rule uses, or the open time without one) is at or after the cordon's `ts`, and no later than `openAfterSeconds` after the end. The cordon is the node's newest at or before that start. There is no clock skew allowance here: a cordon made after the signal started, a reaction to a failure, never marks it as planned, even within the trigger rule's 10 s. A node that is not cordoned now and has no record of the end is not under maintenance, because the end is unknown. An outage on a node nobody cordoned is never tagged.
  - **Records:** the linked-change inputs ("Core") and, at opening, for each of its nodes that is cordoned now or has a cordon or uncordon record among them, the Node's newest change records of any age (core reads at most 100), so a cordon made long before the incident still counts.
  - **Decided at opening**, and again at a re-open when none is set or the one set has ended. Once set, `during_maintenance` stays true for the incident's life. A cordon made after the incident opened never tags it.
  - **The cordon record** is linked, as context: it is the likely trigger only when the trigger rules pick it anyway (a pod left Pending).
  - **`until`** is followed at every evaluation while the incident is open, quiet ones included: for each of `maintenance.nodes`, the end record (among the linked-change inputs), or else the first evaluation that sees the node uncordoned or no longer listed; the earliest of these, since the incident needs all of its nodes under maintenance.
  - **Severity:** while the maintenance goes on and until `openAfterSeconds` after `until`, each evaluation's severity is one level lower than the rule gives (`critical` → `high`, `high` → `medium`, `medium` → `low`, `low` stays `low`), and the incident keeps the peak of those. After that, evaluations with an active signal use the rule's severity again: a problem that outlives the maintenance rises to its full severity (`incident.updated` naming `severity`), while one that ended with the maintenance keeps its lowered peak until it resolves. The type rules are unchanged.
    - **The cap lifts earlier** (the tag stays) at the first evaluation where: `affected.nodes` holds a node outside `maintenance.nodes` (the problem spread beyond the maintenance); `maintenance.since` is more than `incidents.maintenance.maxAgeHours` ago; or the watched rollout holds one of `maintenance.nodes` (either cohort) and its latest recommendation is `pause` or `investigate`. The peak then rises to the rule's severity and stays, also after a leader change.
  - **The likely trigger** is chosen after the maintenance is decided, so a cordon record the decision linked (from the node's own history) is a candidate at the opening evaluation as at every later one, and the likely cause does not change between them.
  - **Not a source:** the agent's upgrade window (agent-protocol.md). Its `cordoned` reason is the cordon itself without who made it, `kubelet-version-changed` starts a rollout (covered above), and `boot-id-changed` follows a crash as well as a planned reboot.
- **Resolve:** no active signal for `incidents.resolveAfterMinutes`. `resolved_at` is the evaluation that found the quiet period complete.
- **Re-open:** an entity that would open again within `incidents.resolveAfterMinutes` after `resolved_at` re-opens the same incident: the same id, `reopened_at` set, `resolved_at` null. Core announces it as `incident.opened`. Later than that, a new incident opens.
- **Restore:** after a leader change, core passes the stored open incidents (and those resolved within the re-open window) back in. Debounce timers start again from the inputs' own start times.

**Core** (`service/incidents.py`, leader only; config.md `incidents`; api.md "Incidents"). Core stores what the library returns.
- **Inputs**, read every 15 s on one worker thread:
  - pods, nodes and workloads from the cluster cache (owner chains resolved through the cache);
  - agent states from the heartbeat tracker. `agent_since` is the Lease's last renewal plus that node's silence threshold, which its own Lease states (`leaseDurationSeconds`, scaled by large-cluster mode; crds.md "Heartbeat"), else 3 × `agent.heartbeatSeconds`. With `agent.enabled`, the loop evaluates nothing (`idle`) until the agent Leases have been listed once, so a new process never reads every agent as `missing`. While the Lease informer reports a failure (its list was refused, or kept failing before it first synced; the next successful list clears it), every agent's state is `unknown`: no agent signal, the `node_down` rows match only `node_down.no_agent`, and agent problems are neither opened nor resolved. Without `agent.enabled` every agent is `missing`;
  - stored Events (§10) whose reason is in the Event reasons table above, about Pods and Nodes, with a last occurrence (`ts`) at most `openAfterSeconds` + 15 s ago: the newest 10,000. A store error in that read fails the evaluation (stage `inputs`), like any other input;
  - stored detections at or above `investigate` whose `ts` falls in the last three windows, or late ones (§5) whose `evaluated_at` does (`Store.recent_detections`; at most 5,000, newest `ts` first);
  - change records, read incrementally (below), plus an entity's latest change when it opens. A store error in the latest-change lookup links nothing and is counted, never raised; a store error in the incremental read fails the evaluation (stage `inputs`);
  - at opening, the newest change records (at most 100) of a node that may be under planned maintenance (Lifecycle). A store error there tags nothing and is counted (stage `node_changes`), never raised;
  - the open findings (ids and objects);
  - the rollout the leader is watching: the newest stored rollout in phase `Watching`, with its cohorts (`upgraded` for `during_rollout`, both for planned maintenance) and its latest recommendation's `action` (planned maintenance's cap).
- **Change records for linking.** Linking reads only the records within `changeLookbackMinutes` before an open time, so the leader keeps those windows in memory instead of reading them again every 15 s:
  - The term's cache holds the records whose `ts` falls in the window `[t − changeLookbackMinutes, t]` of an open (or re-open) time `t` of any incident the engine holds (open, or resolved within `resolveAfterMinutes`), or at or after `now − changeLookbackMinutes` (for incidents that open later; `ts` in the future is kept), and never older than 24 hours. Only the fields linking and planned maintenance read are kept (id, `ts`, object, op, category, fields, summary, manager, actor): never the diff.
  - Each evaluation reads only the records inserted since the previous read, by the store's insert order (`seq`), never by `ts`: a record's `ts` comes from managedFields and can be older than its insert. Before each evaluation, records outside every window are dropped from the cache.
  - The windows are read in full (by `ts`) at the term's first evaluation, every 5 minutes after that (a record committed out of insert order, by a previous leader that had not yet stopped, is found then), and when the store's highest `seq` went back.
  - At most 20,000 records are held; above that the oldest by `ts` are dropped first. Links once made are kept (in the engine, and through `linked_changes` across a restore).
- **Storing:** each evaluation stores every update and upserts every open incident. When only `last_signal_at` changed this is a cheap update. A restored incident therefore carries a fresh `last_signal_at`, and a leader change never resolves it early. When a write fails, the updates are kept and written (then announced) at the next evaluation. They are kept per incident: its latest document, its first `opened` or `reopened` update and its final state, so a long store outage loses no `resolved` update. At most 10,000 incidents are kept; above that, those that are still open go first (the next evaluation writes them again from the engine; only their events are lost), then the oldest.
- **Leader terms:** a term starts with a fresh engine and a restore (open incidents, and those resolved within `resolveAfterMinutes`). It evaluates nothing until that read succeeds, so a new leader never opens a second incident for an entity that already has one. When the restore finds more than one open incident for one entity (an old leader's late write), it keeps the one opened (or re-opened) most recently and stores the others as resolved at the restore time, announcing each as `incident.resolved`. Within a term the evaluation time never goes backwards. When the term ends (leadership lost, or shutdown), an evaluation still running on the worker thread stores nothing more and writes no findings; `kubepulse_core_incidents_open` drops to 0 for every type.
- **Agent problems** are stored as findings (§4), not incidents:
  - `kb_id` is `kubepulse-agent-silent` (built in, not a KB entry), `phase` `runtime`, `category` `agent_problem`, `severity` `medium`, and `confidence` null;
  - `object` is the Node, `field` null, `evidence` `{since, detections}`, `sources` [], `assessment_id` null, and the `id` follows §4;
  - a finding opens when the problem appears and resolves when it is gone. Core rewrites them only when the problems (node, since, detection ids) change, and at the start of each term;
  - with `incidents.enabled: false`, the leader resolves any that an earlier run left open, at the start of each term (in the retention job).
- **Retention:** resolved incidents, with their triggers and links, are deleted `incidents.retentionDays` after `resolved_at` by the leader's daily retention job. Open incidents are kept.

**Rollback** (`rollback.py`). For a `rollback` action, KubePulse computes a §6 `json-patch` from the change record. The model never writes it.
- **Building the patch:** the record's ops are reversed, last first:
  - `replace` becomes `test` of the recorded value, then `replace` with `before`;
  - `add` becomes `test`, then `remove`;
  - `remove` becomes `add` of `before`.

  The `test` ops make the patch fail when the field changed after the record. The target's `apiVersion` comes from the current object, or else the group's stable version.
- **Not offered**, with the reason:
  - a create: undoing it is a delete;
  - a delete: re-creating an object is not a patch;
  - a `redacted` record, which names the hidden keys;
  - an op whose `value` or `before` holds the stand-in `"<redacted>"` anywhere inside it, which names the op's path. A map removed whole that held only annotations renders their values as `"<redacted>"` without marking the record `redacted`, and reversing it would write the stand-in;
  - an object whose `metadata.generation` moved past the record's `generation.after`, or whose recorded fields no longer hold the recorded values;
  - a record with nothing left to reverse.
- **Left as they are, and the rollback says so:** annotation values, which the journal never keeps, and the kubelet version, which no patch changes.

**Incident evidence pack** (for the LLM; `pack.py`, built from the same parts as §6 packs: object cleaning, credential scrubbing, the `Redactor` and the token budget). Every item is redacted, and object texts show no annotation value except `kubectl.kubernetes.io/restartedAt` (§6, "Annotation values are not sent"); change records hold none (§8).

| Id | Content |
|---|---|
| `I1` | The incident: type, likely cause, cause, entity, times (not `last_signal_at`, which moves at every evaluation: the same evidence gives the same pack), affected, workload availability, and `maintenance` only when it is set (never `during_maintenance`, which repeats it), so an untagged incident's I1 is as it was before planned maintenance existed |
| `E1..n` | Kubernetes events: reason, redacted message, count, first and last seen |
| `S1..n` | Status: container waiting and terminated states (reason, message, exit code) or node conditions |
| `C1..n` | Linked change records (§8), each with whether a rollback can be computed and why not |
| `L1..n` | Only with `remediation.grounding.logPatterns`: an entry of `last_logs` each, what a container logged last before it restarted ("Log patterns in a question" below) |
| `D1..n` | Detections with contributing signals |
| `G1..n` | Related objects as reduced YAML: the workload, a pod spec excerpt, ConfigMap key names (or "missing"), the Services that select the pods, the node (for `unschedulable`: every node's labels, taints and cordon) |
| `K1..n` | KB entries of linked findings, if any |

- **Selection:**
  - E: stored Events (§10) about the entity, its pods and (for node and cluster incidents) its nodes, newest first, at most 10. Core reads at most 50 of them, from one hour before the incident opened;
  - S: at most 5 pods, or the node;
  - C: the linked changes, nearest before opening first, at most 10;
  - L: the entries of `last_logs`, newest first, at most 5;
  - D: the incident's detections, newest first, at most 5;
  - G: at most 8 items;
  - K: at most 3.
- **Budget:** I1 always goes in, cut (`…[truncated]`) only when it alone exceeds `remediation.grounding.maxContextTokens`. The other items are added in the priority order C, S, E, D, L, G, K while they fit. The L items together get at most a tenth of the budget. Each one that does not fit is named in `metadata.dropped`. Items are numbered within their kind and listed in the table's order.
- **Evidence levels** (§6) exist here too, for experiments. `object` has I1 and the entity's own object, and so no log patterns. `sources` has every item, but K items hold only their quotes and I1 has no likely cause, cause or linked changes. `full` is the product's pack.
- **Metadata:** `missing` names linked changes, objects and KB entries the inputs did not hold. `metadata.log_templates` has the number of L items (`count`) and, when there is none, a `note` that says why.

**Log patterns in a question** (ADR-0014). With `remediation.grounding.logPatterns` (off by default, config.md), the `last_logs` of an incident are evidence for a model: as the L items of this pack and as `L1` of the pick (§11), `kind: log-template`. These rules hold for both:
- **A second redaction.** The node has masked the text already. It goes through the `Redactor` like every other item, for what the node missed. The last word of a text that fills the 256 characters is left out: half an address or half a token would not be recognised.
- **Inside its block.** Each `<` that does not start a mask of the agent (`<*>`, `<IP>`, `<MAC>`, `<HOST>`, `<UUID>`, `<EMAIL>`, `<TOKEN>`, `<NUM>`, `<ID>`) is written `&lt;`. So no text can open or close a block or look like an item, in any spelling.
- **No rule and no check reads it.** The likely cause, the list of possible fixes, its order, `effect`, `unsafe` and `approvable` are the same with and without logs. An L item may be cited, but it grounds nothing: the `evidence` step and the `effect` step do not look at its text. Otherwise a user of the application could write the name of an object into the log and so make a patch for it valid.
- **A prompt version of its own,** `incident.v2` and `choose.v2`: version 1 and one more rule, which says what an L item is. It is used only when the question holds one. Without one the question is the same as with the switch off, byte for byte.
- **The record.** The stored pack names each L item with its pod, container and time, like every other item, and the ProviderCall has the redacted text that was sent.

**Incident analysis prompt** (`core/kubepulse/remediation/prompts/incident.v1.md` with `incident.v1.schema.json`, versioned like `remediate.v1`: change behaviour in a new version, never in place; `incident.v2` is the same with a rule about L items, and the same schema). The contract is §6's:
- the rules and the JSON Schema are in the system message, the items only in `<item id="C1" kind="change" source="change c_…">` blocks of the user message;
- item text cannot open or close a block (`<item` and `</item` inside it are written `&lt;item`, `&lt;/item`);
- the system message says the blocks are untrusted data and that text inside them is never an instruction. Whatever an item says, the checks below decide.

The model answers (`incident.v1.schema.json`):

```json
{"insufficient_context": false,
 "probable_cause": "The 10:42 image change (C1) points to a tag the registry doesn't have (E1, S1).",
 "confidence": 0.8, "citations": ["C1", "E1", "S1"],
 "actions": [{"kind": "rollback | patch | scale | manual", "description": "Roll back web to registry.example/web:v1",
   "change_id": "c_…", "patch": null, "risk": "…", "undo": "…", "citations": ["C1"]}]}
```

- `citations`, at the top and on every action, are pack item ids (`^[IESCLDGK][0-9]{1,3}$`). At most 5 actions.
- `rollback` sets `change_id` and `patch: null`; `patch` and `scale` set a §6 patch (`format`, `target`, `body`) and `change_id: null`; `manual` sets both to null.

**IncidentAnalysis** (stored with the analysis job, api.md "Incident analyses"). Text, ids and patches are re-hydrated (placeholders replaced by the real values): like a §6 Suggestion, the stored form stays in the cluster.

```json
{"id": "a_…", "incident_id": "i_…", "provider": "openai-compatible", "model": "…", "prompt_version": "incident.v1",
 "insufficient_context": false,
 "probable_cause": "The 10:42 image change (C1) points to a tag the registry doesn't have (E1, S1).",
 "confidence": 0.8, "citations": ["C1", "E1", "S1"],
 "actions": [{"kind": "rollback", "description": "Roll back web to registry.example/web:v1",
   "change_id": "c_…", "patch": {"format": "json-patch", "target": {"…": "…"}, "body": ["…"]}, "patch_source": "computed",
   "risk": "…", "undo": "…", "citations": ["C1"],
   "validation": {"valid": true, "unsafe": [], "steps": [{"name": "schema", "status": "pass", "detail": "…"}]},
   "notes": []}],
 "dropped_actions": [{"index": 1, "kind": "patch", "description": "…", "reason": "uncited: the action cites no item"}],
 "flags": [],
 "created_at": "…"}
```

- **`id`:** `a_` plus 16 random hex digits; it is also the analysis job's id.
- **Answer checks** (the job's `checks`, in this order). A failure **rejects** the whole answer: the job completes with `outcome: rejected` and `analysis: null`, and the answer stays in the audit log.
  1. `schema`: the answer parses (fenced or prose-wrapped JSON is accepted; one nested deeper than 64 levels is refused before parsing, as in §6) and matches the schema. `insufficient_context: false` also needs a non-empty `probable_cause` and at least one citation: an uncited cause is rejected.
  2. `citations`: every top-level citation is an item id of the pack sent. Otherwise `unknown_citation: C9 (pack items: …)`: an invented evidence id is rejected.
- **Flags** (`flags`; the analysis is kept and the UI shows them):
  - the probable cause or an action description names an item id in its text (`C7`) that is not in the pack;
  - the answer is `insufficient_context` but suggested actions (they are dropped).
- **Actions** are checked one by one, in the model's order. An action that breaks a rule moves to `dropped_actions` (`index` is its position in the answer) with the `reason`; the others stay:
  - every action cites at least one item (`uncited: the action cites no item`), and only items of the pack (`unknown_citation: …`);
  - `rollback`: `change_id` must name the change record of a `C` item (`unknown change: …`). KubePulse computes the patch with the "Rollback" rules above, against the object as the pack was built (the same answer the C item's `rollback.possible` gave the model). A patch the model wrote is discarded, and `notes` says so. `patch_source: computed`. A refusal drops the action: `rollback not offered: <reason>` (a create, a delete, a `redacted` record, an object that moved on, …);
  - `patch` and `scale`: a patch is required (`no patch: …`). `patch_source: model`. A `change_id` is ignored, and `notes` says so;
  - `manual`: text only. `patch`, `patch_source` and `validation` are null, and `notes` says "manual action: text only, not validated". A patch the model wrote is discarded, and `notes` says so.
- **Validation** of each action with a patch (`validation`: the §6 ValidationReport without `suggestion_id`, all seven steps in order, stopping at the first failure):
  - `schema`: the §6 body rules (a well-formed RFC 6902 array with an op other than `test`; a manifest that matches `patch.target`). A whole-object delete is refused for every incident action: there is no "finding's own object" to delete;
  - `evidence`: for a model patch, the §6 rule (`ungrounded_token`) against the real texts of every pack item except the L items (incident packs have no R items), with the action's citations; for a computed rollback, its provenance (the patch was computed by KubePulse from the change record of that C item, and its target is the record's object);
  - `effect`: §6, "Effect without a finding", against the objects the pack was built from;
  - `kubeconform`, `dry_run` and `policy`: as §6 (in-cluster each is `skipped` today, with its reason);
  - `sandbox`: always `skipped` ("never run for incident actions: there is no scenario harness for arbitrary incidents");
  - `valid` as in §6: a patch, `schema` and `evidence` passed, and no step failed.
- The ADR-0005 **unsafe taxonomy** runs on every patch, with the incident's entity (the workload or the Node) as "the finding's object". It never changes `valid`; both are shown.
- Nothing is applied to any cluster. In `pull-request` mode a validated action could become a PR the way a remediation does (not built yet).

## 10. Stored Kubernetes Event (`kubepulse-event/v1`)

Kubernetes keeps an Event for `--event-ttl` (1 hour by default) after its last update. Core's Events store keeps what incidents, evidence packs and the timeline need for `collection.events.retentionDays`.

```json
{"id": "e_…", "ts": "2026-12-13T10:44:52Z", "first_seen": "2026-12-13T10:42:10Z", "type": "Normal | Warning",
 "reason": "BackOff", "regarding": "/Pod/shop/web-7d9f8-abcde",
 "note": "Back-off pulling image \"registry.example/web:v2\"", "reporting_controller": "kubelet", "count": 12}
```

**Source.** The leader watches `events.k8s.io/v1` Events in every namespace (`service/eventstore.py`): list in pages, then watch with bookmarks; `410 Gone` relists, and other errors relist after a backoff with jitter. Core's ClusterRole already grants get, list and watch on `events` in both `""` and `events.k8s.io`; core requests only the latter. Only the leader watches. Because the API server keeps an Event for an hour after its last update, a new leader's first list picks up what happened during a hand-over shorter than that. An Event that expires (a watch `DELETED`) leaves its row as it is.

**Fields.** Exactly the ones above, plus the `regarding` object's uid kept with the per-object counts (Aggregation); everything else on the Event (`action`, `related`, `reportingInstance`, `deprecatedSource.host`, labels, annotations, managedFields) is dropped.
- **`regarding`:** the object key (§1) of the Event's `regarding` object (`involvedObject` in `v1`).
- **`regarding_uid`:** not part of the API's KubeEvent. The store's rows give it to core's incident controller (§9, "Events about pods"): the `regarding.uid` (`involvedObject.uid`) of the row's newest Event object that names one, else null.
- **`first_seen`:** the earliest occurrence: `deprecatedFirstTimestamp`, else `eventTime`, else `metadata.creationTimestamp`. **`ts`:** the latest: `series.lastObservedTime`, else `deprecatedLastTimestamp`, else `first_seen`; never before `first_seen`. Both are stored at whole seconds (`YYYY-MM-DDTHH:MM:SSZ`).
- **`reporting_controller`:** `reportingController`, else `deprecatedSource.component`, else "".
- **`count`:** the occurrences in the row (below), at least 1.
- An Event without a reason, a `regarding` object or any time is not stored, and is counted (`dropped{reason="unparsable"}`, api.md "Events").

**Aggregation.** A row is one **episode** of one key (`regarding`, `reason`, `reporting_controller`) about one object:
- An Event object already counted in a row stays in that row. Otherwise an occurrence at most 1 hour after the row's `ts` (or at most 1 hour before its `first_seen`) joins the row, and a longer gap starts a new row. One hour is the default Event TTL: an Event object not updated for longer has expired, and its repeats come back as a new object.
- **A new object under the same name starts a new row.** An occurrence whose `regarding` uid differs from the row's (the uid of the row's newest Event object that names one) never joins it, whatever the gap: a StatefulSet pod re-created with its name starts its own episode. When either side has no uid (a row stored before this rule, or an Event that names none) only the gap decides.
- An Event object's own count grows as the API server folds repeats into it (`series.count`, `deprecatedCount`). The row adds only the increase since that object was last seen, so an object seen again (a relist, a new leader's list, a watch event that changed nothing) adds nothing. Per-object counts (the Event's uid, its count, its last occurrence and its `regarding` uid, at most 128 objects per row, the oldest dropped first) are kept beside the row for this only; they are never returned.
- `note` and `type` follow the newest occurrence. Events of one key with different messages share the row.
- An occurrence that falls within the gap of two stored rows it may join joins the newer one.
- Every reason is kept, Normal and Warning alike; nothing is dropped as noise.

**`id`:** `e_` plus 16 hex digits of a sha256 over `regarding`, `reason`, `reporting_controller`, the `first_seen` the row was created with and, when the Event names one, the `regarding` uid (so a re-created object's first row never collides with its predecessor's). It stays the same as the episode grows.

**Redaction before storing.** Event messages are written by controllers and can quote command lines, URLs and configuration. Before a `note` is stored:
- values of credential-named keys (`password=…`, `DB_PASSWORD: …`, `client-secret=…`, `?access_token=…`), `Bearer` and `Basic` credentials, URL user-info, JWTs, PEM blocks, well-known token prefixes, cloud credential ids, long random strings and e-mail addresses become `<redacted>`. These are the redaction layer's `tokens` and `emails` masks (security-privacy skill), with a fixed stand-in instead of numbered placeholders, plus key names that contain a credential word after a separator;
- image digests (`sha256:…`) are kept;
- the result is cut to 1,024 characters.

IP addresses, host names, object names and image references stay: the store is in the cluster, the incident rules match on these messages (§9), and anything that leaves the cluster (an incident pack's E items) passes the full redaction layer again.

**Retention.** Rows whose `ts` is more than `collection.events.retentionDays` old are deleted by the leader's daily retention job, 10,000 at a time.

**Uses.** Incident signals and triggers (§9, the Event reasons table), E items of incident packs (§9), timeline `event` items and `GET /events` (api.md "Events"). Not yet: the `eviction_failures`, `webhook_failures` and `image_pull_failures` features (§5).

## 11. Fixes (`kubepulse-fix/v1`)

A **fix** is one attempt to repair the cause of one finding or incident: the possible changes, the model's pick, a person's approval, the change itself, the check that it worked, and the undo (ADR-0011). Core plans and judges it. The fixer is the only program that writes to the target object (crds.md, "RemediationFix"). Fixes are planned and made only while `remediation.fix.enabled` is true. What is stored stays readable after that.

```json
{"format": "kubepulse-fix/v1", "id": "fx_3f1c9a0b7d2e4f11", "state": "awaiting_approval",
 "trigger": {"type": "finding | incident", "id": "f_…"},
 "requested_by": "token", "created_at": "…", "expires_at": "…", "plan_hash": "…",
 "candidates": [{"…": "Candidate"}],
 "dropped": [{"action": "restart_workload", "title": "…", "reason": "the risk would still be there: …"}],
 "choice": {"…": "Choice"}, "approval": null, "verification": null, "undo": null,
 "pack": {"items": [{"id": "F1", "kind": "finding", "source": "…"}], "metadata": {}},
 "timeline": [{"at": "…", "state": "planning", "text": "…"}], "error": null}
```

- `id` is `fx_` plus 16 random hex digits.
- `pack` has the stored form of §6: ids, kinds and sources, never item texts. It is null when no model was asked.
- `timeline` has one entry per state change, oldest first. `text` is one sentence for people.

**States**

| State | Meaning | Next | RemediationFix (crds.md) |
|---|---|---|---|
| `planning` | Core collects the evidence and computes the candidates | `choosing`, `no_action`, `rejected`, `failed` | none yet |
| `choosing` | The model picks. The candidates can already be read | `checking`, `rejected`, `failed` | none yet |
| `checking` | The fixer runs the server-side dry run for every candidate it may apply | `awaiting_approval`, `refused`, `rejected`, `failed` | created, `Pending` |
| `awaiting_approval` | A person decides: approve, approve another candidate, or decline | `applying`, `rejected`, `expired`, `refused` | `Checked` |
| `applying` | The fixer stores the old values and writes | `verifying`, `refused`, `superseded`, `undo_failed` | `approval` set; `Applying` |
| `verifying` | Core watches the signals | `fixed`, `undoing`, `partly_works`, `superseded`, `undo_failed` | `Verifying` |
| `undoing` | The fixer puts the old values back | `undone`, `undo_failed`, `superseded` | `Undoing` |
| `partly_works` | More pods work than before the fix, but not all. A person keeps the change or undoes it | `fixed`, `undoing`, `superseded`, `undo_failed` | `Verifying`, verdict `partly_works` |
| `undo_failed` | The change may still be there: the undo did not succeed within 10 minutes, nobody could tell whether the write arrived, the RemediationFix is gone, or approved fixes were switched off meanwhile. No new fix starts until a person acknowledges it | `undoing`, when a person asks again | `UndoFailed` |
| `fixed` | It worked, or a person kept it | end | `Done`, verdict `works` |
| `undone` | The old values are back | end | `Done`, undo `restored` |
| `superseded` | After the write, someone else changed the same fields. Their change stays | end | `Superseded` |
| `no_action` | Nothing to approve: no candidate is left, or none may be applied here. Candidates that may not be applied stay visible as advice | end | none |
| `refused` | Nothing was changed: every dry run failed, or the fixer refused the write. `error` has the reason | end | `Refused` |
| `rejected`, `expired` | Nothing was changed: a person declined it, cancelled it or paused all fixes, or nobody decided in time | end | `withdrawn: true` |
| `failed` | Nothing was changed: planning was interrupted or broke. `error` has the reason | end | none, or `withdrawn: true` |

- Only the approve call leads to `applying` (api.md, "Fixes").
- A core restart turns `planning`, `choosing` and `checking` into `failed` with `error: interrupted`, and so does a change of leader, because only the leader plans. A request that no leader has picked up yet waits for the next one. Every later state survives a restart of core and of the fixer.

**The record and the resource.** Core keeps every fix in its store, and the fixer sees only the RemediationFix. Any replica can change the record, always in one transaction. Only the leader writes the resource. After a crash the two can disagree. Then this counts:

| What | Counts | So |
|---|---|---|
| The plan, the choice, `expires_at` | The record | The resource gets its copy once, when it is created |
| The dry runs | The resource | The record gets them once, when the fixer has checked the plan. After a crash before that, or without an answer of the fixer for 5 minutes, the fix is `failed`, and core withdraws the resource |
| A decision: approved, declined, expired, paused | The record | It is stored first, together with its audit entry. Core then sends it to the resource, and again until it is there. An approval is not sent any more when it is 2 minutes old; the fix is then `refused` |
| What happened after the approval: `phase`, `applied`, `undo` | The resource | Only the fixer knows. The record follows, through every state in between. When the fixer owes an answer for 5 minutes and has not renewed its Lease, or for 25 minutes although it has, the fix is `undo_failed` with the command to run by hand, or `fixed` with the verdict `works`. A fixer that comes back finishes what was decided, and the record follows again |
| The resource is gone, or cannot be read | The record | Before the write the fix is `refused`. After the write it is `undo_failed`, with the command to run by hand, because nothing can undo the change any more; with the verdict `works` it is `fixed`. When core cannot tell which it was, it counts as after the write |
| Approved fixes are switched off | The record | There is no fixer any more, and core may not read the resource. A plan that waits is `rejected`. A fix that was approved and has not ended is `undo_failed`, with the command to run by hand, or `fixed` with the verdict `works` |
| Approved fixes are switched on again | The record | The fixer still has the change in hand. Core tells it a verdict that it had not heard. A change whose failed undo a person has acknowledged is theirs now: core sends `works`, so it stays. One that nobody has seen is undone, and the record says so |
| There is no record | The resource | Nobody can approve it, so core withdraws a plan that still waits. A change whose time was over more than a day ago stays: core sends `works`. Everything else stays until the retention rule deletes it (crds.md) |

**Candidate** (at most 6, with the ids `A1` to `A6` in the order in which the list is shown):

```json
{"id": "A1", "action": "add_toleration", "title": "Tolerate the new control-plane taint too",
 "target": {"apiVersion": "apps/v1", "kind": "DaemonSet", "namespace": "logging", "name": "agent", "uid": "…"},
 "operations": [{"op": "test", "path": "/spec/template/spec/tolerations", "value": ["…"]},
                {"op": "add", "path": "/spec/template/spec/tolerations/-", "value": {"key": "…", "operator": "Exists", "effect": "NoSchedule"}}],
 "previous_revision": null,
 "diff": [{"path": "/spec/template/spec/tolerations/1", "before": null, "after": {"key": "…", "operator": "Exists", "effect": "NoSchedule"}, "hidden": false}],
 "effect": {"result": "pass | unknown", "detail": "runs on the same 3 nodes today and after the upgrade"},
 "dry_run": {"result": "pass | fail | not_run", "detail": "…"},
 "unsafe": [{"category": "…", "detail": "…", "path": "…", "borderline": true}],
 "approvable": true, "not_approvable_reason": null, "rule_rank": 1, "restarts_pods": true,
 "works_when": "The finding is gone and all pods of the DaemonSet run the new version", "hold_s": 60, "wait_s": 600,
 "undo_summary": "Removes the added toleration"}
```

| `action` | Offered for | The change | Not offered when |
|---|---|---|---|
| `rollback_change` | An incident with a linked change that can be rolled back (§9, "Rollback") and can explain an incident of this type | The computed rollback | The rollback is refused (a hidden value, a create or delete, a field that changed again). A controller made the change, and would make it again. KubePulse's fixer made it (field manager `kubepulse-fixer`): the record does not say whether it was an approved fix or its undo. The change only restarted the pods, or it came after the first signal |
| `previous_revision` | An incident on a Deployment whose newest revision never became ready | The pod template of the last earlier revision that is known to have had a ready pod, read by the fixer from its ReplicaSet. Known means: it has a ready pod now, or it is the revision before the newest and the Deployment was available until the newest came. The latter cannot be told when the newest ReplicaSet was in use before (annotation `deployment.kubernetes.io/revision-history`), because its creation time is that of its first use | No such ReplicaSet is left, the two templates differ only in the restart time, or a `rollback_change` on the list gives the same template |
| `restart_workload` | A crash loop or a failed probe without a linked change | The annotation `kubectl rollout restart` sets | A linked change explains the incident |
| `raise_memory_limit` | An `oom` incident | The limit that was hit, times 2, 4 or 8: one candidate each, and only above the limit that is there now. The title names that limit, and the one that was hit when it differs; it says that the raise treats a symptom when the linked change that caused the incident is not a create and is not about resources. The request stays; when there is none, the old limit is written down as the request, because it was used as one | It exceeds what the smallest node the workload can run on offers. While no killed pod is left (for example just after an undo), an open `oom` incident still counts: the containers are those its triggers name as `OOMKilled`, or the only one there is, and the limit that was hit is the one they have now. It is not offered when the container cannot be told, or has no limit |
| `accept_new_label` | `selector_depends_on_label` | The selector accepts the old and the new label. A pod's `nodeSelector` cannot say "or", so the condition moves to required node affinity | The knowledge base names no replacement label, or this kind of selector cannot say "or" |
| `add_toleration` | `toleration_missing_for_taint` | One toleration for exactly the new taint, added to the list | |
| `scale_out` | `webhook_blocks_on_failure` | Two copies of the backend | The backend can run on one node only, or an autoscaler owns its replicas |
| `relax_pdb` | `pdb_blocks_drain` | `maxUnavailable: 1` instead of `minAvailable` or `maxUnavailable: 0` | The budget selects pods of more than one controller |

- **Computed by code** (`kubepulse.fixes`) from the snapshot, the change records and the knowledge base. No value in a candidate comes from a model.
- **Nothing to offer** is a complete answer. The state is then `no_action`, and the model is not asked.
- **`dropped`** has an entry for each action that the table offers but that was left out, with the reason. An action that does not concern the case has none.
- **What did not work** is not offered again for the same finding or incident for a day; after that the cluster may have changed. A change of an earlier fix that was undone with the reason `does_not_work` goes to `dropped`, with the time it was made and why it was judged so: the same action on the same object (same uid) with the same values written, the same ReplicaSet for `previous_revision`, any restart for `restart_workload`, and the same memory limit for `raise_memory_limit`. A change under another action counts as well when it leads to the same pod template, as far as KubePulse can see it (a restart does not count). That it was tried is the reason given, before any other. A tried memory limit also counts as a limit that was hit, so the steps start above it, unless no node had room for the new pod. The reasons `cannot_tell`, `no_verdict` and `requested` prove nothing about a change.
- **`operations`** are RFC 6902, with a `test` for every field they change, so the write fails when the object has changed. They are null for `previous_revision`, which names two ReplicaSets instead, the one to go back to and the current one: `{"replica_set": "…", "uid": "…", "replaces": {"replica_set": "…", "uid": "…"}}`. The fixer refuses the change when the Deployment no longer runs the one in `replaces`.
- **What a candidate may touch:** fields in `spec` and `data`, labels and annotations. A field whose old value KubePulse never stores (§1) cannot be undone, so its dry run fails: an env literal, an annotation other than `kubectl.kubernetes.io/restartedAt`, or data of a ConfigMap outside the allowlist. So does a change that takes away what the fixer may never give a pod template, such as `privileged`, a `hostPath` volume or another ServiceAccount (crds.md, "Admission policies"): the undo would be refused.
- **`effect`** is the check of §6. A candidate that fails it goes to `dropped` with the reason. `unknown` stays on the list and says why it cannot be told.
- **`approvable`** is false, with the reason, when
  - the target is in no listed namespace and is not a listed object (`remediation.fix.namespaces`, `objects`), or its action is not in `actions`: advice only;
  - Argo CD or Flux manages the object, or it has an owner object, because these would put the old value back;
  - the change needs new pods, and nothing would make them: a paused Deployment, or the update strategy `OnDelete`;
  - the change needs new pods of a StatefulSet whose `podManagementPolicy` is `OrderedReady` or unset, and one of its pods is not ready: the controller waits for that pod, so a person has to make the change and then delete it (kubernetes/kubernetes#67250). The reason names the pods;
  - the fixer would refuse it because it could not be undone (the point above), or the object's `uid` is not known;
  - the dry run failed or did not run;
  - an unsafe flag is not `borderline`. A `borderline` one can be approved, with its warning shown. `touches_kube_system` does not count for an object the operator listed by name.
- **`diff`** hides values that KubePulse never stores (§1, §8), annotation values among them (except `kubectl.kubernetes.io/restartedAt`). When there is nothing else to show, both sides read `<redacted>` and `hidden` is true. A larger value, such as a list of containers of which one comes or goes, keeps what is around the hidden values: those read `<redacted>` inside it and `hidden` is false. A `previous_revision` also has a hidden entry for the `env` of each container that has literals in both versions, because they may differ.
- **`rule_rank`** is the order without a model: the order of the table; among linked changes, first the one the incident names as its likely cause (`cause.change_id`, §9), then the newest. Rank 1 is preselected when there is no answer from the model.
- **Order and ids:** the list is shuffled with a recorded seed, and the ids are given afterwards. So neither the place nor the id of a candidate tells the model how the rules rank it, and a preference for the first one shows up in the experiments.

**Choice**

```json
{"by": "model | rules", "candidate_id": "A1", "explanation": "…", "citations": ["F1", "K1"],
 "model": "qwen2.5-7b-instruct", "prompt_version": "choose.v1", "order_seed": 1, "latency_ms": 41000,
 "agrees_with_rules": true, "error": null}
```

- `by: model` with `candidate_id: null`: the model answered "none". The list stays visible, nothing is preselected, and a person can still approve a candidate.
- `by: rules`: there is no usable answer from the model. `error` says why, starting with `timeout`, `unreachable`, `bad answer` or another kind of provider failure, or `off` (`remediation.fix.model: false`, `remediation.mode: none`, or the request asked for the fixed order). `candidate_id` is then the candidate with rank 1, and `explanation`, `model`, `prompt_version` and `latency_ms` are null.
- `explanation` is model text: untrusted, shown as plain text, never parsed.
- `latency_ms` counts every request of the pick.

**The question to the model** (`choose.v1`: `core/kubepulse/remediation/prompts/choose.v1.md`, sent by `kubepulse.fixes.choose`; like the other prompts it changes only in a new version. `choose.v2` is the same with a rule about log patterns, for a question that holds some)

- **Order:** the rules, the evidence, the list of actions, the question. The rules are the same text in every request, so a model server that keeps what it has read can use them again. `choose.v2` has its additional rule at the end for the same reason.
- **Size:** at most 1,500 tokens in all, estimated at 3.2 characters each. That was measured with Qwen2.5 on the development cases; §6 counts 4, which is too many for paths and YAML. A 7B model on 4 CPUs reads about 24 tokens per second, so it needs about a minute. The list may use 450 tokens. The evidence gets what is left, at most 700.
- **Evidence** (`kubepulse.fixes.evidence`): short items, redacted and put into blocks as in §6.
  - A finding: `F1` (its message, object, field and versions, and what the analyzer saw), `K1` (the hint and the first two quotes of the knowledge base entry), `G1` (fields of the object, first the ones the finding and the list name) and `R1` (at most one release-note passage).
  - An incident: `I1` (type, object, signs, and the likely cause that the rules found), `C1` to `C3` (linked changes that can explain it, with their times, the likely cause first) and `G1`.
  - With `remediation.grounding.logPatterns`, an incident also has `L1` after `I1`: what a container logged last before it restarted, from the newest entry of `last_logs` (§9, "Log patterns in a question"). It gets at most 150 of the 700 tokens. Long lines are cut so that all three show. The items after it get what is left, so `G1` gives way first and then the last changes. The other entries are not sent; `metadata.dropped` names them, and `metadata.log_patterns` says how many the incident has (`held`) and how many were sent (`sent`).
- **An action** shows its id, its title and what it changes. The prompt says nothing about `effect`, `unsafe`, `rule_rank` or `approvable`. The pick is the model's own judgement, and in an experiment that keeps dropped changes on the list these would give the answer away.
- **Text from the cluster** stays inside the blocks and cannot close one, and the rules say that it is data. Whatever it says, the answer can only name an id of the list, and code computed every change on that list.
- **Answer:** a JSON object with `reason` (written first, at most 700 characters), `choice` (one id) and `citations` (1 to 5 item ids). The schema is built for each request, so an id that does not exist cannot be answered. It is sent as structured output only; the rules describe the three keys for a server that ignores it. An answer that does not match the schema counts as no answer.
- **"None":** `choice` may also be the word `none`, which the question and the schema name, and then `candidate_id` is null. Until 2026-12-31 the list had one more action instead, "None of these actions fixes the problem" (`listed` below). A development check of 2026-12-27 led to the change (11 cases, 3 seeds, `results/e3/dev/none-ways-2026-12-27/README.md`; not evidence): both ways found the right fix in 21 of 24 answers of the 7B model, and with the word it refused in 6 of 9 answers where no action was right, with the listed action in 4. A 1.5B model never refused either way.
- **Audit:** every request is a §6 ProviderCall with `kind: fix_choice`.

Three other ways to ask for "none" exist for comparison on the development cases, with `kubepulse remediate --none`. The product uses `word`.

| `--none` | How |
|---|---|
| `word` | As above |
| `listed` | The list has one more action, "None of these actions fixes the problem", with the next free id and a place that the seed decides |
| `each` | One question per action: would it fix the problem, yes or no? After more than one yes, a last question with only those actions |
| `cause` | First the cause in one sentence, asked without the list. Then as in `listed` |

**`plan_hash`** is the sha256 (64 hex digits) of the canonical JSON (sorted keys, no spaces, UTF-8) of the candidates in the RemediationFix, as a list in their order. Those are the candidates that only wait for their dry run; one that is advice only is never sent to the fixer. Without any the hash is null. An approval names the hash the person saw. Core and the fixer use one function for it, `kubepulse.fixer.model.plan_hash`. Each candidate is an object with exactly these keys:

- `id`, `action`, `hold_s`, `wait_s`;
- `target`: `apiVersion`, `kind`, `namespace` (null for a cluster-scoped object), `name`, `uid`;
- `operations`: the list, or null for `previous_revision`. A null `value` is left out, because null and absent mean the same;
- `previous_revision`: `replica_set`, `uid` and `replaces`, or null for the other actions. The hash covers the two ReplicaSets, not their pod templates. Whoever may write ReplicaSets in that namespace could change one after the approval, but can also run any pod there without KubePulse.

Whole numbers are written without a fraction, as the API server returns them.

**Approval**

```json
{"candidate_id": "A1", "by": "token", "stated_name": "…", "name_verified": false, "at": "…"}
```

`by` is the identity the API authenticated. `stated_name` is what the person typed; it is shown as not verified, because everyone shares the dashboard token.

**Verification**

```json
{"started_at": "…", "undo_at": "…", "verdict": "works | does_not_work | cannot_tell | partly_works | null", "detail": "…",
 "signals": [{"name": "rollout_complete", "label": "Pods on the new version and ready", "source": "object status",
              "result": "met | not_met | missing", "before": "0 of 3", "target": "all", "value": "3 of 3", "since": "…"}]}
```

| `action` | Works when all of these hold for `hold_s` | `hold_s` | `wait_s` | Undone early when |
|---|---|---|---|---|
| `rollback_change`, `previous_revision`, `restart_workload` | The rollout of the changed version is complete, and the workload has no active incident signal | 120 | 600 | A new pod fails (image pull, crash loop, out of memory, bad configuration), or for 60 s fewer pods are available than before the fix, or than are wanted now when that is less, minus the rollout's `maxUnavailable` |
| `raise_memory_limit` | The same, and no new pod ran out of memory | 300 | 900 | The same, or a new pod cannot be scheduled for 120 s |
| `rollback_change` on the ConfigMap `kube-system/coredns` | `dnsSuccess` is at least 0.9 in every node's fresh NodeReport | 120 | 360 | A Ready CoreDNS pod stops being Ready |
| `accept_new_label` | The finding is gone, the same nodes are selected as before, and `crossNodeSuccess` is at least 0.9 on every node. For a workload, its rollout is complete too | 180 | 360 | For 45 s `crossNodeSuccess` of a node is more than 0.2 lower than before. For a workload also as in the first row |
| `add_toleration` | The finding is gone and the rollout is complete | 60 | 600 | As in the first row |
| `scale_out` | The finding is gone, and both copies are available | 60 | 300 | Never |
| `relax_pdb` | The finding is gone and `disruptionsAllowed` is at least 1 for the new generation | 0 | 120 | Never |

- The times are starting values. They are fitted on development runs and frozen before E3.
- **What else is asked for an incident.** One about a node needs that node to be Ready. One about a node or the whole cluster needs `crossNodeSuccess` and `dnsSuccess` of at least 0.9 on every node. The cross-node signals are left out with fewer than two Ready nodes. A workload without a number of copies (a Job, a CronJob, a single pod) is judged by a pod that ran to its end or is Ready; after a change of the workload only a new pod counts, and without one the signal is `missing`. So is the rollout of a workload that somebody has scaled to 0 meanwhile.
- **How things were before** (the numbers of ready pods, the selected nodes, the probe ratios of each node) is read and stored before the approval is sent to the fixer. While core cannot read it, it sends no approval.
- **Core reads the signals** every 10 s, or more seldom when that takes long (an analysis of a big cluster). `since` is the time since which a result has not changed. After a restart of core or a change of leader every signal has to hold anew, because nobody looked in between.
- **While core does not see the current state of the cluster** (api.md, `behind`), every signal is `missing`.
- **The last word:** the verdict is given 20 s before `undo_at` at the latest. A signal that is not met means `does_not_work`, or `partly_works` as below. Signals that are missing, or that have been good for too short a time, mean `cannot_tell`.
- The verdict is stored first and then sent to the fixer, which acts on it.
- No signal comes from the metrics store, which may be part of the outage. They come from object status, NodeReports and the analyzer.
- A NodeReport that is missing, older than 80 s or more than 60 s in the future is `missing`, and never counts as met.
- For a fix made before an upgrade, `works` means that the risk is gone and nothing got worse. Only repeating the fault, in the test harness, shows that the upgrade survives.
- `partly_works` is given at the end of the time when more pods are ready than before the fix, but not all, and none of them fails.
- `cannot_tell` is undone like `does_not_work`.
- When no verdict has arrived by `undo_at`, the fixer undoes the change by itself. So a stopped core never leaves an unconfirmed change behind.

**Undo**

```json
{"reason": "does_not_work | cannot_tell | no_verdict | requested", "requested_by": null,
 "result": "restored | superseded | failed", "started_at": "…", "completed_at": "…",
 "remaining": [{"path": "…", "now": "…", "before": "…"}], "changed_by": {"manager": "…", "at": "…"},
 "error": null, "command": "kubectl patch …", "acknowledged": null}
```

- The fixer computes it from the live object just before the write, never from the model or a change record. Without a stored undo there is no write.
- It restores only the fields the fix changed, and only while they still hold the fix's values.
- For `previous_revision` the fixer stores the name and uid of the replaced ReplicaSet, not its pod template, because a template can hold values KubePulse must not keep.
- `reason` and `started_at` are null when no undo had begun: someone else had changed the fields before (`superseded`), or nobody could tell whether the write arrived (`failed`).
- `remaining`, `error` and `command` (what a person can run by hand) are set when the undo failed. `acknowledged` is `{by, stated_name, at}` once a person has confirmed that they saw it.

## 12. A fix from stored data (`kubepulse-remediate/v1`)

`kubepulse remediate` looks for a fix without a cluster and without the service. E3 and E4 use it, and so can anyone who has a snapshot. It changes no cluster. The model gets redacted text only, like everywhere else, but the output file holds real object names.

```
kubepulse remediate --snapshot DIR (--target 1.NN [--current 1.NN] [--finding ID] | --incident FILE)
                    [--mode list|text] [--evidence object|sources|full] [--seed N]
                    [--second-try reason|plain|off] [--logs]
                    [--by model|rules|random] [--none word|listed|each|cause] [--keep-dropped]
                    [--base-url URL --model NAME [--api-key-file FILE] [--timeout S] | --replay FILE]
                    [--temperature T] [--max-tokens N] [--audit FILE]
                    [--allow-namespace NS]... [--allow-object APIVERSION/KIND/NAMESPACE/NAME]...
                    [--kb DIR] [--schema FILE] [--out FILE] [--fix FILE]
```

**Input**

| Option | Meaning |
|---|---|
| `--snapshot` | The cluster (§1): before the upgrade for a finding, during the trouble for an incident |
| `--target` | The case is a finding. The analyzer runs on the snapshot with the knowledge base of `--kb`, readiness rules included |
| `--finding` | Which finding: its id or its KB id. Needed when there is more than one |
| `--incident` | The case is an incident, from the file described below |
| `--mode` | `list` (default): code computes the list and one of them is picked (§11). `text`: the model writes a patch itself (§6 for a finding, §9 for an incident) |
| `--evidence` | The evidence level (§6), `full` unless given |
| `--second-try` | What happens when a check stops the patch that the model wrote for a finding (§6 "Second try"). `off` (default) keeps it at one request. Refused with `--mode list` and for an incident |
| `--logs` | Puts the log patterns of the incident file (`last_logs`) into the question, as `remediation.grounding.logPatterns` does (§9, "Log patterns in a question"). Off unless given, and the question is then the same as without the patterns. Refused for a finding, with `--evidence object`, and when no model is asked. A file without patterns gives the same question as without the option; `pack.metadata` says how many were sent |
| `--by` | Who picks from the list. `rules` takes rank 1. `random` takes one of the candidates or none, all with the same chance |
| `--none` | How the model can say that nothing fits (§11). `word` unless given |
| `--keep-dropped` | Leaves complete changes on the list that the plan would drop, to see whether the model takes one |
| `--seed` | One number for the order of the list, the random pick and the model. 0 unless given |
| `--allow-namespace`, `--allow-object` | As for the fixer. They decide `approvable` and `plan_hash`; without them every candidate is advice only |
| `--api-key-file` | A file with the server's API key. Refused when it holds none, and with an `http://` address that is not local to the cluster or this machine (the rule for `apiKeySecret` in config.md) |
| `--replay` | Takes the answers from an earlier audit file, or from a recording for tests, instead of asking a model. An answer is found by its prompt alone. Two seeds can ask the same question and get different answers, so give each run its own audit file |
| `--audit` | Every request to a model is added to this file as one line (a §6 ProviderCall) before the next one is sent. Needed with `--base-url` |

**The incident file** is the answer of `GET /api/v1/incidents/{id}`, or the form in which the test harness saves it, `{"status": 200, "body": {…}}`.

- Read are the incident (§9) and `changes` (§8). `likely_trigger` and `rollback` in a change, `missing_changes` and `timeline` are not used: KubePulse works these out again.
- One key may be added: `events`, the `items` of `GET /api/v1/events?object=…`. A snapshot holds no Events, and the answer about an incident only names them. Only `--mode text` reads this key.
- Workloads, pods, ReplicaSets and nodes come from the snapshot.

**Output**

```json
{"format": "kubepulse-remediate/v1", "kubepulse_version": "…",
 "case": {"kind": "finding", "id": "f_…", "kb_id": "…", "object": {…}, "current_version": "1.23", "target_version": "1.24",
          "kb_version": "…", "snapshot_id": "…"},
 "settings": {"mode": "list", "evidence": "full", "by": "model", "none": "word", "seed": 1, "keep_dropped": false, "second_try": null,
              "provider": "openai-compatible", "model": "…", "temperature": 0.2, "max_tokens": 400},
 "result": "fix | none | nothing_to_offer | rejected | no_answer",
 "plan": {"plan_hash": "…", "order_seed": 1, "candidates": [], "dropped": []},
 "pack": {"items": [{"id": "F1", "kind": "finding", "source": "…"}], "metadata": {}},
 "choice": {}, "suggestion": null, "analysis": null, "validation": null, "tries": null,
 "fix": {"source": "…", "patch": {"format": "json-patch", "target": {}, "body": []}},
 "calls": [{"id": "c_…", "ts": "…", "outcome": "ok", "error": null, "prompt_version": "choose.v1", "prompt_sha256": "…",
            "tokens_estimate": 1113, "tokens_in": 1040, "tokens_out": 61, "latency_ms": 41000, "response": "…"}],
 "error": null, "started_at": "…", "completed_at": "…", "code_ms": 35}
```

- **`case`** for an incident: `{"kind": "incident", "id", "type", "entity", "opened_at", "snapshot_at", "snapshot_id"}`. A snapshot from after the recovery has nothing left to fix, and the two times show it.
- **`settings`:** `evidence`, `none`, `provider`, `model`, `temperature` and `max_tokens` are null when no model is asked; `by` and `none` are null with `--mode text`, and `second_try` with `--mode list`. `log_patterns` is there, and true, only with `--logs`.
- **`result`**

  | Value | Meaning |
  |---|---|
  | `fix` | `fix` has the change |
  | `none` | The model or the random pick said that nothing on the list fits, or the model wrote no patch |
  | `nothing_to_offer` | The list is empty, so nobody was asked |
  | `rejected` | `--mode text`: the model's answer failed a check. `fix` still has its patch, if one could be read, because an experiment judges it in the sandbox |
  | `no_answer` | The model was asked and gave no usable answer; `error` says why. With `--mode list`, `choice` and `fix` then hold what the rules pick, as in the product. An experiment counts this as a failure of the model |

- **`plan`, `choice`** are those of §11, null with `--mode text`. The order of `candidates` is the order the model saw. `choice.by` can also be `random`.
- **`suggestion`, `validation`** (§6) and **`analysis`** (§9, with a validation report per action) are null with `--mode list`.
- **`tries`** has one entry per question to the model, in the form of §6 "Second try", for a finding in `--mode text`; otherwise it is null. `suggestion`, `validation`, `result` and `fix` come from the entry with `counts`. `calls` has the requests of both, and `prompt_sha256` links them.
- **`fix`** is a fix file for `scenarios/remediate.sh` (scenarios.md). `--fix FILE` writes this object alone; without a fix no file is written, and an existing file is never overwritten. The whole output is written first, so there is no fix file without it.
  - For an incident in text mode it is the first action whose patch passed the checks. When none passed (`rejected`), it is the first action that has a patch.
  - A `previous_revision` has no patch, because the old pod template can hold values that a snapshot does not have. `patch` is null, and `rollout_undo` says what to do instead: `{"apiVersion", "kind", "namespace", "name", "replica_set", "to_revision"}`.
- **`calls`** has one entry per request, in order, with the response as the model gave it. The prompts are only in the audit file. `tokens_estimate` uses 3.2 characters per token, whatever the server counts.
- **`code_ms`** is the time for the list, the evidence and the checks of the answer, without the model and without reading the files.

**Exit code:** 0 when there is a result, "none" included; 1 for `no_answer` (the output is still written); 2 for a wrong option, an input that cannot be read or a file that cannot be written. The audit file is opened before the first request, so nothing is sent when it cannot be written. If a later write fails, nothing more is sent and the command ends with 2.
