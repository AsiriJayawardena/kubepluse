# Upgrade-note inventory

One CSV per Kubernetes minor (`<minor>.csv`). Each row is one upgrade-relevant note, whether or not it can be checked. The inventory is the denominator for KB coverage and for Phase 3 extraction recall, so a row exists even when no entry does.

All rows are drafts (2026-12-12). The author verifies them along with the entries.

## Columns

| Column | Meaning |
|---|---|
| `minor` | Kubernetes minor in which the change takes effect, as a string (`1.24`) |
| `component` | Whose behaviour changes. Uses the KB `component` vocabulary (`docs/specs/data-formats.md` §3.1); kube-controller-manager and kube-scheduler notes use `kubernetes`, because that enum has no value for them |
| `summary` | One-line paraphrase by the curator. **Not a quote**: quotes live only in KB entries |
| `source_url` | The primary source the row was taken from (opened 2026-12-12) |
| `category` | A §3.1 `change_type` (`label_removed`, `taint_added`, `taint_removed`, `api_removed`, `field_removed`, `default_changed`, `flag_removed`, `node_requirement`, `config_value`, `behavior_changed`, `deprecation_warning`, `addon_compatibility`), or one of three inventory-only values: `feature_gate` (a gate removed, locked or renamed), `client_side` (kubectl, client-go or kubeconfig only) and `informational` (no cluster impact expected, such as metric renames or test tooling). `config_value` also covers config files that snapshots do not hold; those rows are `no` or `partial` |
| `checkable` | `yes`: a check kind detects the at-risk state from a snapshot. `partial`: some aspect is detectable, or detection needs data or a check kind we lack (reason in `notes`). `no`: not detectable from cluster state |
| `kb_id` | The KB entry that covers the row, if any. Several rows may share one entry |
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

**Not opened:** the linked GitHub PR pages, the kubernetes-dev mailing-list announcement, and github.com `blob` pages (the raw files were used instead). No row depends on them.

## Pluto cross-check (API removals)

- All seven v1.25 removals in the migration guide match Pluto (`removed-in: v1.25.0`, same replacements; PodSecurityPolicy has none).
- **In the changelog but not in Pluto:** `node.k8s.io/v1alpha1` RuntimeClass, no longer served in 1.24 (CHANGELOG-1.24 Deprecation, PR #103061). It has an entry.
- **In Pluto but not in the 1.24.0 notes as an API removal:** `audit.k8s.io/v1alpha1` and `v1beta1` (`Policy`, `Event` and their lists), `removed-in: v1.24.0`. CHANGELOG-1.24 says only that the v1alpha1 and v1beta1 audit log versions were removed from `--audit-log-version` and `--audit-webhook-version`. These are file and wire formats, not served REST APIs, so there is no `api_removed` entry.
- **Deprecation timing:** Pluto marks `flowcontrol.apiserver.k8s.io/v1beta1` and `v1beta2` as `deprecated-in: v1.24.0`, and v1beta1 as `removed-in: v1.29.0`. The 1.24.0 notes contain no flowcontrol deprecation. The 1.25 removals blog lists flowcontrol v1beta1 among the removals planned for 1.26. Resolve this in the 1.26 sweep.

## Open questions for the author

1. **Manual entries and fixtures.** The §3.3 schema requires `fixtures` on every entry, but `manual` never fires. The three manual entries ship fixtures whose positive and negative both expect `findings: []`. Should the schema make `fixtures` optional for `manual`?
2. **Deprecations through removal check kinds.** Deprecations use `field_removed`, `flag_removed`, `api_removed` or `config_value` as matchers, with `change_type: deprecation_warning` and severity `low`. Is that the intended pattern?
3. **CSIStorageCapacity v1beta1** (deprecated in 1.24, removal in 1.27) has no 1.24 entry yet; see its row.
4. **Selector, path and predicate limits** for graph-engineer:
   - `nodes_gaining_taint` cannot require an existing taint (the kubeadm 1.24.1 narrowing).
   - Dot paths cannot address annotation keys that contain dots.
   - The `config_value` path `data.config.conf|yaml.mode` has a dotted data key.
   - A predicate `value` of `"false"` must match a YAML boolean.
   - `field_removed` takes one path, so inline pod volumes are not covered.
5. **Finding object for `flag_removed`.** The fixtures expect the Node.
6. **Event and EndpointSlice removals in 1.25 are withheld.** The fixture loader drops these kinds, as §1 requires, so a positive fixture cannot fire, and the fixture form has no way to carry `--from-manifests` input or `helm-releases`. Both rows are `partial` with no `kb_id`. To add the entries, the fixture form (§1) needs an optional manifests directory or `helm-releases.yaml`.
7. **`kube-scheduler` and `kube-controller-manager` have no value in the §3.1 `component` enum**, so their entries use `kubernetes` and ids of the form `k8s-<minor>-kubernetes-kube-controller-manager-…`.
