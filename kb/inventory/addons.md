# Add-on inventory

What was checked for each add-on project, and which got a KB entry. Opened 2026-12-12; every row is a draft. Only the project's own compatibility, support or requirements page counted as a source (rule: encode only rows a page states). Entries live in `kb/addons/<component>/`.

"Entry" means a `component_version` matrix unless stated. Rows of an entry are stated in that entry's `notes`; this table does not repeat them.

| Component | Pages opened | Result | KB entry or reason for none |
|---|---|---|---|
| calico | `docs.tigera.io` requirements pages for Calico v3.20 to v3.25 (`/archive/vX.Y/...`) and 3.26 to 3.33 (`/calico/X.Y/...`), all under `getting-started/kubernetes/requirements`; the manifests `calico.yaml` at v3.25.0 and v3.28.0 for `detect` | Per-minor "tested against" lists, 1.19 to 1.37. Rows 1.23 to 1.37 written | `addon-calico-kubernetes-version-compatibility`; `addon-calico-kernel-minimum` (kernel 5.10 for Calico 3.29+) |
| cilium | `docs.cilium.io` Kubernetes Compatibility pages for v1.11 to v1.20 and stable; System Requirements for v1.18 to v1.20; chart files at tags v1.15.0 and v1.19.0 for `detect` | Per-minor e2e-tested Kubernetes lists. Rows 1.23 to 1.36 written; none for 1.37 | `addon-cilium-kubernetes-version-compatibility`; `addon-cilium-kernel-minimum` (kernel 5.10 for Cilium 1.18+) |
| coredns | `cmd/kubeadm/app/constants/constants.go` at tags v1.23.0 to v1.36.0 (see below); no CoreDNS-side compatibility page was found or looked for beyond that | The files state the CoreDNS version kubeadm installs per Kubernetes minor. They do not state a supported range | none: a default shipped version is not a support range. Writing the shipped version as `supported` would flag every other CoreDNS version, including newer ones that work |
| ingress-nginx | `README.md` on main of `kubernetes/ingress-nginx` ("Supported Versions table" and the retirement notice); `deploy/static/provider/cloud/deploy.yaml` at controller-v1.11.2 and controller-v1.12.0 for `detect` | Per-release E2E-tested lists, v1.3.1 to v1.15.1 (1.20 to 1.35). Rows 1.23 to 1.35 written. The project is retired (best-effort until March 2026) | `addon-ingress-nginx-kubernetes-version-compatibility` |
| metrics-server | `README.md` on master of `kubernetes-sigs/metrics-server` ("Compatibility Matrix"); `charts/metrics-server` files and `components.yaml` at v0.7.1 and latest for `detect` | Matrix of minimum Kubernetes per release (mostly open-ended "1.25+"). Rows 1.23 to 1.37 written | `addon-metrics-server-kubernetes-version-compatibility` |
| kyverno | `kyverno.io/docs/installation` and `/docs/releases`; `release-1-16-0`, `release-1-17-0`, `release-1-18-0`, `release-1-19-0` `.kyverno.io` pages (installation and releases); chart files at branches release-1.12 and main for `detect`. The `release-1-8-0` to `release-1-15-0` hosts did not resolve | Compatibility tables for Kyverno 1.12 to 1.16; 1.17, 1.19 and 1.20 each have a single supported range on a releases page; Kyverno 1.18 has no stated range in any page opened | `addon-kyverno-kubernetes-version-compatibility`, rows 1.26 to 1.31 only. Rows for 1.32 and later would need Kyverno 1.18's range |
| gatekeeper | `open-policy-agent.github.io/gatekeeper/website/docs/install/` (page shows version v3.24.x) and `README.md` on master of `open-policy-agent/gatekeeper` | The install page says the minimum supported Kubernetes version is aligned with the Kubernetes Supported Versions policy and that Gatekeeper needs resources from v1.16. No table of Gatekeeper versions against Kubernetes minors | none: no per-version compatibility table |
| longhorn | `longhorn.io/docs/latest/deploy/install/`, `/docs/1.12.0/deploy/install/`, `/docs/1.13.0/deploy/install/`, `/docs/1.11.0/deploy/install/` and `/docs/latest/best-practices/`. The `/docs/<X.Y.0>/deploy/install/` paths for 1.3.0 to 1.10.0 returned 404 | Only a minimum Kubernetes per Longhorn release: 1.12.0 says "Longhorn requires Kubernetes >= v1.25."; 1.13.0 and latest say "Longhorn requires Kubernetes >= v1.34."; the best-practices page for 1.13.0 says the minimum is v1.21. The two pages for 1.13.0 disagree. A pure minimum cannot flag an upgrade of Kubernetes. The 1.11.0 page was opened but its statement was not located | none: minimum-only, internally inconsistent for 1.13.0, and older docs were not reachable. Reopen if the author wants a "Longhorn newer than the cluster" entry |
| rook-ceph | `Documentation/Getting-Started/Prerequisites/prerequisites.md` on branches release-1.9 to release-1.21 and master of `rook/rook`; `deploy/examples/operator.yaml` on release-1.12, 1.14 and 1.21 for `detect` | Two-sided ranges for Rook 1.12 to 1.21 (1.22 to 1.37). Rook 1.9 to 1.11 state only a lower bound. Rows 1.23 to 1.37 written | `addon-rook-ceph-kubernetes-version-compatibility` |
| aws-ebs-csi-driver | `README.md` on master of `kubernetes-sigs/aws-ebs-csi-driver` | The "Compatibility" section says the driver "is compatible with all Kubernetes versions supported by the Kubernetes project and/or Amazon EKS (including extended support versions)". No version table | none: no per-version compatibility table |
| gcp-pd-csi-driver | `README.md` on master of `kubernetes-sigs/gcp-compute-persistent-disk-csi-driver` | The only version table is "Kubernetes Version Recommendations" (HEAD, 1.34, 1.29, 1.28, 1.27 mapped to driver v1.13.x, v1.12.x, v1.10.x). It is a recommendation for a few minors, not a support range, and its newest driver (v1.13.x) is behind the "Latest stable image" line in the same file (v1.20.0) | none: recommendations, sparse and stale, are not a compatibility table |
| nvidia-gpu-operator | `docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/platform-support.html` only | The page lists, for the current operator release, the Kubernetes range per operating system and platform (for example 1.33 to 1.37 on several platforms). It is a per-platform table of the latest release; no page for older operator releases was opened | none: the table is per OS and platform, and only the latest release was read. Reopen with the archived per-release pages if the author wants it |

