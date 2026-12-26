# Upgrade-note inventory

One CSV per Kubernetes minor (`<minor>.csv`). Each row is one upgrade-relevant note, whether or not it can be checked. The inventory is the denominator for KB coverage and for Phase 3 extraction recall, so a row exists even when no entry does.

All rows are drafts (2026-12-12). The author verifies them along with the entries.

## Columns

| Column | Meaning |
|---|---|
| `minor` | Kubernetes minor in which the change takes effect, as a string (`1.24`) |
| `component` | Whose behaviour changes. Uses the KB `component` vocabulary (`docs/specs/data-formats.md` §3.1), which has `kube-controller-manager`, `kube-scheduler` and `etcd` values since the 2026-12-12 slice 2 contract change. Rows written before then used `kubernetes` for those components; they were changed together with the entry ids |
| `summary` | One-line paraphrase by the curator. **Not a quote**: quotes live only in KB entries |
| `source_url` | The primary source the row was taken from (opened 2026-12-12) |
| `category` | A §3.1 `change_type` (`label_removed`, `taint_added`, `taint_removed`, `api_removed`, `field_removed`, `default_changed`, `flag_removed`, `node_requirement`, `config_value`, `behavior_changed`, `deprecation_warning`, `addon_compatibility`), or one of three inventory-only values: `feature_gate` (a gate removed, locked or renamed), `client_side` (kubectl, client-go or kubeconfig only) and `informational` (no cluster impact expected, such as metric renames or test tooling). `config_value` also covers config files that snapshots do not hold; those rows are `no` or `partial` |
| `checkable` | `yes`: a check kind detects the at-risk state from a snapshot. `partial`: some aspect is detectable, or detection needs data or a check kind we lack (reason in `notes`). `no`: not detectable from cluster state |
| `kb_id` | The KB entry that covers the row, if any. Several rows may share one entry, and one row may list several entries separated by `;` (for example a PersistentVolume entry and an inline pod-volume entry for the same release note) |
| `notes` | Changelog section and PR number (as printed in the changelog; the PR pages were not opened), plus limits, open questions and `UNVERIFIED:` items |

## Sweep method

For each minor, in this order (`kb-entry` skill):

1. **CHANGELOG-1.xx.md**, the `vX.Y.0` section ("Changelog since v1.(X-1).0"):
   - **Urgent Upgrade Notes, Deprecation and API Change:** every item read in full. Every Urgent and Deprecation item has a row. API Change items have a row when they are upgrade-relevant; purely additive changes (new optional fields, new alpha features, metric additions, doc-only fixes) were read and left out.
   - **Feature, Bug or Regression, and Other (Cleanup or Flake):** scanned for the keywords `remove`, `removed`, `no longer`, `deprecat`, `default`, `kubeadm` and `kubelet`. Every kubeadm item has a row. These sections were **not** read line by line, so some upgrade-relevant items there may be missing.
   - **Patch releases (`v1.X.1`+):** not swept. One exception: v1.24.1 PR #109841 (kubeadm taint narrowing), found while checking the taint entry.
2. **Deprecated API Migration Guide**, the `v1.25` section in full. The guide has **no v1.24 section** (it lists v1.16, v1.22, v1.25, v1.26, v1.27, v1.29 and v1.32).
3. **Blog posts:** the "upcoming changes" posts for 1.24 and 1.25 and the 1.24 and 1.25 release announcements, read in full.

Quotes in entries were copied from these downloads and then machine-checked as verbatim substrings (whitespace-normalised, because the HTML and markdown sources wrap lines).

### Coverage of 1.24.0 and 1.25.0 changelog sections

| Section | 1.24 items | 1.24 handling | 1.25 items | 1.25 handling |
|---|---|---|---|---|
| Urgent Upgrade Notes | 10 | all recorded | 8 | all recorded |
| Deprecation | 15 | all recorded | 12 | all recorded |
| API Change | 46 | read in full; upgrade-relevant ones recorded | 33 | read in full; upgrade-relevant ones recorded |
| Feature | 81 | keyword scan | 52 | keyword scan |
| Bug or Regression | 106 | keyword scan | 86 | keyword scan |
| Other (Cleanup or Flake) | 56 | keyword scan | 26 | keyword scan |
| Documentation, Failing Test | n/a | n/a | 2 + 2 | not reviewed |

## Sources opened (2026-12-12)

| Source | URL | Status |
|---|---|---|
| CHANGELOG-1.24 | https://raw.githubusercontent.com/kubernetes/kubernetes/master/CHANGELOG/CHANGELOG-1.24.md | opened (raw.githubusercontent.com) |
| CHANGELOG-1.25 | https://raw.githubusercontent.com/kubernetes/kubernetes/master/CHANGELOG/CHANGELOG-1.25.md | opened (raw.githubusercontent.com) |
| KEP-2067 README and kep.yaml | https://raw.githubusercontent.com/kubernetes/enhancements/master/keps/sig-cluster-lifecycle/kubeadm/2067-rename-master-label-taint/README.md | opened |
| Deprecated API Migration Guide | https://kubernetes.io/docs/reference/using-api/deprecation-guide/ | opened |
| Kubernetes 1.24 removals blog | https://kubernetes.io/blog/2022/04/07/upcoming-changes-in-kubernetes-1-24/ | opened |
| Kubernetes 1.25 removals blog | https://kubernetes.io/blog/2022/08/04/upcoming-changes-in-kubernetes-1-25/ | opened |
| Kubernetes 1.24 release blog | https://kubernetes.io/blog/2022/05/03/kubernetes-1-24-release-announcement/ | opened |
| Kubernetes 1.25 release blog | https://kubernetes.io/blog/2022/08/23/kubernetes-v1-25-release/ | opened |
| Dockershim docs (two task pages) | https://kubernetes.io/docs/tasks/administer-cluster/migrating-from-dockershim/ | opened |
| Well-known labels, annotations and taints | https://kubernetes.io/docs/reference/labels-annotations-taints/ | opened; describes the current state, so not used as a version source |
| core/v1 `types.go` at v1.25.0 | https://raw.githubusercontent.com/kubernetes/kubernetes/v1.25.0/staging/src/k8s.io/api/core/v1/types.go | opened; confirms field names (`flocker`, `quobyte`, `storageos`, `glusterfs`, `portworxVolume`, `loadBalancerIP`) |
| kubeadm `constants.go` and the kube-proxy manifest at v1.25.0 | https://raw.githubusercontent.com/kubernetes/kubernetes/v1.25.0/cmd/kubeadm/app/constants/constants.go | opened; confirms the ConfigMap data keys `ClusterConfiguration` and `config.conf` |
| Pluto `versions.yaml` (cross-check only, not a KB source) | https://raw.githubusercontent.com/FairwindsOps/pluto/master/versions.yaml | opened |
| kube-scheduler `deprecated.go` at v1.23.0 and v1.24.0 | https://raw.githubusercontent.com/kubernetes/kubernetes/v1.23.0/cmd/kube-scheduler/app/options/deprecated.go | opened (slice 2); v1.23.0 defines `--address` and `--port`, v1.24.0 does not |
| Configure a PodDisruptionBudget; Safely drain a node | https://kubernetes.io/docs/tasks/run-application/configure-pdb/ and https://kubernetes.io/docs/tasks/administer-cluster/safely-drain-node/ | opened (slice 2) |
| Dynamic admission control; Admission webhook good practices | https://kubernetes.io/docs/reference/access-authn-authz/extensible-admission-controllers/ and https://kubernetes.io/docs/concepts/cluster-administration/admission-webhooks-good-practices/ | opened (slice 2) |
| Longhorn (concepts 1.13.0; maintenance, settings, important notes: latest) | https://longhorn.io/docs/1.13.0/concepts/ and https://longhorn.io/docs/latest/maintenance/maintenance/ | opened (slice 2); vendor docs |
| Rook-Ceph (Cluster CRD, node maintenance) | https://rook.io/docs/rook/latest-release/CRDs/Cluster/ceph-cluster-crd/ and https://rook.io/docs/rook/latest-release/Upgrade/node-maintenance/ | opened (slice 2); vendor docs |
| Kyverno troubleshooting; Gatekeeper failing closed and exempt namespaces | https://kyverno.io/docs/troubleshooting/ and https://open-policy-agent.github.io/gatekeeper/website/docs/failing-closed | opened (slice 2); vendor docs |

**Not opened:** the linked GitHub PR pages, the kubernetes-dev mailing-list announcement, and github.com `blob` pages (the raw files were used instead). No row depends on them.

## Pluto cross-check (API removals)

