# KubePulse

**Predicts, detects and helps to fix failures that changes cause in Kubernetes clusters.**

KubePulse is a plugin that you install in a cluster with Helm. It warns about known changes in a Kubernetes upgrade that would break something in your cluster, watches the upgrade while it runs, names the likely cause when an app fails, and can carry out a fix after a person has approved it. The optional AI can run inside the cluster, so no cluster data has to leave it.

> **Status:** research prototype, not for production. No version is published yet, so install it [from source](#from-source-on-a-local-test-cluster). See [Releases](#releases).

![The cluster map shows every app and its pods. One pod of the app s14-web is failing, and a message offers to open the incident.](docs/images/cluster-map.png)

[What it does](#what-it-does) · [The dashboard](#the-dashboard) · [Safety](#safety) · [Install](#install) · [Use the AI](#use-the-ai-and-approved-fixes) · [How it works](#how-it-works) · [How well it works](#how-well-it-works) · [Releases](#releases) · [Development](#development) · [Terms](#abbreviations-and-terms)

## What it does

| When | What KubePulse does |
|---|---|
| **Before an upgrade** | Compares the cluster with a knowledge base of 215 documented changes and lists what would break: the object, the field, the severity and the official source. It covers removed labels, APIs, fields and start options, new taints, changed defaults, node requirements, add-on versions, and anything that would block emptying a node |
| **During an upgrade** | Compares upgraded nodes with the others, lines problems up with the upgrade's steps, and recommends to continue, to pause or to investigate |
| **When an app or node fails** | Records every configuration change (what, when, with which tool), groups the signs of one failure into an incident, and names the likely cause with fixed rules |
| **To repair it** (optional) | Works out the possible changes. A language model picks one and explains it, a person approves it, and KubePulse makes the change, watches the app, and puts the old values back unless the change is confirmed to work |

**Why it exists.** In March 2023, an upgrade from Kubernetes 1.23 to 1.24 removed a node label that Reddit's network setup relied on. Networking failed in the whole cluster for 314 minutes. Scanners for removed APIs don't look for that kind of problem. KubePulse does, and [scenario S1](scenarios/S1-reddit-rr) replays the outage.

## The dashboard

The picture at the top and the one under [Use the AI](#use-the-ai-and-approved-fixes) come from a real test cluster. The pictures here show the built-in demo with made-up data. To open it yourself, without a cluster, run `cd ui && pnpm install && pnpm dev:mock`.

### The cluster map

The map shows every node, app, pod and service, and what is happening to them right now: pods that start or fail, nodes that are being emptied or upgraded, and anything that would hold up an upgrade. It refreshes every 5 seconds while it is open. For an artificial cluster of 5,000 nodes and 150,000 pods, KubePulse needed about 3 seconds to build it; it was not yet used on a real cluster of that size. Click a part to see its state, its incident and what it is connected to.

**It changes its level of detail with the size of the cluster,** so it stays readable. Parts that need attention always come first.

| Size of the cluster | What the map draws |
|---|---|
| Up to 60 nodes and 1,500 pods | Every pod |
| Up to 500 nodes | One square per node, grouped by zone and node pool. Click a node to see its pods |
| Larger | One box per zone and node pool with its counts. Click a box to see its nodes |

<table>
<tr>
<td width="50%" valign="top"><a href="docs/images/map-upgrade.png"><img src="docs/images/map-upgrade.png" alt="An upgrade with problems: A failing service, and a disruption budget that stops a node from being emptied"></a><br><b>An upgrade with problems.</b> A failing service, and a disruption budget that stops a node from being emptied</td>
<td width="50%" valign="top"><a href="docs/images/map-240-nodes.png"><img src="docs/images/map-240-nodes.png" alt="240 nodes: One square per node; 96 nodes are already upgraded"></a><br><b>240 nodes.</b> One square per node; 96 nodes are already upgraded</td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/images/map-1200-nodes.png"><img src="docs/images/map-1200-nodes.png" alt="1,200 nodes: One box per zone and node pool, and a list of what needs attention"></a><br><b>1,200 nodes.</b> One box per zone and node pool, and a list of what needs attention</td>
<td width="50%" valign="top"><a href="docs/images/light-theme.png"><img src="docs/images/light-theme.png" alt="Light theme: Every page has a dark and a light theme"></a><br><b>Light theme.</b> Every page has a dark and a light theme</td>
</tr>
</table>

### Monitor

<table>
<tr>
<td width="50%" valign="top"><a href="docs/images/overview.png"><img src="docs/images/overview.png" alt="Overview: Health, findings, incidents and the running upgrade at a glance"></a><br><b>Overview.</b> Health, findings, incidents and the running upgrade at a glance</td>
<td width="50%" valign="top"><a href="docs/images/nodes.png"><img src="docs/images/nodes.png" alt="Nodes: Version, agent, connection tests and detections of every node"></a><br><b>Nodes.</b> Version, agent, connection tests and detections of every node</td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/images/node-detail.png"><img src="docs/images/node-detail.png" alt="One node: Its state, open incidents and facts"></a><br><b>One node.</b> Its state, open incidents and facts</td>
<td width="50%" valign="top"><a href="docs/images/node-metrics.png"><img src="docs/images/node-metrics.png" alt="One node: measurements: Connection tests, processor and memory, with detections marked"></a><br><b>One node: measurements.</b> Connection tests, processor and memory, with detections marked</td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/images/detections.png"><img src="docs/images/detections.png" alt="Detections: Unusual behaviour, which detector found it, and why"></a><br><b>Detections.</b> Unusual behaviour, which detector found it, and why</td>
<td width="50%" valign="top"><a href="docs/images/timeline.png"><img src="docs/images/timeline.png" alt="Timeline: Changes, warnings, findings, incidents and upgrade steps in order"></a><br><b>Timeline.</b> Changes, warnings, findings, incidents and upgrade steps in order</td>
</tr>
</table>

### Before and during an upgrade

<table>
<tr>
<td width="50%" valign="top"><a href="docs/images/readiness.png"><img src="docs/images/readiness.png" alt="Upgrade readiness: Choose a version and see what would break"></a><br><b>Upgrade readiness.</b> Choose a version and see what would break</td>
<td width="50%" valign="top"><a href="docs/images/findings.png"><img src="docs/images/findings.png" alt="Findings: Everything the check found, with similar ones grouped"></a><br><b>Findings.</b> Everything the check found, with similar ones grouped</td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/images/finding-detail.png"><img src="docs/images/finding-detail.png" alt="One finding: What to do, the evidence, and the quoted official source"></a><br><b>One finding.</b> What to do, the evidence, and the quoted official source</td>
<td width="50%" valign="top"><a href="docs/images/rollouts.png"><img src="docs/images/rollouts.png" alt="Rollouts: The upgrade that is running now, and earlier ones"></a><br><b>Rollouts.</b> The upgrade that is running now, and earlier ones</td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/images/rollout-monitor.png"><img src="docs/images/rollout-monitor.png" alt="One rollout: The recommendation with its reasons, and each step per node"></a><br><b>One rollout.</b> The recommendation with its reasons, and each step per node</td>
<td width="50%" valign="top"><a href="docs/images/rollout-charts.png"><img src="docs/images/rollout-charts.png" alt="One rollout: comparison: Upgraded nodes against the others, and the risk over time"></a><br><b>One rollout: comparison.</b> Upgraded nodes against the others, and the risk over time</td>
</tr>
</table>

### When something fails

<table>
<tr>
<td width="50%" valign="top"><a href="docs/images/incidents.png"><img src="docs/images/incidents.png" alt="Incidents: One entry per failure, with its likely cause"></a><br><b>Incidents.</b> One entry per failure, with its likely cause</td>
<td width="50%" valign="top"><a href="docs/images/incident-detail.png"><img src="docs/images/incident-detail.png" alt="One incident: The cause, and the change that probably triggered it"></a><br><b>One incident.</b> The cause, and the change that probably triggered it</td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/images/incident-ai.png"><img src="docs/images/incident-ai.png" alt="Explain with AI: An explanation with its evidence, and checked suggestions"></a><br><b>Explain with AI.</b> An explanation with its evidence, and checked suggestions (here from a stand-in, not a real model)</td>
<td width="50%" valign="top"><a href="docs/images/fix-approve.png"><img src="docs/images/fix-approve.png" alt="Approve a fix: The exact change, what counts as working, and the alternatives"></a><br><b>Approve a fix.</b> The exact change, what counts as working, and the alternatives</td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/images/fix-undone.png"><img src="docs/images/fix-undone.png" alt="A fix that was undone: The change did not work, so the old values are back"></a><br><b>A fix that was undone.</b> The change did not work, so the old values are back</td>
<td width="50%" valign="top"><a href="docs/images/fixes.png"><img src="docs/images/fixes.png" alt="Fixes: What waits for a person, and what happened before"></a><br><b>Fixes.</b> What waits for a person, and what happened before</td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/images/workloads.png"><img src="docs/images/workloads.png" alt="Workloads: Every app with its pods, restarts and open problems"></a><br><b>Workloads.</b> Every app with its pods, restarts and open problems</td>
<td width="50%" valign="top"><a href="docs/images/workload-detail.png"><img src="docs/images/workload-detail.png" alt="One app: Pods, conditions, incidents and recent changes"></a><br><b>One app.</b> Pods, conditions, incidents and recent changes</td>
</tr>
</table>

### System

<table>
<tr>
<td width="50%" valign="top"><a href="docs/images/settings.png"><img src="docs/images/settings.png" alt="Settings: KubePulse's own health and its settings"></a><br><b>Settings.</b> KubePulse's own health and its settings</td>
<td width="50%" valign="top"><a href="docs/images/audit.png"><img src="docs/images/audit.png" alt="Audit log: Every question to the AI and every action of a person"></a><br><b>Audit log.</b> Every question to the AI and every action of a person (example entries)</td>
</tr>
</table>

It also works on a phone: tables turn into cards, and the map becomes a list.

<img src="docs/images/phone.png" alt="The list of incidents on a phone" width="260">

## Safety

- **Nothing is changed without a person's approval of that exact change.** Approved fixes are off by default, and while they are off, nothing that KubePulse installs can write to an app.
- **It never reads Secrets.** The only exception is optional: reading which objects a Helm release contains.
- **The AI has no access to the cluster.** It gets a prepared text and answers it. Sensitive values are masked first, and every question and answer is kept in an audit log.
- **The dashboard has no sign-in by default.** Keep it behind a port-forward, or [turn on the sign-in](#use-the-ai-and-approved-fixes) before you share it.

## Install

You need Kubernetes 1.23 or newer and Helm 3. Approved fixes need Kubernetes 1.30 or newer.

### From a release

No release is published yet. Once there is one, download `kubepulse-<version>.tgz` from the [releases page](../../releases) and run:

```bash
helm install kubepulse ./kubepulse-<version>.tgz --namespace default
kubectl -n kubepulse-system port-forward svc/kubepulse-core 18080:8080
```

Then open <http://localhost:18080>. KubePulse creates its own namespaces, `kubepulse-system` and `kubepulse-agent`; `default` only holds Helm's record of the installation. To remove everything, run `helm uninstall kubepulse --namespace default`.

### From source, on a local test cluster

You need Docker, `make`, `kubectl` and Python 3. `make doctor` checks them.

```bash
make tools                                    # pinned helm, kind and kubeconform in bin/
make testbed-up PROFILE=default               # a kind cluster with three nodes
make images CONTEXT=kind-kubepulse-default    # build the images and load them into the cluster
make install CONTEXT=kind-kubepulse-default DASHBOARD_TOKEN=1
kubectl --context kind-kubepulse-default -n kubepulse-system port-forward svc/kubepulse-core 18080:8080
```

Open <http://localhost:18080> and sign in with the token; `make install` prints the command that shows it. [`docs/manual-verification.md`](docs/manual-verification.md) is a guided tour with the results you should see.

### Without a cluster

The upgrade check also runs on a stored copy of a cluster (needs [uv](https://docs.astral.sh/uv/)):

```bash
make snapshot PROFILE=default OUT=my-snapshot
cd core && uv run kubepulse analyze --snapshot ../my-snapshot --target 1.35 --format md
```

## Use the AI and approved fixes

Both are off by default, and each can be used without the other.

![The approval page shows the object, the exact change, what counts as working, what happens if it does not work, and why the model picked this change.](docs/images/approve-a-fix.png)

**1. Turn on the sign-in.** Approved fixes require it.

```bash
kubectl -n kubepulse-system create secret generic kubepulse-dashboard-token --from-literal=token="$(openssl rand -hex 32)"
```

**2. Choose what to turn on** in a file, for example `my-values.yaml`:

```yaml
dashboard:
  auth: {mode: token, tokenSecret: kubepulse-dashboard-token}
remediation:
  localModel:             # the AI inside the cluster
    enabled: true
    preset: large         # Qwen2.5 7B: about 5.5 GiB of memory and a 10 GiB volume, no graphics card
    timeoutSeconds: 900
  fix:                    # carry out fixes that a person approved
    enabled: true
    namespaces: [shop]    # only apps in these existing namespaces may be changed
```

**3. Apply it:** `helm upgrade kubepulse <chart> --namespace default -f my-values.yaml`, where `<chart>` is the downloaded file, or `charts/kubepulse` in this repository. When you installed from source on kind, add `-f charts/kubepulse/ci/kind-values.yaml` before your own file.

To use a hosted model or your own server instead, set `remediation.provider` to any OpenAI-compatible address. The [chart's README](charts/kubepulse/README.md) explains every option.

## How it works

![KubePulse architecture](docs/diagrams/architecture.drawio.svg)

| Part | What it does | Built with |
|---|---|---|
| **Core** | Keeps an up-to-date picture of the cluster, runs the upgrade check, the detectors and the incident rules, and serves the dashboard | Python 3.12, FastAPI, SQLite or Postgres |
| **Node agent and canary** | Test the connections between nodes and report node facts, also when the pod network fails | Go, OpenTelemetry Collector |
| **Dashboard** | Overview, map, upgrade readiness, rollouts, incidents, fixes, timeline and more, with live updates | React, TypeScript, IBM Carbon |
| **Metrics store** | Bundled, or your existing Prometheus | VictoriaMetrics, kube-state-metrics |
| **AI** (optional) | Picks and explains fixes | llama.cpp with Qwen2.5, or any OpenAI-compatible service |
| **Fixer** (optional) | The only part that can change an app; makes one approved change at a time and can undo it | Python, its own narrow permissions |

The [knowledge base](kb) is a folder of YAML files. Each entry describes one change, quotes its official source, and comes with an example that must trigger it and one that must not.

## How well it works

The plans for these tests were [fixed before the runs](experiments/PREREG.md), and all tables are in [`results/summary`](results/summary). Tests that were added later are marked there.

| Question | Result |
|---|---|
| Does the upgrade check find known risks? | Every planted one, in at most 0.25 seconds per test cluster. On real upgrades it also raised 9 false alarms |
| Would it have prevented past outages? | None of 11 public outages that were rebuilt as a test. For 7 of them, only the entry in the knowledge base was missing |
| Does it notice a failing upgrade or app? | In all 15 runs with a planted fault, but only after the damage had begun. The fixed limits raised no false alarm in 125 healthy hours |
| Can a small AI (7B) write the fix itself? | With evidence from KubePulse it solved 5 of 12 upgrade problems, without it none. About half of its fixes that passed all checks did not repair the problem |
| Can it pick a fix from KubePulse's list? | It solved 7 of 12. So does a fixed order without any AI |
| Are wrong fixes undone? | All 15 that were planted, exactly |

These are small tests on local and virtual test clusters. KubePulse was never run on Amazon EKS, Google GKE or Azure AKS.

<details>
<summary><b>The 14 scenarios and how they ended</b></summary>

Each scenario injects a fault, or makes a harmless change as a control, and checks KubePulse against ground truth written before the run.
- **Tier 1** runs on kind and reproduces the state change an upgrade causes.
- **Tier 2** runs real kubeadm upgrades on Azure VMs.

| ID | Scenario | Tier | Caught by | Result |
|---|---|---|---|---|
| S1 | Reddit replay: route reflectors selected by a removed node label | 1 | pre-change | pass |
| S2 | Removed API versions in applied objects and manifests | 1 | pre-change | pass |
| S3 | Admission webhook fails closed while its backend is down | 1 | pre-change | pass |
| S4 | CNI MTU mismatch on some nodes | 1 | runtime (cohort) | pass |
| S5 | CoreDNS misconfiguration | 1 | runtime (baseline), incident | detected, but not aligned with the rollout step as required |
| S6 | PodDisruptionBudget blocks a node drain | 1 | pre-change | pass |
| S7 | Memory pressure and OOM kills | 1 | runtime (baseline), incident | pass |
| S8 | Bad application rollout, not blamed on an upgrade | 1 | incident | pass |
| S9 | Removed kubelet flag, real 1.33 → 1.34 upgrade | 2 | pre-change | pass: the worker went NotReady after the upgrade, as predicted |
| S10 | Clean 1.34 → 1.35 upgrade (false-positive control) | 2 | nothing expected | no impact, but one false positive per node (a flag kubeadm removes itself during the upgrade) |
| S11 | Control-plane taint added in 1.24 | 1 | pre-change | pass |
| S13 | cgroup v1 node, real 1.34 → 1.35 upgrade | 2 | pre-change | pass: kubelet 1.35 refused to start on cgroup v1 and the node went NotReady, as predicted (in a default upgrade, kubeadm's own check stops it first) |
| S14 | Bad image: a missing tag, and an image that crashes at start | 1 | incident | pass |
| S15 | Node outage: a worker stops | 1 | runtime (heartbeat), incident | pass |

The scenario definitions are in [`docs/specs/scenarios.md`](docs/specs/scenarios.md). The full results table, with impact and detection times, is generated into `paper/tables/scenario-runs.tex` from the run directories.

</details>

## Releases

**No version is published yet.** The first one will be 0.1.0. [`CHANGELOG.md`](CHANGELOG.md) lists what it contains and its known limits.

Each release on the [releases page](../../releases) will contain:

| File | Content |
|---|---|
| `kubepulse-<version>.tgz` | The Helm chart. It names the three KubePulse images by their exact checksum |
| `kubepulse-crds-<version>.yaml` | KubePulse's own object types. Apply this file before every upgrade of KubePulse, because Helm doesn't update them |
| `IMAGES.txt`, `SHA256SUMS` | The image names, and checksums of all files |

**To make a release** (maintainers):

1. Give the version's heading in `CHANGELOG.md` a date, commit, and wait until the checks on GitHub have passed.
2. Push a tag: `git tag v0.1.0 && git push origin v0.1.0`.
3. GitHub builds everything and creates a **draft** that only maintainers can see. Read it, make the three image packages public, then press "Publish release".

`bash hack/release.sh 0.1.0` builds the same files locally without publishing anything. Publishing is refused until the placeholder name `kubepulse.example.io` in KubePulse's object types has been replaced.

## Development

| Path | Contents |
|---|---|
| `core/` | Core service and the `kubepulse` command line (Python) |
| `agent/` | Node agent and canary (Go) |
| `ui/` | Dashboard (React, TypeScript) |
| `charts/kubepulse/` | Helm chart |
| `kb/` | Knowledge base with its examples |
| `testbed/`, `scenarios/` | Test clusters and the 14 scenarios |
| `experiments/`, `results/summary/`, `paper/` | Experiments, their tables, and the paper |
| `docs/` | [Design](docs/design.md), [specifications](docs/specs), [decisions](docs/adr) and [roadmap](docs/roadmap.md) |

- `make test` runs all tests and checks; `make help` lists every command.
- `make scenario S=S1-reddit-rr` runs one scenario on a test cluster. Add `ARGS=--control` for its harmless twin.
- Coding agents start with [`AGENTS.md`](AGENTS.md).
- The architecture picture is generated. Change `architecture()` in `paper/diagrams/tools/system.py`, then run `python paper/diagrams/tools/build.py --pdf`.

## Abbreviations and terms

<details>
<summary><b>Show all terms</b></summary>

| Abbreviation | Stands for | Here |
|---|---|---|
| API | Application programming interface | Usually the Kubernetes API, served by the API server |
| BGP | Border Gateway Protocol | How Calico tells nodes the routes to each other's pods |
| CNI | Container Network Interface | The plugin that gives pods their network, such as Calico |
| CR, CRD | Custom resource, custom resource definition | An object type added to Kubernetes, and its definition |
| DNS | Domain Name System | Turns names into addresses; CoreDNS serves it in a cluster |
| KB | Knowledge base | KubePulse's list of documented version changes |
| LLM | Large language model | Suggests fixes and explains incidents, on request |
| MTU | Maximum transmission unit | The largest packet a network link carries |
| OOM | Out of memory | A container is killed for using more memory than its limit |
| PDB | PodDisruptionBudget | Limits how many pods of an application may be evicted at once |
| PR | Pull request | One way a suggested fix is delivered |
| PVC | PersistentVolumeClaim | A request for storage that outlives a pod |
| REST, SSE | Representational State Transfer, Server-Sent Events | How the dashboard reads data and receives live updates |
| RQ | Research question | RQ1 to RQ4 in [`docs/design.md`](docs/design.md) |

| Kubernetes term | Meaning |
|---|---|
| Node, pod | A machine of the cluster; one or more containers that run together on it |
| Control plane | The components that manage the cluster, such as the API server |
| kubelet, kubeadm | The process that runs the pods of a node; a tool that installs and upgrades clusters |
| DaemonSet | Runs one copy of a pod on every node |
| Label, selector | A tag on an object; a rule that picks objects by label |
| Taint, toleration | A mark that keeps pods off a node; a pod's exemption from it |
| Cordon, drain | Stop new pods on a node; evict the pods it runs. Both come before a node's upgrade |
| Admission webhook | A service the API server asks before it accepts an object |
| Route reflector | A node that passes BGP routes on to the other nodes |

| KubePulse term | Meaning |
|---|---|
| Snapshot | A stored copy of the cluster's objects and node facts, the analyzer's only input |
| Context graph | The objects of a snapshot and the links between them |
| Finding | An object that an upgrade would affect, with the evidence and a severity |
| Canary | A small pod on every node that tests the pod network |
| Cohort | The nodes already upgraded, or those not yet upgraded |
| Baseline, step, cohort mode | Compare a node with fixed rules and its own history; the cluster before and after a rollout step; upgraded nodes with the rest |
| Change journal | The record of what changed on an object, when, and which tool did it |
| Incident | Everything known about one failure, with its likely cause |
| Control and data channel | The agent's reports to the API server over the node network; the metrics sent to the metrics store |
</details>

## License

[Apache License 2.0](LICENSE)