## CoreDNS versions installed by kubeadm (facts, no entry)

From `https://raw.githubusercontent.com/kubernetes/kubernetes/vX.Y.0/cmd/kubeadm/app/constants/constants.go`, constant `CoreDNSVersion`, opened 2026-12-12 at each tag.

| Kubernetes | CoreDNS |
|---|---|
| 1.23, 1.24 | v1.8.6 |
| 1.25, 1.26 | v1.9.3 |
| 1.27, 1.28 | v1.10.1 |
| 1.29, 1.30, 1.31 | v1.11.1 |
| 1.32 | v1.11.3 |
| 1.33 | v1.12.0 |
| 1.34 | v1.12.1 |
| 1.35 | v1.13.1 |
| 1.36 | v1.14.2 |

Tags v1.37.0 and later were not read. These are the tag-time values; patch releases of a minor may change them (not checked).

## Notes for the author

- The two ecosystem `node_requirement` entries (`addon-cilium-kernel-minimum`, `addon-calico-kernel-minimum`) cannot see which CNI is installed, so they fire on any node with kernel below 5.10 once the target minor is reached. Their `notes` give the reasoning and the false-positive cases.
- Calico, Cilium, ingress-nginx, metrics-server and Kyverno entries use `target_at_least_version` with the lowest minor that has a row; a target below that minor does not trigger the entry.
- Not read for any project: release notes of individual add-on releases (this sweep used compatibility and requirements pages only).