- All seven v1.25 removals in the migration guide match Pluto (`removed-in: v1.25.0`, same replacements; PodSecurityPolicy has none).
- **In the changelog but not in Pluto:** `node.k8s.io/v1alpha1` RuntimeClass, no longer served in 1.24 (CHANGELOG-1.24 Deprecation, PR #103061). It has an entry.
- **In Pluto but not in the 1.24.0 notes as an API removal:** `audit.k8s.io/v1alpha1` and `v1beta1` (`Policy`, `Event` and their lists), `removed-in: v1.24.0`. CHANGELOG-1.24 says only that the v1alpha1 and v1beta1 audit log versions were removed from `--audit-log-version` and `--audit-webhook-version`. These are file and wire formats, not served REST APIs, so there is no `api_removed` entry.
- **Deprecation timing:** Pluto marks `flowcontrol.apiserver.k8s.io/v1beta1` and `v1beta2` as `deprecated-in: v1.24.0`, and v1beta1 as `removed-in: v1.29.0`. The 1.24.0 notes contain no flowcontrol deprecation. The 1.25 removals blog lists flowcontrol v1beta1 among the removals planned for 1.26. Resolve this in the 1.26 sweep.

## Open questions for the author

Open:

1. **Deprecations through removal check kinds.** Deprecations use `field_removed`, `flag_removed`, `api_removed` or `config_value` as matchers, with `change_type: deprecation_warning` and severity `low`. Is that the intended pattern?
2. **CSIStorageCapacity v1beta1** (deprecated in 1.24, removal in 1.27) has no 1.24 entry yet; see its row.
3. **Rows unblocked by the slice 2 contract, not yet re-evaluated.** Dot paths now quote annotation keys (`metadata.annotations["…"]`, §3.2), so these rows could become entries: the 1.25 alpha seccomp annotations row, and the 1.24 `tolerate-unready-endpoints` row (still `UNVERIFIED`: the changelog does not give the full annotation key). Each needs its key confirmed from a primary source first.
4. **Event and EndpointSlice removals** are detectable only from manifests or Helm releases, never from a live cluster snapshot. Their rows are `partial` for that reason.
5. **`kube-scheduler` flags.** The changelog names no flags. The two entries rest on `deprecated.go` at v1.23.0 and v1.24.0 (an absence at v1.24.0 cannot be quoted); the author should confirm.

Resolved in slice 2 (2026-12-12): `fixtures` optional for `manual` entries; the finding object for `flag_removed` (§3.2); the component enum values for kube-controller-manager, kube-scheduler and etcd; `nodes_with_taint`; `path_mode: pod_spec` for inline pod volumes; string typing for predicates; `manifests/` in the fixture form.

## Readiness rules

`kb/readiness/` holds rules that apply to every upgrade (`applies.trigger: any_upgrade`). They are not tied to a release note, so they have no inventory rows and do not enter the coverage denominator.

## Author review checklist (slice 2, Track B1)

Entries are `draft`. Quotes were machine-checked as verbatim substrings (whitespace-normalised) of pages downloaded on 2026-12-12, for all entries in `kb/k8s/` and `kb/readiness/`.

**New entries**
- [ ] `k8s-1.25-kube-apiserver-event-events-v1beta1-removed`, `k8s-1.25-kube-apiserver-endpointslice-discovery-v1beta1-removed`: severity `medium`; migration-guide quotes; fixtures use `manifests/` (the analyzer cannot run them until manifest fixtures land).
- [ ] `k8s-1.24-kube-scheduler-address-flag-removed`, `k8s-1.24-kube-scheduler-port-flag-removed`: flag names confirmed from source at two tags, not from the changelog; severity `high` rests on the unconfirmed failure mode, as for the other flag entries.
- [ ] `k8s-1.25-kubernetes-{flocker,quobyte,storageos}-inline-volume-removed` and `k8s-1.25-kubernetes-{glusterfs,portworx}-inline-volume-deprecated`: inline pod-volume siblings of the PersistentVolume entries (`path_mode: pod_spec`, `volumes[].<plugin>`). The release-note sentence is shared with the sibling; the `types.go` quote is the `VolumeSource` line. Positive fixtures hold a Deployment and a CronJob; expectations carry no `field`, because the format of a `[]` path in a finding is not specified.
- [ ] `readiness-pdb-blocks-drain`: severity `medium` (the analyzer raises it to `high` on control-plane nodes); `ignore_namespaces` deliberately unset (Longhorn and Rook-Ceph PDBs are what stall drains). Check the Longhorn quote: it comes from the version-pinned 1.13.0 concepts page, because the `latest` pages do not use the word PodDisruptionBudget.
- [ ] `readiness-webhook-fail-closed`: severity `medium`; parameters written out although they equal the defaults. Kyverno and Gatekeeper quotes are vendor docs, secondary to the Kubernetes pages. Neither vendor documents kube-system as excluded by default: Kyverno excludes its own Namespace by default, and Gatekeeper's default is `Ignore`.

**Changed entries**
- [ ] `k8s-1.24-kubeadm-control-plane-taint-added`: added `nodes_with_taint {key: node-role.kubernetes.io/master, effect: NoSchedule}`. The effect comes from KEP-2067; the 1.24.1 changelog note names none. Check that kubeadm 1.24.1 matches the taint by key and effect, not by key alone (source not opened). The negative fixture is now a control-plane-labelled node without the master taint; the earlier negative (workload tolerating both taints) was dropped.
- [ ] Eight kube-controller-manager entries: `component` is now `kube-controller-manager` and the ids changed from `k8s-<minor>-kubernetes-kube-controller-manager-…` to `k8s-<minor>-kube-controller-manager-…` (files, fixture directories and inventory rows renamed together; no other file in the repo referenced the old ids, except historical outputs under `results/`).
- [ ] Every `flag_removed` entry: `expect.yaml` now names the object §3.2 requires. `k8s-1.24-kube-apiserver-insecure-port-flag-removed` has a mirror Pod and expects the Pod; all others expect the Node with `kubelet.flags` or `static_pods[<component>].flags`.
- [ ] Three `manual` entries (`k8s-1.24-kubernetes-sa-token-secrets-not-autogenerated`, `k8s-1.24-kubernetes-topology-spread-skew-excludes-unmatched-nodes`, `k8s-1.25-kubeadm-master-taint-removed`): `fixtures` and their directories removed.
- [ ] `k8s-1.25-kubeadm-unversioned-kubelet-configmap-locked`, `k8s-1.25-kube-proxy-userspace-mode-deprecated`, the five PersistentVolume plugin entries: notes only (open questions now answered by the spec).
- [ ] No existing entry held a pod-spec field in object mode, so none changed to `path_mode: pod_spec`; the pod-spec coverage is in the new inline-volume entries.

## Slice 3: Kubernetes 1.26, 1.27 and 1.28 (2026-12-12)

Same method as above, with these differences. Counts are bullet lines in the `v1.X.0` section of each changelog ("Changelog since v1.(X-1).0"), counted mechanically, so they are approximate.

| Section | 1.26 | 1.27 | 1.28 | Handling |
|---|---|---|---|---|
| Urgent Upgrade Notes | 3 | 3 | 4 | all recorded |
| Deprecation | 3 | 4 | 7 | all recorded |
| API Change | 38 | 70 | 42 | read in full; upgrade-relevant ones recorded, additive ones left out |
| Feature | 71 | 109 | 95 | 1.26 read in full; 1.27 and 1.28 keyword scan |
| Bug or Regression | 71 | 100 | 88 | keyword scan |
| Other (Cleanup or Flake) | 29 | 34 | 50 | keyword scan |
| Documentation, Failing Test | 1 + 0 | 3 + 3 | 1 + 3 | not reviewed |

The 1.27 changelog also has a "Known Issues" item (PreEnqueue, reverted in v1.26.1); it is not upgrade-relevant and has no row. Patch releases (`v1.X.1`+) were not swept, so anything fixed or reverted after `.0` is not reflected, except where the next minor's changelog says so (for example `NewVolumeManagerReconstruction`).

**Blog posts.**
- **Read in full:** the 1.26 and 1.27 "removals" posts, and the 1.26, 1.27 and 1.28 release announcements.
- **No 1.28 removals post:** none was found. The URL patterns tried returned 404 and a web search returned only the 1.27 and 1.29 posts. The 1.28 release blog's "Deprecations and removals" list was used instead.

### Sources opened (2026-12-12, slice 3)

| Source | URL | Status |
|---|---|---|
| CHANGELOG-1.26, -1.27, -1.28 | https://raw.githubusercontent.com/kubernetes/kubernetes/master/CHANGELOG/CHANGELOG-1.26.md (and 1.27, 1.28) | opened (raw.githubusercontent.com) |
| CHANGELOG-1.23 | https://raw.githubusercontent.com/kubernetes/kubernetes/master/CHANGELOG/CHANGELOG-1.23.md | opened; only to date the flowcontrol v1beta2 introduction |
| Deprecated API Migration Guide | https://kubernetes.io/docs/reference/using-api/deprecation-guide/ | opened; v1.26 and v1.27 sections, plus the v1.29 section for the v1beta3 availability sentence |
| Kubernetes 1.26 removals blog | https://kubernetes.io/blog/2022/11/18/upcoming-changes-in-kubernetes-1-26/ | opened |
| Kubernetes 1.26 release blog | https://kubernetes.io/blog/2022/12/09/kubernetes-v1-26-release/ | opened |
| Kubernetes 1.27 removals blog | https://kubernetes.io/blog/2023/03/17/upcoming-changes-in-kubernetes-v1-27/ | opened |
| Kubernetes 1.27 release blog | https://kubernetes.io/blog/2023/04/11/kubernetes-v1-27-release/ | opened |
| Kubernetes 1.28 release blog | https://kubernetes.io/blog/2023/08/15/kubernetes-v1-28-release/ | opened |
| core/v1 `types.go` at v1.26.0, v1.27.0, v1.28.0 | https://raw.githubusercontent.com/kubernetes/kubernetes/v1.28.0/staging/src/k8s.io/api/core/v1/types.go (and the other two tags) | opened; field lines for the in-tree volume plugins |
| kubeadm `constants.go` at v1.26.0, v1.27.0 | https://raw.githubusercontent.com/kubernetes/kubernetes/v1.27.0/cmd/kubeadm/app/constants/constants.go (and v1.26.0) | opened; ConfigMap keys `config.conf` and `ClusterConfiguration` |
| component-base `logs.go` and `klogflags.go` at v1.25.0 and v1.26.0 | https://raw.githubusercontent.com/kubernetes/kubernetes/v1.26.0/staging/src/k8s.io/component-base/logs/klogflags/klogflags.go | opened; confirms only `v` and `vmodule` remain (inventory row, no entry) |
| KEP-2845 (deprecate klog flags) | https://raw.githubusercontent.com/kubernetes/enhancements/master/keps/sig-instrumentation/2845-deprecate-klog-specific-flags-in-k8s-components/README.md | opened; flag list; its 1.26 date is marked tentative |
| Pluto `versions.yaml` (cross-check only) | https://raw.githubusercontent.com/FairwindsOps/pluto/master/versions.yaml | opened |

**Not opened:** linked GitHub PR pages, the KEPs behind the CRI and volume-plugin removals, and the Ceph, EBS, Azure and GCE CSI driver documentation.

### Pluto cross-check (slice 3)

- **Agree:** `autoscaling/v2beta2` HorizontalPodAutoscaler (`removed-in: v1.26.0`) and `storage.k8s.io/v1beta1` CSIStorageCapacity (`removed-in: v1.27.0`).
- **Disagree:** Pluto lists `flowcontrol.apiserver.k8s.io/v1beta1` FlowSchema and PriorityLevelConfiguration as `removed-in: v1.29.0` with replacement `v1beta3`, and `deprecated-in: v1.24.0`. The migration guide (v1.26 section), the 1.26 removals blog and CHANGELOG-1.26 all say v1beta1 stopped being served in 1.26. The two entries follow the primary sources. Pluto's generic `FlowControl` v1beta1 line does say `removed-in: v1.26.0`.
- **Flowcontrol deprecation timing** (open since the 1.25 sweep): CHANGELOG-1.23 introduces `v1beta2` ("with no changes in API spec", PR #104399), and no primary source opened in either sweep announces a v1beta1 deprecation in 1.24. Pluto's `deprecated-in: v1.24.0` has no primary source here.
- **Not in Pluto, in the changelog:** `resource.k8s.io/v1alpha1` (alpha, replaced in 1.27). Pluto does not track it.

### Open questions for the author (slice 3, continuing the list above)

6. **RESOLVED in slice 3 retrofit (B3, 2026-12-13), see "Slice 3 retrofit" below.** Original question: **In-tree volume plugin removals and CSI migration** (`k8s-1.27-kubernetes-aws-ebs-*`, `azure-disk-*`, `k8s-1.28-kubernetes-azure-file-*`, `gce-pd-*`). The release notes say the plugin was removed and name no object-level impact. CSI migration for these plugins was already GA (1.25 and 1.26 rows), so existing PersistentVolumes may keep working once the CSI driver is installed. The entries fire on the field regardless of the driver and use severity `high`. Should they be conditioned on the driver being absent (the `requires_detect` idea in data-formats §3.2), or lowered?
7. **RESOLVED in slice 3 retrofit (B3): five `flags[]` entries, one per component.** Original question: **klog flags (1.26)** are removed from every component, about 11 flags times 6 components. One `flag_removed` entry per pair is about 60 entries, so none were written; the row is `partial`. A `flags[]` list in `flag_removed` params would cover it in one entry per component.
8. **Seccomp annotations (1.27).** Two entries cover the pod-level key on Pod objects and on Deployment, StatefulSet, DaemonSet, ReplicaSet and Job templates. Not covered: CronJob templates and the container-level key (a per-container suffix). `path_mode: pod_spec` reaches the pod spec but not the template's metadata, so each template path is a separate entry. Is a CronJob entry wanted, or a `pod_template` path mode?
9. **`kb/inventory/1.25.csv` row for the alpha seccomp annotations** is still `partial` (this slice does not touch 1.25 files). It is now covered by the 1.27 entries, which fire when the upgrade crosses 1.27, not 1.25.
10. **`kube-proxy` userspace removal** (`k8s-1.26-kube-proxy-userspace-mode-removed`) is `high` because the blog says "will now fail". Should it be `critical` (Service networking on every node)?
11. **1.28 "Support for cgroup v1 is removed".** Read in context it ends the cgroup v2 swap note, so it is not a node requirement. If the author reads it as the kubelet dropping cgroup v1, a `node_requirement` entry on `cgroup.version` is the fix; the row says why none was written.
12. **`linux/arm` in 1.27.** The v1.27.0 download tables list no `linux-arm` artifacts. Patch releases were not swept, so the entry may be stale; the Node `architecture` value `arm` was not confirmed from a source.
13. **Scheduling gate names (1.27)** and **Seccomp `Localhost` without `localhostProfile` (1.28)** need a value-pattern or conditional check kind; both rows are `partial`.
14. **Deprecation entries still use removal matchers** (open question 1): the 1.26 to 1.28 deprecation entries (`flag_removed`, `field_removed`) follow the 1.25 pattern.
15. **Generated files.** The 44 entries and 88 fixtures were written by a throwaway script that checks every quote against the downloaded page before writing (83 quotes, all passed). The script is not in the repo.

### Author review checklist (slice 3)

All entries are `draft`. Quotes were machine-checked as verbatim, whitespace-normalised substrings of the pages named in each `sources[]` item (the pages were downloaded on 2026-12-12). `make kb-validate`: 114 entries, 0 problems, 222 fixtures passed.

**API removals** (`api_removed`, severity `medium`)
- [ ] `k8s-1.26-kube-apiserver-flowschema-flowcontrol-v1beta1-removed`, `...-prioritylevelconfiguration-flowcontrol-v1beta1-removed`: two entries for one guide paragraph; replacement `v1beta2` per the guide, `v1beta3` mentioned in the hint (guide v1.29 section). Pluto disagrees (see above).
- [ ] `k8s-1.26-kube-apiserver-hpa-autoscaling-v2beta2-removed`, `k8s-1.27-kube-apiserver-csistoragecapacity-storage-v1beta1-removed`: Pluto agrees; managedFields-based fixtures as in 1.25.
- [ ] `k8s-1.27-kube-apiserver-{resourceclaim,resourceclaimtemplate,resourceclass,podscheduling}-resource-v1alpha1-removed`: alpha API; one entry per kind as the note lists four; the note says the objects "must be deleted" but not the failure mode. Fixtures use the object's own `apiVersion`, and the minimal bodies were not validated against the alpha schema.

**Node and runtime**
- [ ] `k8s-1.26-kubelet-cri-v1alpha2-containerd-1-5-unsupported`: severity `critical` from "kubelet not registering the node". Negative fixture is containerd 1.6.0, the boundary.
- [ ] `k8s-1.27-kubernetes-linux-arm-binaries-not-shipped`, `k8s-1.28-kubelet-cgroup-v2-oom-group-kill`: see questions 11 and 12; the cgroup entry is an awareness notice on every cgroup v2 node (`low`).

**Config and kubeadm**
- [ ] `k8s-1.26-kube-proxy-userspace-mode-removed`: see question 10.
- [ ] `k8s-1.27-kubeadm-image-repository-k8s-gcr-io-not-published`: sources are the 1.27 blogs only (no changelog line). Overlaps in spirit with the 1.25 rewrite entry; this one fires when the stored value is `k8s.gcr.io` at a 1.27 upgrade.

**Flags** (`flag_removed`)
- [ ] Removed, severity `high`: `k8s-1.27-kube-controller-manager-{enable-taint-manager,pod-eviction-timeout}-flag-removed`, `k8s-1.27-kube-apiserver-master-service-namespace-flag-removed`, `k8s-1.27-kubelet-container-runtime-flag-removed`, `k8s-1.28-kube-scheduler-{lock-object-namespace,lock-object-name}-flag-removed`. The `high` rests on the unconfirmed failure mode, as for the 1.24 and 1.25 flag entries. The leading dashes are assumed where the release note omits them (`pod-eviction-timeout` in 1.26, `master-service-namespace` in 1.27).
- [ ] Deprecated, severity `low`: `k8s-1.26-kube-apiserver-master-service-namespace-flag-deprecated`, `k8s-1.26-kube-controller-manager-pod-eviction-timeout-flag-deprecated`, `k8s-1.28-kube-controller-manager-{volume-host-cidr-denylist,volume-host-allow-local-loopback}-flag-deprecated`, `k8s-1.28-kubelet-azure-container-registry-config-flag-deprecated`.
- [ ] The 1.27 changelog also says the kubelet `--master-service-namespace` flag is removed (PR #116015); no kubelet entry was written because the 1.26 and blog sources name only kube-apiserver.

**Volumes** (`field_removed`; PersistentVolume entry plus inline `path_mode: pod_spec` sibling per plugin)
- [ ] Removed, `high`: glusterfs and cinder (1.26), aws-ebs and azure-disk (1.27), azure-file and gce-pd (1.28). Several rest on one-line release notes that name no replacement; see question 6. `types.go` quotes are the struct-field lines.
- [ ] Deprecated, `low`: cephfs and rbd (1.28). Both plugins still work in 1.28.

**Annotations and fields**
- [ ] `k8s-1.27-kubelet-seccomp-alpha-pod-annotation-removed` and `...-in-templates`: first use of a quoted annotation key in a dot path (`metadata.annotations["..."]`, §3.2). Severity `medium` is a curator inference.
- [ ] `k8s-1.27-kubernetes-service-topology-aware-hints-annotation-deprecated`, `k8s-1.27-kubernetes-node-externalid-field-deprecated`: warning-only deprecations, `low`.

**Curator glosses without a quote.** Several `remediation_hint` sentences go beyond the quoted note; each is flagged `UNVERIFIED` in the entry's `notes`.

## Slice 3b: Kubernetes 1.29, 1.30 and 1.31 (2026-12-12 and 2026-12-13)

Same method as above. Counts are top-level bullet lines in the `v1.X.0` section of each changelog ("Changelog since v1.(X-1).0"), counted mechanically, so they are approximate. Entries, fixtures and CSVs were written with the Write and Edit tools; only throwaway scripts that check quotes and CSV consistency were run.

| Section | 1.29 | 1.30 | 1.31 | Handling |
|---|---|---|---|---|
| Urgent Upgrade Notes | 2 | none | 3 | all recorded |
| Deprecation | 3 | 2 | 8 | all recorded |
| API Change | 33 | 47 | 51 | read in full; upgrade-relevant ones recorded, additive ones left out |
| Feature | 93 | 81 | 102 | keyword scan (`remov`, `no longer`, `deprecat`, `default`, `kubeadm`, `kubelet`, `kube-proxy`, `cgroup`, `swap`, `cloud`); 1.30 also read as a list at 330 characters per line |
| Bug or Regression | 87 | 74 | 86 | keyword scan |
| Other (Cleanup or Flake) | 50 | 39 | 51 | keyword scan |
| Documentation, Failing Test, Uncategorized | 2 + 5 | 3 + 1 + 1 | 0 + 4 | not reviewed |

Not read line by line: Feature, Bug and Other, so upgrade-relevant items may be missing there. Several PR numbers in the 1.31 rows come from lines where the number was cut off by the 330 or 460 character display limit; those rows say so. Patch releases (`v1.X.1`+) were not swept. **The 1.30 changelog has no "Urgent Upgrade Notes" section.**

**Blog posts.** Read: the removals posts for 1.29, 1.30 and 1.31 (the 1.30 post is a "sneak peek" with no deprecations list; its swap section was used) and the release blogs for 1.29, 1.30 and 1.31 (their "Deprecations and removals" sections), plus the dedicated post on cgroup v1 maintenance mode. The 1.29 release blog confirms the in-tree cloud provider default and the flowcontrol v1beta2 removal.

### Sources opened (2026-12-12, slice 3b)

| Source | URL | Status |
|---|---|---|
| CHANGELOG-1.29, -1.30, -1.31 | https://raw.githubusercontent.com/kubernetes/kubernetes/master/CHANGELOG/CHANGELOG-1.29.md (and 1.30, 1.31) | opened; quotes machine-checked against these downloads |
| Deprecated API Migration Guide | https://kubernetes.io/docs/reference/using-api/deprecation-guide/ | opened; v1.29 section (flowcontrol v1beta2) and v1.32 section. The guide has no v1.30 or v1.31 section |
| Kubernetes 1.29 removals blog | https://kubernetes.io/blog/2023/11/16/kubernetes-1-29-upcoming-changes/ | opened |
| Kubernetes 1.30 sneak-peek blog | https://kubernetes.io/blog/2024/03/12/kubernetes-1-30-upcoming-changes/ | opened |
| Kubernetes 1.31 removals blog | https://kubernetes.io/blog/2024/07/19/kubernetes-1-31-upcoming-changes/ | opened |
| Kubernetes 1.29, 1.30, 1.31 release blogs | https://kubernetes.io/blog/2023/12/13/kubernetes-v1-29-release/, https://kubernetes.io/blog/2024/04/17/kubernetes-v1-30-release/, https://kubernetes.io/blog/2024/08/13/kubernetes-v1-31-release/ | opened |
| Moving cgroup v1 support into maintenance mode | https://kubernetes.io/blog/2024/08/14/kubernetes-1-31-moving-cgroup-v1-support-maintenance-mode/ | opened |
| core/v1 `types.go` at v1.30.0 and v1.31.0 | https://raw.githubusercontent.com/kubernetes/kubernetes/v1.31.0/staging/src/k8s.io/api/core/v1/types.go (and v1.30.0) | opened; field lines for azureFile, cephfs, rbd, portworxVolume |
| networking v1alpha1 `types.go` at v1.28.0 and v1.29.0 | https://raw.githubusercontent.com/kubernetes/kubernetes/v1.28.0/staging/src/k8s.io/api/networking/v1alpha1/types.go | opened; `ClusterCIDR` present at v1.28.0, absent at v1.29.0 (an absence is not quotable) |
| Pluto `versions.yaml` (cross-check only) | https://raw.githubusercontent.com/FairwindsOps/pluto/master/versions.yaml | opened |

**Not opened:** the linked GitHub PR pages and KEPs. The 1.31 kubeadm blog and the "Completing the largest migration in Kubernetes history" post were seen only as search results.

### Pluto cross-check (slice 3b)

- **Agree:** `flowcontrol.apiserver.k8s.io/v1beta2` FlowSchema and PriorityLevelConfiguration `removed-in: v1.29.0` (but Pluto names `v1beta3` as the replacement, where the guide names `v1`/`v1beta3`); `v1beta3` `removed-in: v1.32.0`.
- **Disagree (already recorded in slice 3):** Pluto also lists `flowcontrol.apiserver.k8s.io/v1beta1` as `removed-in: v1.29.0`; the guide and CHANGELOG-1.26 say 1.26.
- **Not in Pluto:** the alpha `networking.k8s.io/v1alpha1` ClusterCIDR removal.

### Open questions for the author (slice 3b, continuing the list above)

16. **MOSTLY RESOLVED in slice 3 retrofit (B3): `value_regex` now exists and the five manual entries are checkable; unchecked rows are listed below.** Original question: **Flag values.** `flag_removed` matches flag names, not values. Several at-risk states are values: `--cloud-provider=azure|gce|vsphere` (1.29 default off, 1.30 Azure and vSphere removed, 1.31 all code removed), `--enable-admission-plugins=SecurityContextDeny` (1.30) and `PersistentVolumeLabel` (1.31), `--cidr-allocator-type=CloudAllocator` (1.30), kube-proxy `--bind-address=127.0.0.1` (1.29). Five of these became `manual` entries (`k8s-1.29-kubernetes-in-tree-cloud-providers-disabled-by-default`, the two 1.30 cloud provider entries, `k8s-1.30-kube-apiserver-security-context-deny-admission-plugin-removed`, `k8s-1.31-kubernetes-in-tree-cloud-provider-code-removed`); the rest are rows only. Proposed: an optional `value` or `value_regex` param on `flag_removed`. Not invented here.
17. **azureFile contradiction.** CHANGELOG-1.28 says the in-tree azureFile plugin was "removed" (PR #118236; the 1.28 entries treat it that way) while CHANGELOG-1.30 says it is "deprecated" (PR #122576), and the field still exists in core/v1 at v1.30.0. The 1.30 entries are written as deprecations; the 1.28 entries (frozen for this slice) may overstate. Read the PRs before verifying either.
18. **(Still open for Portworx only; see the retrofit section.)** **CSI migration entries without a driver condition.** The 1.31 Portworx entries fire on every in-tree Portworx volume because no check kind reads a feature-gate default or tests for the CSI driver (`unless_detect`, data-formats 3.2 open item). Severity `medium` is the curator's choice.
19. **`parse: kernel` unused.** No 1.29 to 1.31 note states a kernel floor that applies to every node; the one candidate (kube-proxy nftables, kernel 5.13 and nft 1.0.1, 1.31) applies only when kube-proxy runs in nftables mode and needs a presence condition (`requires_detect`). Recorded as `partial` in the 1.31 inventory.
20. **Severity `high` on removed flags and plugin values** rests on an unconfirmed failure mode, as in earlier slices. The three flags that were already non-functional (`--horizontal-pod-autoscaler-*-delay`, `--proxy-port-range`) may deserve `medium`; kube-proxy's was set to `medium`.
21. **`--nodeport-addresses` (1.30).** The 1.30 default-change note appears contradicted by the 1.31 note and may have been reverted before 1.30.0 final; the row is `no` with `UNVERIFIED`. Patch releases were not swept.
22. **cgroup v1 maintenance mode (1.31)** is entered as `deprecation_warning`, severity `low`, because the sources say it is not a deprecation; the nearest `change_type` vocabulary was used.
23. **Alpha API entry (1.29 ClusterCIDR).** Group and version were taken from `types.go` at v1.28.0 because the changelog names neither; the negative fixture is a `ServiceCIDR` in the same alpha group.

### Author review checklist (slice 3b)

All entries are `draft`. Quotes were machine-checked as verbatim, whitespace-normalised substrings of the pages named in each `sources[]` item: 49 quotes, 0 problems, 0 over 300 characters. `make kb-validate`: see the handoff for the final count.

**API removals and deprecations** (`api_removed`)
- [ ] `k8s-1.29-kube-apiserver-{flowschema,prioritylevelconfiguration}-flowcontrol-v1beta2-removed`: `medium`; sources are the guide and the removals blog (the changelog has no line). Fixtures use managedFields as in 1.26.
- [ ] `k8s-1.29-kube-apiserver-{flowschema,prioritylevelconfiguration}-flowcontrol-v1beta3-deprecated`: `low`; removal matcher with deprecation change type (question 1).
- [ ] `k8s-1.29-kube-apiserver-clustercidr-networking-v1alpha1-removed`: `low`; see question 23. The `replacement` text points at ServiceCIDR as a different feature, flagged `UNVERIFIED`.

**Flags** (`flag_removed`)
- [ ] Removed, `high`: `k8s-1.31-kubelet-{keep-terminated-pod-volumes,iptables-masquerade-bit,iptables-drop-bit}-flag-removed`, `k8s-1.31-kube-controller-manager-{horizontal-pod-autoscaler-upscale-delay,horizontal-pod-autoscaler-downscale-delay,volume-host-cidr-denylist,volume-host-allow-local-loopback}-flag-removed` (question 20; leading dashes assumed for the HPA flags). `k8s-1.31-kube-proxy-proxy-port-range-flag-removed` is `medium`.
- [ ] Deprecated, `low`: `k8s-1.29-kube-apiserver-{cloud-provider,cloud-config}-flag-deprecated`. Name match, so `--cloud-provider=external` also fires; the note deprecates the parameter, not a value.

**Node facts** (`node_requirement`)
- [ ] `k8s-1.30-kubelet-memory-swap-unlimitedswap-dropped`: `high`; reads `kubelet.config.memorySwap.swapBehavior` from NodeFacts. Waits for the author's decision on nested-struct defaults: `when_absent` covers only a missing leaf under a present parent, and `memorySwap` is usually absent whole, so the entry records `missing_facts` on most nodes until that is decided.
- [ ] `k8s-1.32-kubelet-runonce-config-removed` (`when_absent: false`, types.go v1.31.0) and `k8s-1.34-kubelet-cgroup-driver-config-deprecated` (`when_absent: ''`, "not set", not the comment default `cgroupfs`): no `missing_facts` on nodes whose config file omits the field.
- [ ] `k8s-1.31-kubelet-cgroup-v1-maintenance-mode`: `low`; question 22. Blog sources only.

**Volumes** (`field_removed`; PersistentVolume entry plus inline `path_mode: pod_spec` sibling per plugin)
- [ ] Removed, `high`: cephfs and rbd (1.31). `types.go` quotes are the struct-field lines at v1.31.0.
- [ ] Deprecated, `low`: azureFile (1.30), question 17.
- [ ] `k8s-1.31-kubernetes-portworx-{volume-plugin,inline-volume}-csi-migration-default`: `medium`, `default_changed` change type, question 18.
- [ ] `k8s-1.31-kubernetes-pv-beta-mount-options-annotation-deprecated`: `low`; annotation key quoted in the dot path; `spec.mountOptions` as the replacement is a curator inference (`UNVERIFIED`).

**Manual entries** (no fixtures; question 16)
- [ ] `k8s-1.29-kubernetes-in-tree-cloud-providers-disabled-by-default`, `k8s-1.30-kubernetes-in-tree-{azure,vsphere}-cloud-provider-removed`, `k8s-1.31-kubernetes-in-tree-cloud-provider-code-removed`, `k8s-1.30-kube-apiserver-security-context-deny-admission-plugin-removed`: severity `high`; messages and hints carry curator glosses about the consequence, each flagged `UNVERIFIED`.

## Slice 3c: Kubernetes 1.32, 1.33 and 1.34 (2026-12-13)

### Coverage

| Minor | Inventory rows | Entries | checkable yes / partial / no | manual | withheld |
|---|---|---|---|---|---|
| 1.32 | 36 | 8 | 7 / 3 / 26 | 0 | 0 |
| 1.33 | 38 | 9 | 5 / 3 / 30 | 0 | 0 |
| 1.34 | 37 | 9 | 6 / 7 / 24 | 0 | 0 |

A `yes` row can carry several entries (for example the four DRA kinds share one row per minor). Rows without entries are `partial` or `no`, with the reason in `notes`.

### Method

- Read in full: Urgent Upgrade Notes, Deprecation and API Change sections of each `CHANGELOG-1.NN.md`. The 1.32 Urgent Upgrade Notes say there are none.
- Keyword-scanned only, not read in full: Feature, Bug or Regression and Other (Cleanup or Flake). Keywords: `remov`, `no longer`, `deprecat`, `default`, `kubeadm`, `kubelet`, `kube-proxy`, `cgroup`, `swap`, `cloud`, `action required`, `must`, `kernel`, `containerd`. Notes that match none of these may have been missed.
- Patch releases were not swept.
- The Deprecated API Migration Guide has a v1.32 section only; it has no 1.33 or 1.34 section.
- Blogs opened: 1.32, 1.33 and 1.34 release posts and the three sneak-peek posts. Entries sourced only from a blog: `k8s-1.34-kubelet-cgroup-driver-config-deprecated`, `k8s-1.34-containerd-v1-support-ending`, `k8s-1.34-kubernetes-service-preferclose-traffic-distribution-deprecated`.
- Pluto `versions.yaml` cross-check: agrees on flowcontrol v1beta3 (1.32), VAP and VAP binding v1alpha1 (1.33), `resource.k8s.io/v1beta1` deprecation (1.33) and `resource.k8s.io/v1alpha3` removal (1.34). It does not track `coordination.k8s.io/v1alpha1` LeaseCandidate or PodSchedulingContext. It lists VolumeAttributesClass v1beta1 as deprecated in 1.34; the changelog does not say so, so that row is `UNVERIFIED`.

### Open questions for the author (continuing the numbering)

24. New analyzer features exercised: `value_regex` (`k8s-1.32-kube-controller-manager-cloud-provider-in-tree-value-removed`) and `flags[]` (`k8s-1.33-kube-apiserver-cloud-provider-cloud-config-flags-removed`). Both fixtures pass; confirm the semantics match the spec.
25. `node_requirement` negatives: an absent node-fact field records `missing_facts` and fails a fixture, so the cgroupDriver negative uses `''` and the runOnce negative uses `false`. Is that the intended way to express "safe"?
26. `k8s-1.34-kubelet-cgroup-driver-config-deprecated`: effective kubelet config versus config file is ambiguous in the node facts. The entry reads whatever the fact reports.
27. `k8s-1.34-kubernetes-service-preferclose-traffic-distribution-deprecated` uses `default_changed` with `fires_when: equals` as a value matcher. Acceptable, or should it be a `config_value` check?
28. DRA `v1alpha3` removals (1.34) and `v1beta1` deprecations (1.33) detect through `managedFields`; objects once written at that version can false-positive.
29. Severity `high` on removed flags is a curator assumption, as in earlier slices.
30. `k8s-1.32-kube-apiserver-serviceaccount-enforce-mountable-secrets-annotation-deprecated`: the component is a curator inference.
31. Left without entries: cgroup v2 with kernel below 5.8 (1.32, needs two facts ANDed), Endpoints deprecation and StatefulSet serviceName validation (1.33), static pods referencing API objects, DRA admin-access label rename and the kube-proxy wait-interval flag (1.34; the flag name is not stated). Should any become `manual` entries?

### Author review checklist

For each entry: open the source URL, confirm the quote, confirm component and severity, run the positive and negative fixture, then set `review.status` yourself. All 26 entries are `draft`.

## Slice 3 retrofit (track B3, 2026-12-13)

Existing entries in 1.26 to 1.31 and `kb/addons/` retrofitted with `applies.when_detected` / `unless_detected` and `flag_removed` `flags[]` / `value_regex` (data-formats 3.2). Quotes were machine-checked as verbatim, whitespace-normalised substrings of pages downloaded on 2026-12-13 (HTML tags removed). All entries stay `draft`.

**Fixture limit.** An entry has one negative fixture. For every `unless_detected` and `when_detected` entry the negative now proves the condition (the at-risk field or kernel is present, the detected workload is absent or present as the condition requires). The earlier negative (PVC or CSI-backed volume instead of the in-tree field; kernel 5.10.0-21 boundary) was replaced; the kernel boundary is covered by `core/tests/prechange/test_checks_node_level.py`, the field-absent case by the positive fixtures of the same check kind elsewhere.

**Resolved questions**
- **Q6 (CSI migration).** `unless_detected` added to ten entries, only where a primary source says migration serves existing in-tree volumes: Cinder (1.26: DaemonSet `csi-cinder-nodeplugin`), AWS EBS (1.27: `ebs-csi-node`), Azure Disk (1.27: `csi-azuredisk-node`), Azure File (1.28: `csi-azurefile-node`), GCE PD (1.28: `csi-gce-pd-node`), each as PersistentVolume and inline entry. Sources: the `release-1.26`/`1.27`/`1.28` docs (`volumes.md`: migration redirects to the CSI driver and needs no PV change), a changelog line for GA, and the driver's own install manifest (master, not a contemporary tag). Left unchanged, with reasons: glusterfs (no CSI driver or migration; the 1.26 docs say the driver was removed), cephfs and rbd 1.28 deprecations (plugin still works) and 1.31 removals (docs show RBD migration only behind a non-default gate; none for cephfs), Portworx 1.31 (the entry is about the migration default itself, and no Portworx primary source was opened), azureFile 1.30 deprecations (plugin still works). The condition tests the node DaemonSet only; a driver installed under another name is not detected, so the entry still fires (safe direction).
- **Q7 (klog).** Five entries, `k8s-1.26-{kubelet,kube-apiserver,kube-controller-manager,kube-scheduler,kube-proxy}-klog-flags-removed`, each with the same 11 flags. `--log-flush-frequency` is excluded (kept per KEP-2845 and `logs.go` at v1.26.0). kube-proxy is not named in the KEP; it is included because its `main` calls `cli.Run` at v1.25.0.
- **Q16 (flag values).** Converted: the in-tree `--cloud-provider` values for 1.29 (any value other than `external`; kubelet, kube-apiserver, kube-controller-manager), 1.30 (`azure|vsphere`, three components) and 1.31 (`gce`, three components), replacing four manual entries, and `--enable-admission-plugins` containing `SecurityContextDeny` (1.30). The 1.29 row stays `partial` (the credential-provider gate is not a flag).
- **Kernel minimums.** `addon-calico-kernel-minimum` and `addon-cilium-kernel-minimum` now carry `when_detected` on the CNI DaemonSet; the "cannot tell whether the cluster runs X" false positive is gone.

**Still open (Q16 rows, no entry written):** `--cidr-allocator-type=CloudAllocator` (1.30, deprecation), `PersistentVolumeLabel` in `--enable-admission-plugins` (1.31), kube-proxy `--bind-address=127.0.0.1` (1.29), and the 1.26 and 1.27 `--cloud-provider=openstack|aws` rows. Each fits `value_regex` but was outside this track's brief or lacked a flag-level source. Q18 stays open for Portworx.

### Author review checklist (slice 3 retrofit)
- [ ] `addon-calico-kernel-minimum`, `addon-cilium-kernel-minimum`: detection copied from the compatibility entries; no version group, so Calico below 3.29 and Cilium 1.17 or older can still be flagged.
- [ ] The ten CSI-migration entries: the `unless_detected` DaemonSet names come from master manifests; check them against the driver release you consider supported. Confirm that "CSI migration GA and locked" is enough to call the in-tree removal harmless when the driver is present. Severity `high` now applies only without the driver.
- [ ] Five klog entries: the flag list (KEP-2845 plus `klog.InitFlags` at v1.25.0), severity `high` (consequence of an unknown flag is UNVERIFIED), kube-proxy inclusion.
- [ ] Nine cloud-provider entries and the SecurityContextDeny entry: one entry per component to fit `flag_removed`; the 1.29 entries still fire when `DisableCloudProviders=false` is set; the 1.30 and 1.31 value strings come from provider registrations in `legacy-cloud-providers`, the component list from the 1.29 post. The 1.29 kube-apiserver entry overlaps the deprecation entry (two findings).
- [ ] Deleted manual entries (ids no longer exist): `k8s-1.29-kubernetes-in-tree-cloud-providers-disabled-by-default`, `k8s-1.30-kubernetes-in-tree-{azure,vsphere}-cloud-provider-removed`, `k8s-1.31-kubernetes-in-tree-cloud-provider-code-removed`.

## Slice 3d: Kubernetes 1.35, 1.36 and 1.37 (2026-12-13)

Counts (inventory rows; yes / partial / no): 1.35 has 28 rows (7 / 6 / 15), 1.36 has 34 (4 / 5 / 25), 1.37 has 27 (4 / 10 / 13). Entries: 6 per minor, 18 in total, of which 3 are `manual` (no fixtures) and 15 have a positive and a negative fixture. All are `draft`. Entries, fixtures and CSVs were authored with Write and Edit; scripts were used only to check quotes (every quote a whitespace-normalised substring of the downloaded page, at most 300 characters) and CSV shape.

**Sweep.** `CHANGELOG-1.35.md`, `-1.36.md` and `-1.37.md` at master (the v1.X.0 sections): Urgent Upgrade Notes, Deprecation and API Change read in full, Feature read in full, Bug and Other scanned by keyword only (removed, default, deprecat, flag, gate, required, must). Patch-release sections were not swept. The 1.37 file begins at a patch release; only the v1.37.0 section was used. Also opened: the 1.35 release blog, the 1.36 and 1.37 sneak-peek and release blogs, the 1.38 sneak peek, the cgroup v2, CRI cgroup-driver, IPVS, ExternalIPs, SELinux and cpu-conversion blogs, and source at tags (`kubelet/config/v1beta1/types.go` v1.35.0 and v1.36.0, `scheduling/v1alpha2/types.go` v1.36.0, `storage_scheduling.go` v1.36.0 and v1.37.0, `storage_resource.go` v1.36.0 and v1.37.0). The Deprecated API Migration Guide has no sections for these minors (its latest removal is 1.32). Pluto agrees on two removals (storagemigration v1alpha1 and VolumeAttributesClass v1alpha1, both 1.35) and does not track the `scheduling.k8s.io` alpha APIs or kubelet items.

### Scenario ids

**`k8s-1.35-cgroup-v1-unsupported` (S13): written.** Sources support minor 1.35 and a `node_requirement` on the cgroup version. Quotes: "`failCgroupV1` will be set to true from 1.35. This means that nodes will not start on a cgroup v1 by default." (CHANGELOG-1.35.md); "Since v1.35, the kubelet fails to start on nodes that use cgroup v1 unless you set failCgroupV1: false in the kubelet configuration." (1.38 sneak peek, https://kubernetes.io/blog/2026/11/23/kubernetes-v1-38-sneak-peek/). Meaning differs from "unsupported": the kubelet does not start by default and `failCgroupV1: false` opts out; the entry reads two facts (`node_requirement` with `unless`): a node that sets `failCgroupV1: false` in its kubelet config is exempt and listed in `coverage.not_evaluated`; an absent setting takes the documented default `true` (types.go at v1.35.0). The cgroup v2 blog (2026-10-06) says cgroup v1 remains a fallback in 1.36 and is scheduled for removal in 1.38.

**`k8s-1.36-containerd-v2-required` (S12): NOT written.** The sources disagree on the minor. Early sources say 1.36: "The last Kubernetes release to offer this support will be the last released version of v1.35, and support will be dropped in v1.36.0." (CRI cgroup-driver announcement blog); "before upgrading to the next Kubernetes version, you must switch to containerd 2.0 or later." (1.35 release blog, "Final call for containerd v1.X"). Later primary sources move enforcement: CHANGELOG-1.36.md (PR #136846) "Deferred the removal of deprecated kubelet configuration flags (and their related fallback behavior) from version 1.36 to 1.37, aligning with the end of containerd v1.7 support."; CHANGELOG-1.37.md (PR #139121) "Deferred the deprecation removal timeline for the configuration flags (and the related fallback behavior) from `v1.37` to `v1.38` to align with containerd `v1.7` support."; 1.38 sneak peek: "In v1.38, the kubelet defaults to not allowing the legacy configuration mechanism: it will be both deprecated and unavailable unless explicitly re-activated." No source opened says what a 1.36 or 1.37 kubelet does on containerd 1.7 (the fallback still works), so a 1.36 entry would predict a break the sources do not support. `docs/specs/scenarios.md` S12 and `docs/specs/data-formats.md` 3.2 name this id with minor 1.36; the author should decide whether to retarget S12 to 1.38 (which needs a 1.38 sweep) or drop it. Inventory rows: 1.36 (partial, no kb_id, WITHHELD) and 1.37 (PR #139121).

### Open questions for the author (slice 3d)
32. Severity `critical` for the cadvisor flags, the pod-infra-container-image flag and cgroup v1 (kubelet fails to start) departs from the `high` used for flag removals in earlier slices. Rubric says a node going down is critical; confirm or normalise.
33. IPVS removal version conflicts: the 1.37 sneak peek says disabled by default by 1.40 and removed by 1.43; the 2026-11-16 SIG Network blog says removal in 1.40. The 1.35 ipvs entry is a low-severity deprecation and states no version; confirm that is enough.
34. `resource.k8s.io/v1beta1` removal was planned for 1.36 (1.33 note, Pluto) but is not in the 1.36 changelog and `storage_resource.go` at v1.36.0 and v1.37.0 still registers v1beta1. Recorded as `no`/UNVERIFIED; no entry.
35. SELinuxMount: the 1.36 sneak peek said GA, the 2026-04-22 blog says Beta and off, and the 1.37 changelog (PR #139956) presents it as a 1.37 change. The entry is manual, with the conflict in its notes.
36. Left without entries (partial or no): PodCertificateRequest v1 field removal, kubeadm v1beta3 removal, removed GA feature gates, static pods referencing API resources, webhooks skipping virtual resources, DRA RBAC, StrictIPCIDRValidation, `trafficDistribution` PreferClose and Partitionable Devices ResourceSlices. Reasons are in each row's notes.
37. Deprecation entries use removal-style matchers with `change_type: deprecation_warning` and severity low (question 1).

### Author review checklist (slice 3d)
- [ ] The two scenario-id decisions above (S12 withheld, S13 written with a weaker meaning).
- [ ] The three manual entries (1.35 pod exec/attach/portforward require `create`, 1.36 kubeadm flex-volume integration, 1.37 SELinuxMount) and why no check kind fits.
- [ ] `k8s-1.37-kubelet-event-record-qps-zero-unlimited`: reads node facts `kubelet.config.eventRecordQPS`; an absent value takes the documented default 50 (`when_absent`, types.go at v1.36.0), an uncollected `kubelet.config` is `missing_facts`.
- [ ] Portworx pair (1.36): PersistentVolume and inline pod volume as separate entries, as for the other in-tree plugins.
- [ ] `kb/inventory/1.37.csv` row for IPVS has no `kb_id` because its entry lives under 1.35.

## Slice 1.38: Kubernetes 1.38 (2026-12-17)

Counts (inventory rows; yes / partial / no): 1.38 has 57 rows (3 / 17 / 37). Entries: 6, of which 2 are `manual` (no fixtures) and 4 have a positive and a negative fixture. All are `draft`. Entries, fixtures and the CSV were authored with Write and Edit; a script was used only to check quotes (every quote a whitespace-normalised substring of the downloaded page or source file, at most 300 characters) and CSV shape. The gate `kubepulse kb validate ../kb` reported 206 valid entries, 0 problems, 394 fixtures passed, 0 failed.

**Sweep.** `CHANGELOG-1.38.md` at master, the v1.38.0 section (released 2026-12-16): Urgent Upgrade Notes, Deprecation, API Change and Feature read in full; Other (Cleanup or Flake) read in full; Bug or Regression scanned by keyword only (removed, no longer, default, now reject, breaking, cgroup). The pre-release sections (alpha, beta, rc) were not swept. Also opened: the 1.38 release blog (https://kubernetes.io/blog/2026/12/16/kubernetes-v1-38-release/, the "Deprecations, removals and community updates" section), the 1.38 sneak peek (https://kubernetes.io/blog/2026/11/23/kubernetes-v1-38-sneak-peek/), `CHANGELOG-1.37.md` (the deferral line), and source at tag v1.38.0: `cmd/kubelet/app/server.go`, `pkg/features/kube_features.go` (searched, not quoted), `staging/src/k8s.io/kubelet/config/v1beta1/types.go` and `staging/src/k8s.io/component-base/featuregate/feature_gate.go`. The Deprecated API Migration Guide was not reopened (its latest removal section is 1.32, as in slice 3d).

### The S12 answer (containerd < 2.0)

**`k8s-1.38-containerd-v2-required` is NOT written. 1.38 does not enforce containerd 2.0 and defers again, to 1.39.** What a 1.38 kubelet does on containerd 1.7: it keeps running. It logs a warning and falls back to the `cgroupDriver` in its own configuration. Evidence:
- CHANGELOG-1.38.md, Deprecation, PR #144484: "Changed the `kubelet` `CRILosingSupport` metric to report `1.39.0` instead of `1.38.0` as the release where the `cgroupDriver` fallback is planned to be removed. Changed the `kubeadm` preflight warning to refer to "a future release" instead of `1.38`."
- CHANGELOG-1.37.md (the deferral to 1.38, PR #139121): "`kubelet`: Deferred the deprecation removal timeline for the configuration flags (and the related fallback behavior) from `v1.37` to `v1.38` to align with containerd `v1.7` support."
- Source at v1.38.0, `cmd/kubelet/app/server.go`, function `getCgroupDriverFromCRI`: when `RuntimeConfig` returns `codes.Unimplemented` the kubelet registers `CRILosingSupport`, increments it with the label `"1.39.0"`, logs "CRI implementation should be updated to support RuntimeConfig. Falling back to using cgroupDriver from kubelet config." and returns nil. Other errors are retried three times and then returned (the kubelet exits).
- The 1.38 sneak peek said the opposite: "In v1.38, the kubelet defaults to not allowing the legacy configuration mechanism: it will be both deprecated and unavailable unless explicitly re-activated." and named a `LegacyCgroupDriverFallback` gate that would re-activate it, and that "the kubelet will actually reject" the `cgroupDriver` field. That gate appears in none of CHANGELOG-1.38, the 1.38 release blog, CHANGELOG-1.37 or `kube_features.go` at v1.38.0 (searched), and the release blog's removals section does not mention the change. The sneak peek is superseded by PR #144484 and the v1.38.0 code.

What is written instead: `k8s-1.38-containerd-v1-cgroup-driver-fallback-warning`, a `deprecation_warning` of severity `low`, a `node_requirement` on `status.nodeInfo.containerRuntimeVersion` (containerd below 2.0.0), the same check as `k8s-1.34-containerd-v1-support-ending`. It does not break anything at 1.38, so S12 as written in `docs/specs/scenarios.md` and `docs/specs/data-formats.md` 3.2 (containerd < 2.0 breaks at 1.38) has no source. A scenario with a hard break needs the release that removes the fallback (1.39 per the metric label, planned and already moved twice), which is not released. The caller updates the specs; the entry is not bent to fit S12. That a runtime lacking `RuntimeConfig` is containerd 1.x rests on the 1.34 and 1.35 blogs and "align with containerd v1.7 support"; containerd source was not opened.

### What was written and what was not

Entries (`kb/k8s/1.38/`):
- `k8s-1.38-containerd-v1-cgroup-driver-fallback-warning` (above).
- `k8s-1.38-kubelet-limitedswap-pod-level-resources-swap-limits`: `node_requirement`, `kubelet.config.memorySwap.swapBehavior` equals `LimitedSwap`; severity low because it cannot see Pods (it fires on every LimitedSwap node, an over-approximation) and has the nested-struct `missing_facts` limit of the 1.30 swap entry.
- `k8s-1.38-kube-controller-manager-separate-taint-eviction-gate-removed` and `k8s-1.38-kube-scheduler-pod-scheduling-readiness-gate-removed`: `flag_removed` on `--feature-gates` with `value_regex`, the two removed gates whose note names a component. Severity high rests on an inference (an unknown gate is returned as an error in component-base source at v1.38.0; exit at startup is not stated).
- `k8s-1.38-kubelet-userns-subid-range-must-end-below-2-32` and `k8s-1.38-kube-apiserver-oidc-issuer-rsa-key-over-4096-rejected`: `manual`; the at-risk state (`/etc/subuid`, Pod directories, the issuer's JWKS) is outside the snapshot.

Left without entries, with reasons in each row: the kubectl WebSocket opt-out variables (client side, and a leftover variable does nothing); `metrics.k8s.io/v1alpha1` and `apidiscovery.k8s.io/v2beta1` (Go types and discovery content types, not served resource versions, so no `api_removed` entry although the release blog calls them API removals); the other removed feature gates and the DRA gates locked on (the notes do not name the carrying components); the kubelet env-file `#` rejection (file content not in the snapshot); Windows memory metrics; scheduler framework Go API changes; StrictIPCIDRValidation GA (same as slice 3d).

### Open questions for the author (slice 1.38)
38. S12: confirm that the spec is retargeted (S12 needs the release that removes the fallback, 1.39 per `CRILosingSupport`, or becomes a warning scenario at 1.38). The sneak-peek claim and the shipped code disagree; the shipped code and PR #144484 were used.
39. Removed feature gates: two entries were written because the notes name a component. For the other removed or locked gates the inventory rows are `partial` with no entry. Decide whether to write one entry per gate and component pair (a check on `--feature-gates` and on `kubelet.config.featureGates`) or leave gates as inventory-only, as slices 3d did.
40. Severity high for a leftover removed gate rests on an inference; the notes say only "remove before upgrading". Confirm or lower to medium.
41. The LimitedSwap entry fires on every LimitedSwap node. Keep it as a low-severity advisory, make it `manual`, or drop it. Pod-level `spec.resources` with memory request equal to limit is the real condition and no check kind reads both.
42. `metrics.k8s.io/v1alpha1` is called an API removal by the release blog but the changelog says "API types from `k8s.io/metrics`". Kept as `api_removed`/`no`, with no entry.
43. The kubeadm bug-fix row groups nine PRs in one row; the sweep rule "every kubeadm item has a row" is met by the grouping.

### Author review table (slice 1.38)

| Entry | Sources opened | Quote checked | Open questions |
|---|---|---|---|
| `k8s-1.38-containerd-v1-cgroup-driver-fallback-warning` | CHANGELOG-1.38 (Deprecation), CHANGELOG-1.37, `server.go` at v1.38.0, 1.38 sneak peek, 1.38 release blog, `kube_features.go` at v1.38.0 | 3 of 3 verbatim | 38; containerd-1.x-lacks-RuntimeConfig link rests on blogs and the 1.37 changelog |
| `k8s-1.38-kubelet-limitedswap-pod-level-resources-swap-limits` | CHANGELOG-1.38 (Feature), 1.38 release blog, `types.go` at v1.38.0 | 3 of 3 verbatim | 41 |
| `k8s-1.38-kube-controller-manager-separate-taint-eviction-gate-removed` | CHANGELOG-1.38 (Urgent), 1.38 release blog, `feature_gate.go` at v1.38.0 | 2 of 2 verbatim | 39, 40 |
| `k8s-1.38-kube-scheduler-pod-scheduling-readiness-gate-removed` | CHANGELOG-1.38 (Urgent), 1.38 release blog, `feature_gate.go` at v1.38.0 | 2 of 2 verbatim | 39, 40; "related components" not named |
| `k8s-1.38-kubelet-userns-subid-range-must-end-below-2-32` | CHANGELOG-1.38 (Urgent, main and alpha.2 sections) | 2 of 2 verbatim | severity high vs critical; manual |
| `k8s-1.38-kube-apiserver-oidc-issuer-rsa-key-over-4096-rejected` | CHANGELOG-1.38 (Urgent) | 2 of 2 verbatim | severity high is a curator choice; manual |

### Author review checklist (slice 1.38)
- [ ] The S12 decision above, and the spec change it needs in `docs/specs/scenarios.md` and `docs/specs/data-formats.md` 3.2 (not made by this slice).
- [ ] The two feature-gate `flag_removed` entries and open questions 39 and 40.
- [ ] The LimitedSwap entry (question 41).
- [ ] The two manual entries (userns ID range, OIDC key size).
- [ ] Inventory rows marked `partial` without `kb_id` (17 rows minus the 3 covered ones): reasons in `notes`.

## Ecosystem sweep: Flannel, CSI drivers, Longhorn, Gatekeeper, NVIDIA GPU (2026-12-19)

Phase 1 "Ecosystems" rows. Facts and decisions per project are in `kb/inventory/addons.md`. 34 source quotes in the entries below were machine-checked against the downloaded pages (whitespace normalised; HTML tables flattened to text); 0 mismatches.

### Open questions for the author (ecosystem sweep)
1. Longhorn 1.11.3 and later 1.11 patches: the install page changes from ">= v1.25" (1.11.0 to 1.11.2) to ">= v1.34" (1.11.3), then 1.12 returns to ">= v1.25". Is the 1.11.3 page a docs error? The entry follows the pages (`<1.11.3 || >=1.12.0`).
2. Longhorn 1.13: the install page says Kubernetes >= v1.34, the Best Practices page for the same release says v1.21. Which governs? The entry follows the install page.
3. Longhorn 1.4 to 1.7 state only a lower bound, so they are reported as supported on Kubernetes 1.34 and later. Longhorn 1.0 to 1.2 were not read and count as outside.
4. NVIDIA GPU Operator: only the upstream "Kubernetes" column was used; some columns on 25.10 and 26.3 show 1.33-1.35. Should a narrower platform range win? Versions before 23.6 count as outside; releases after 26.7 count as outside until read.
5. The GPU Operator containerd entries read a table of validated runtime versions, not a stated requirement, and fire on every node, not only GPU nodes (no GPU-node marker was verified). Keep, restrict with an `unless`, or drop?
6. GCE PD CSI driver: the README version table is stale (newest row v1.13.x; the repository's `stable-master` overlay tags v1.26.0), so no matrix was written. Is a row-level entry from the stale table wanted?
7. AWS EBS CSI driver and Gatekeeper publish no version table, only a support policy. Confirm no matrix entry is wanted.
8. In-tree StorageClass provisioner names (`kubernetes.io/aws-ebs`, `kubernetes.io/gce-pd`) after the in-tree removal: no source read states what happens, and no check kind matches a StorageClass by field value. UNVERIFIED; no entry.
9. Flannel `br_netfilter` entry is `manual`: no check kind tests "kernel module absent", and the sysctls are not in NodeFacts. Is a new operator for list membership wanted?
10. Flannel README says kubeadm stopped checking in 1.30; the matching `CHANGELOG-1.30.md` bullet appears twice (v1.30.0 and v1.30.0-alpha.3). The entry's trigger (1.30) uses it.

### Author review table (ecosystem sweep)

| Entry | Sources opened | Quote checked | Open questions |
|---|---|---|---|
| `addon-longhorn-kubernetes-version-compatibility` | `longhorn/website` docs source for 1.3.3, 1.4.4, 1.5.6, 1.6.5, 1.7.4, 1.8.3, 1.9.3, 1.10.6, 1.11.0, 1.11.3, 1.12.0, 1.13.0; live `longhorn.io/docs/` install pages 1.11.0 to 1.13.1; 1.13.0 best-practices page; `deploy/longhorn.yaml` at v1.3.3 and v1.12.2 | 9 of 9 verbatim | 1, 2, 3 |
| `addon-nvidia-gpu-operator-kubernetes-version-compatibility` | `platform-support.html` for 23.6.0, 23.9.0, 24.3.0, 24.6.0 to 24.6.2, 24.9.0 to 24.9.2, 25.3.0 to 25.3.4, 25.10, 26.3, 26.7 and latest; chart `operator.yaml` and `values.yaml` on main | 10 of 10 verbatim (table cells flattened) | 4 |
| `addon-nvidia-gpu-operator-containerd-1-7-minimum` | `platform-support.html` for 24.9.2, 25.3.4, 25.10, 26.3 | 4 of 4 verbatim | 5 |
| `addon-nvidia-gpu-operator-containerd-2-0-minimum` | `platform-support.html` for 26.3 and 26.7 | 3 of 3 verbatim | 5 |
| `addon-nvidia-gpu-operator-driver-container-needs-running-kernel-packages` | `install-gpu-operator-outdated-kernels.html` (latest); `gpu-driver-upgrades.html` (latest) | 2 of 2 verbatim | link to a Kubernetes upgrade is the curator's reading; preinstalled-driver case not read |
| `addon-nvidia-device-plugin-driver-and-runtime-prerequisites` | `NVIDIA/k8s-device-plugin` README on main; Kubernetes admission controllers page | 3 of 3 verbatim | which plugin release introduced the 570.86.15 floor: UNVERIFIED |
| `addon-flannel-br-netfilter-no-longer-checked-by-kubeadm` | `flannel-io/flannel` README and `Documentation/kubernetes.md` on master; `CHANGELOG-1.30.md` | 3 of 3 verbatim | 9, 10 |
| (no entry) AWS EBS CSI driver, GCE PD CSI driver | READMEs and `docs/install.md` on master; GCE `images/stable-master/image.yaml`; `CHANGELOG-1.25.md`; storage-classes docs at release-1.27 and release-1.28 | inventory quotes verbatim | 6, 7, 8 |
| (no entry) Gatekeeper | `docs/Release_Management.md`, install docs and chart `values.yaml` on master | inventory quotes verbatim | 7 |

## Author verification and freeze (kb-v1), 2026-12-22

The author reviewed the KB and accepted all 213 entries as written, including the open questions in this file (the 1.38 questions 38 to 43 and the ecosystem questions 1 to 10), which stay as recorded. Every entry now has `review.status: verified`, `verified_by: author` and `verified_on: 2026-12-22`. `verified_by` names the role, not the person, so the repository stays anonymizable for double-blind review (AGENTS.md rule 12).

The KB is frozen as git tag `kb-v1` for E1 (AGENTS.md rule 8). Later KB changes go into a new tag (`kb-v1.1`, below), never into `kb-v1`.

## kb-v1.1, 2026-12-26: kubeadm's cleanup of `--pod-infra-container-image`

Real kubeadm upgrades from 1.34 to 1.35 (S10 control; S13 control and fault runs) showed that the `kb-v1` entry for this flag reports critical on every node although kubeadm 1.35 removes the flag from `/var/lib/kubelet/kubeadm-flags.env` itself. `kb-v1.1` uses the `flag_source` param (data-formats §3.2) to separate the cases:

| Entry | Severity | When | Change |
|---|---|---|---|
| `k8s-1.35-kubelet-pod-infra-container-image-flag-removed` | critical | The flag is set outside kubeadm's assignment, or its source is unknown | Edited |
| `k8s-1.35-kubelet-pod-infra-container-image-flag-kubeadm-cleanup` | low | Every collected occurrence is in kubeadm's assignment | New |
| `k8s-1.36-kubeadm-pod-infra-container-image-cleanup-removed` | critical | As above, on a node going to 1.36, where kubeadm no longer cleans up | New |

- **Reporting.** S10 and S13 motivated this change, so their results with `kb-v1.1` are in-sample. Report them separately from the `kb-v1` results of E1.
- **Not verified:** the kubelet's startup failure with the flag was not observed in a run. The severity follows the 1.35 release note.
- **Verified:** the author verified the three entries on 2026-12-26. The KB, with `kb/VERSION`, is tagged `kb-v1.1`. `kb-v1` stays as tagged, and E1 used it.

## kb-v1.2: the kubeadm-cleanup finding becomes medium

One change: `k8s-1.35-kubelet-pod-infra-container-image-flag-kubeadm-cleanup` goes from low to medium.

- **Why.** kubeadm 1.35 removes the flag only when `kubeadm upgrade` runs on the node. A kubelet replaced without that step does not start. A public home-lab post describes this failure on a real node (the URL is in the entry's notes); it does not say whether `kubeadm upgrade node` had run.
- **Reporting.** `kb-v1` stays the version for E1 and the held-out incident study. S10 and S13 remain in-sample for this entry.
- **Verified:** the author verified the entry on 2026-12-26. The KB, with `kb/VERSION`, is tagged `kb-v1.2`. `kb-v1` and `kb-v1.1` stay as tagged.
