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
