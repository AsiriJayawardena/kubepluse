# Search log

Every literature and incident search, with its date, source, number of results and what came of it. The procedure is the `related-work-check` skill. Newest section first.

## 2027-01-02: related work for the paper (upgrade checks, and repairs by a language model)

**Who searched.** An AI assistant (Claude), before the novelty sentence of the paper was drafted. The author decides what the paper claims.

**How.** OpenAlex (title and abstract, from 2017; it indexes IEEE, ACM, USENIX and Springer papers), arXiv, the GitHub repository search, the CNCF landscape file, and one web search engine, also limited to usenix.org. Of the papers, title and abstract were read, not the full text. Of the tools, the README or the official documentation was read on the same day; none was run for this search (two were run afterwards: PREREG E1, amendment of 2027-01-02).

**Limits.** Google Scholar and the search pages of IEEE Xplore and the ACM Digital Library were not used. Queries were in English. The pages of Chkk and Komodor were fetched and not evaluated; Plural's upgrade agent and Red Hat's planned AI risk summary were seen only in the search engine's own summary. Many of the tools are a few months old, so the picture can change before submission: search again then.

| # | Source | Query | Results |
|---|---|---|---|
| 1 | OpenAlex | Kubernetes upgrade | 136 |
| 2 | OpenAlex | Kubernetes API deprecation | 6 |
| 3 | OpenAlex | Kubernetes version compatibility breaking changes | 2 |
| 4 | OpenAlex | software upgrade failures distributed systems | 53 |
| 5 | OpenAlex | configuration dependency cloud systems | 563 |
| 6 | OpenAlex | safe deployment cloud anomaly rollout | 1 |
| 7 | OpenAlex | bad software change detection online service | 3 |
| 8 | OpenAlex | canary analysis automated | 99 |
| 9 | OpenAlex | Kubernetes large language model remediation | 36 |
| 10 | OpenAlex | Kubernetes large language model repair | 19 |
| 11 | OpenAlex | LLM agents cloud incident mitigation | 19 |
| 12 | OpenAlex | language model Kubernetes troubleshooting | 15 |
| 13 | OpenAlex | small language models incident on-premises | 5 |
| 14 | OpenAlex | Kubernetes knowledge base retrieval augmented | 29 |
| 15 | OpenAlex | rollback LLM agent actions cloud | 11 |
| 16 | OpenAlex | Kubernetes root cause analysis | 120 |
| 17 | arXiv | all:Kubernetes AND all:upgrade | 9 |
| 18 | arXiv | all:Kubernetes AND (all:remediation OR all:repair) AND (all:LLM OR abs:"language model") | 15 |
| 19 | arXiv | all:Kubernetes AND all:misconfiguration | 16 |
| 20 | arXiv | (all:rollback OR all:undo) AND all:LLM AND (all:cloud OR all:Kubernetes) AND all:agent | 1 |
| 21 | arXiv | all:"small language model" AND (all:Kubernetes OR all:AIOps OR all:incident) | 10 |
| 22 | OpenAlex | Kubernetes node label selector change impact | 0 |
| 23 | OpenAlex | Kubernetes configuration graph analysis | 31 |
| 24 | OpenAlex | Kubernetes configuration defects static analysis | 2 |
| 25 | OpenAlex | counterfactual configuration change impact cloud | 2 |
| 26 | OpenAlex | change impact analysis infrastructure configuration outage | 18 |
| 27 | OpenAlex | Kubernetes pod disruption budget drain | 1 |
| 28 | OpenAlex | Kubernetes operator correctness testing | 14 |
| 29 | OpenAlex | upgrade compatibility checker microservices | 0 |
| 30 | OpenAlex | rolling upgrade anomaly detection cloud operations | 3 |
| 31 | OpenAlex | what-if analysis Kubernetes cluster | 31 |
| 32 | arXiv | abs:"Kubernetes" AND abs:"upgrade" | 8 |
| 33 | arXiv | abs:"rolling upgrade" AND abs:anomaly | 0 |
| 34 | arXiv | abs:Kubernetes AND (abs:counterfactual OR abs:"what-if" OR abs:simulat*) | 35 |
| 35 | arXiv | abs:"configuration change" AND abs:outage | 1 |
| 36 | arXiv | abs:Kubernetes AND abs:"on-premise" AND abs:"language model" | 2 |
| 37 | arXiv | abs:Kubernetes AND abs:"root cause" AND abs:"evidence" | 4 |

GitHub (repositories): "kubernetes upgrade check" in name or description 32; "kubernetes upgrade risk" in name or description 15; topic `kubernetes-upgrade` 21; "kubernetes ai remediation", more than 30 stars, 4; "kubernetes upgrade readiness", more than 20 stars, 722, mostly lists. A sixth query failed because of the rate limit. CNCF landscape: every entry whose description has the word "upgrade"; one is an upgrade checker (Shoalcheck).

Web: (1) Kubernetes upgrade risk assessment tool pre-upgrade checks AI remediation platform Chkk Komodor 2026; (2) Kubernetes AI SRE agent automated remediation human approval automatic rollback in-cluster local LLM open source; (3) EKS upgrade insights GKE AKS pre-upgrade checks automatic rollback; (4) open source Kubernetes cluster upgrade readiness checker beyond deprecated APIs; (5) paper predicting Kubernetes cluster upgrade breakage configuration analysis simulation counterfactual; (6) AI agent Kubernetes upgrade risk analysis LLM release notes; (7) usenix.org only: Kubernetes upgrade or configuration change failures; (8) tool checks which pods or workloads lose nodes when the node label `node-role.kubernetes.io/master` is removed.

**What came of it.** The rows are in [`related-work.md`](related-work.md), "Verified (sources opened 2027-01-02)".

- **Upgrade checks.** Several open tools check more than API versions. KubePreflight even warns about the `master` label in pod templates, and kube-upgrade-check has more rules than our KB, 143 of them with the sentence of the release note they rest on. So neither "others look at API versions only" nor "only KubePulse finds the removed label" is true. None of the documentation read describes working out which nodes an object reaches after the upgrade, or reading selectors in custom resources such as Calico's.
- **Repairs.** That context improves the repairs of a model has been measured before, with a larger effect than ours (11.1% to 78.0%, security patches). Small models on the operator's own hardware have been tried for self-healing. Letting code write the change that a model proposes has been argued for. We found no evaluation on upgrade problems.
- **All parts in one tool.** mirops has a dependency graph, an upgrade analysis, an optional model and repairs after approval. "The only tool that combines them" would be wrong.

## 2026-12-26: automated remediation and local models (RQ3 planning)

**Who searched.** An AI assistant (Claude), to plan RQ3. This was a scoping search, not the logged search a novelty claim needs: one web search engine, no IEEE Xplore, ACM, USENIX or Google Scholar, and the number of results was not recorded. Queries that end in "…" were not written down in full.

| # | Query | Relevant results |
|---|---|---|
| 1 | k8sgpt-operator auto remediation Mutation… | K8sGPT operator |
| 2 | LLM agent Kubernetes automated remediation human approval rollback… | ARBITER, GuardedAct, KubeIntellect, "Containing the Autonomous Operator" (arXiv 2610.02861, no measurements) |
| 3 | Qwen2.5 Technical Report… | Qwen2.5 Technical Report |
| 4 | HolmesGPT remediation actions approval… | HolmesGPT |
| 5 | MicroRemed benchmarking LLMs… | MicroRemed, R2Act |
| 6 | small language models on-premises CPU inference Kubernetes troubleshooting… | TriFleetRCA, MetaKube |

The rows are in [`related-work.md`](related-work.md), "Automated remediation and local models (RQ3)".

## 2026-12-26: held-out incident study (`experiments/PREREG.md`, E1.10)

**Status: list accepted by the author on 2026-12-26.** At that point no analyzer or baseline had been run on any incident below, and no snapshot had been built.

**Who searched.** An AI assistant (Claude) ran the searches and proposed each decision; the author decides. The assistant had worked on the knowledge base and knows what it covers, so selection was not blind to it. Where a criterion could be read two ways, the reading that keeps the harder case for KubePulse in the study was preferred, and the case is listed under "Judgement calls". DFDS PM2021-006 is the exception: it is left out for lack of detail, although it might have been a miss.

**Criteria** (frozen, PREREG E1.10): I1 public report by the affected organisation or provider; I2 triggered by an upgrade of Kubernetes or a cluster add-on; I3 enough configuration detail to rebuild the trigger; I4 English. Excluded: Reddit Pi-Day and any incident cited by a `kb-v1` entry. No candidate below is cited by a `kb-v1` entry (checked by listing the hosts of every URL under `kb/` at the tag).

### Queries

Web search engine unless stated. All on 2026-12-26.

| # | Query | Results |
|---|---|---|
| 1 | postmortem Kubernetes upgrade caused outage incident report | 20 |
| 2 | Kubernetes version upgrade outage postmortem removed API or flag or label broke cluster engineering blog | 17 |
| 3 | postmortem CNI upgrade Cilium OR Calico Kubernetes outage incident review networking lost | 19 |
| 4 | ingress-nginx OR CoreDNS OR cert-manager upgrade incident postmortem production outage Kubernetes add-on upgrade | 16 |
| 5 | site incident report "Kubernetes upgrade" root cause engineering blog EKS 1.22 OR 1.24 OR 1.25 upgrade broke production what went wrong | 9 |
| 6 | Istio OR Linkerd upgrade caused outage postmortem root cause Kubernetes service mesh upgrade incident report | 9 |
| 7 | Cilium upgrade outage postmortem root cause configuration flag changed company engineering blog | 9 |
| 8 | status page incident GKE OR AKS OR EKS OR DOKS cluster upgrade root cause pods failing after Kubernetes version upgrade customers affected | 9 |
| 9 | kubelet flag removed Kubernetes upgrade nodes NotReady incident postmortem company | 9 |
| 10 | 2i2c incident report Kubernetes upgrade outage hub | 17 |
| 11 | "post-incident" OR "postmortem" Kubernetes version upgrade node labels removed selector master label outage 1.24 cluster networking company | 10 |
| 12 | DigitalOcean status incident postmortem managed Kubernetes DOKS upgrade root cause Cilium | 9 |
| 13 | Azure status history post incident review AKS Kubernetes upgrade add-on root cause PIR | 9 |
| 14 | Google Cloud status incident report GKE upgrade 1.xx nodes pods networking failure root cause "GKE" "after upgrading" | 10 |
| 15 | CSI driver upgrade outage postmortem volumes failed to mount after upgrade Kubernetes incident report company | 10 |
| 16 | admission webhook OR Kyverno OR Gatekeeper upgrade caused production outage Kubernetes postmortem incident review | 10 |
| 17 | CoreDNS upgrade caused DNS outage Kubernetes cluster engineering blog incident review | 9 |
| 18 | Calico upgrade outage incident report production Kubernetes cluster BGP OR IP pool OR Typha after upgrade engineering blog | 9 |
| 19 | ingress controller upgrade incident postmortem "ingress-nginx" OR "Traefik" OR "AWS Load Balancer Controller" upgrade outage root cause company blog | 9 |
| 20 | EKS upgrade incident postmortem "PodSecurityPolicy" OR "dockershim" OR "cgroup" OR "aws-node" production outage lessons learned company | 9 |
| 21 | status page incident postmortem "Kubernetes upgrade" root cause nodes customers affected resolved SaaS 2024 OR 2025 OR 2026 | 9 |
| 22 | KubeCon talk upgrade outage story "Kubernetes upgrade" broke production what we learned default changed OR behaviour changed | 9 |

### Collections and provider pages

| Source | Scanned | Outcome |
|---|---|---|
| kubernetes-failure-stories (Codeberg README) | 59 entries, by title and tags | 3 tagged with an upgrade: Reddit (excluded), loveholidays (included), Jetstack (page gone) |
| [dfds/postmortems](https://github.com/dfds/postmortems) | all titles; 18 opened | 3 included, 1 judgement call |
| [Google Kubernetes Engine history](https://status.cloud.google.com/products/LCSbT57h59oR4W98NHuz/history), May 2022 to Oct 2026 | 50 incidents by title; 8 opened | 2 included |
| [AWS Post-Event Summaries](https://aws.amazon.com/premiumsupport/technology/pes/), 2011 to 2025 | 18 titles | none about EKS |
| [Azure status history](https://azure.status.microsoft/en-us/status/history/) | about two thirds of the page was readable (Sep to Dec 2026) | none triggered by an AKS upgrade in that part |
| [DigitalOcean status history](https://status.digitalocean.com/history) | the page returned no incidents to an automated reader | **not covered** |
| 2i2c incident reports | index | 1 included |
| Zalando `kubernetes-on-aws` postmortems | 2 opened | neither triggered by an upgrade |
| danluu/post-mortems, jimmyl02/awesome-postmortems | searched for "Kubernetes" | nothing new |
| [freenowtech/postmortems](https://github.com/freenowtech/postmortems) | 1 title; the PDF text was not readable | title and tags do not name an upgrade |

### Included (11)

| ID | Incident | Trigger and versions | Detail that makes it rebuildable (I3) | Quote |
|---|---|---|---|---|
| H01 | [loveholidays, GKE, Mar 2019](https://deploy.live/blog/the-shipwreck-of-gke-cluster-upgrade/) | GKE 1.10.x to 1.12.5-gke.10 | Ingress whose namespace plus name is 44 to 47 characters long. The report also describes slow drains (`emptyDir`, long grace periods) | "only affects ingresses which have between 44 and 47 characters in the namespace + name" |
| H02 | [DFDS PM2020-004, EKS, Feb 2020](https://github.com/dfds/postmortems/blob/master/PM2020-004%20-%20CoreDNS%20upgrade%20issue.md) | EKS 1.13 to 1.14, with CoreDNS | CoreDNS crash-looped without the vendor's extra changes. The report does not list those changes | "had additional vendor specific changes which differed from the standard open source notes of the upgrade" |
| H03 | [DFDS PM2020-009, KIAM, Nov 2020](https://github.com/dfds/postmortems/blob/master/PM2020-009%20-%20KIAM%20service%20disruption%20due%20to%20upgrade.md) | KIAM 3.5 to 3.6, Helm chart 5.10.0 | Agent argument `WhitelistRouteRegexp` became `AllowRouteRegexp`, which no KIAM release accepted | "the new argument name passed by the updated Helm chart, was not actually known to any releases of KIAM at the time" |
| H04 | [DFDS PM2021-008, Traefik, Aug 2021](https://github.com/dfds/postmortems/blob/master/PM2021-008%20-%20Kubernetes%20ingress%20controller%20Traefik%20v2%20configuration%20caused%20outage.md) | Traefik v1 to v2 (ingress controller) | Forwarded `X-FORWARDED-` headers no longer trusted behind the AWS load balancer | "A misconfiguration didn't allow insecure headers" |
| H05 | GKE with Calico, Sep 2022 ([part 1](https://status.cloud.google.com/incidents/urNR4xD4gBNsyaZj3W1i), [part 2](https://status.cloud.google.com/incidents/CAbbaRV5dc3LdkjJ8mt3)) | GKE to 1.22 or later, before the fixed builds | Clusters with Calico network policy on the listed versions | "The issue was introduced in the Calico component" |
| H06 | [GKE Autopilot, Nov 2022](https://status.cloud.google.com/incidents/7wwcABbumVD2AhRmdBPX) | GKE Autopilot 1.22 to 1.23 or later | Partner workloads admitted under `allowlistv1` rejected under `allowlistv2` | "workloads admitted in 1.22, unable to create/schedule new pods as part of deployment after upgrading to 1.23+" |
| H07 | [2i2c, carbonplan, Jan 2023](https://2i2c.org/incident-reports/2023-01-23-upgrading-ingress-nginx-caused-brief-ou) | ingress-nginx chart 4.1.4 to 4.4.2 ([PR #2067](https://github.com/2i2c-org/infrastructure/pull/2067)) on Kubernetes 1.19 | Chart versions and cluster version. The cause is the author's belief, not confirmed | "I'm very confident it relates to carbonplan being the one eksctl based AWS cluster that has k8s 1.19" |
| H08 | [CircleCI, Mar 2023](https://status.circleci.com/incidents/dcqb3fykhgvg) | Staged Kubernetes upgrade; versions not named | kubelet and kube-proxy at different versions; kube-proxy's iptables rules changed format between them | "an ongoing Kubernetes upgrade created a version mismatch between kubelet and kubeproxy" |
| H09 | [Raytha, AKS, Apr 2023](https://raytha.com/blog/AKS-lost-ingress-connection-after-cluster-upgrade) | AKS from before 1.24.3 to a later version | ingress-nginx Service without the annotation `service.beta.kubernetes.io/azure-load-balancer-health-probe-request-path` | "a breaking change that AKS introduced after Kubernetes v1.24.3 where they now require an annotation in your nginx ingress controller" |
| H10 | [gke-labs/kube-agents #1278, Sep 2026](https://github.com/gke-labs/kube-agents/issues/1278) | GKE auto-upgrade to 1.35.7 | `e2-medium` node pool at its size limit; system pods requested all of the node's CPU, so `payments-api` stayed Pending | "recreated 2026-09-08T04:59Z by GKE auto-upgrade" |
| H11 | [ai-cfia/howard-on-prem #508, Dec 2026](https://github.com/ai-cfia/howard-on-prem/issues/508) | Rook Ceph operator to v1.21 | CSI ServiceAccounts and RBAC moved to a separate chart that was not installed; `CSIDriver` objects lack `csi.ceph.io/ownerref` | "After upgrading the Rook Ceph operator to v1.21, workloads fail to attach RBD volumes" |

### Judgement calls

Proposed by the assistant and accepted by the author on 2026-12-26.

1. **H03 (KIAM).** I2 lists "CNI, CSI, DNS, ingress controller, admission controller, service mesh". KIAM is an AWS credentials proxy, so it is in only if that list gives examples. Decision: examples, so include.
2. **H08 (CircleCI).** The report names the components but no version numbers, so the snapshot would have to assume them. Decision: include, with the versions marked as assumed.
3. **H10 (gke-labs).** The upgrade was the trigger, but the underlying problem was node capacity, and the service was a test fleet. Decision: include, because I2 is about the trigger.
4. **[DFDS PM2021-006](https://github.com/dfds/postmortems/blob/master/PM2021-006%20-%20All%20services%20returning%20503%20in%20Kubernetes.md), Jun 2021.** Kubernetes 1.19 to 1.20 detached every load-balancer target. The report does not name the cause of the first detachment or any cluster object. Decision: exclude on I3.

### Excluded

| Candidate | Reason |
|---|---|
| Reddit Pi-Day, Mar 2023 | In-sample (PREREG) |
| [OpenAI DALL-E, Mar 2023](https://status.openai.com/incidents/4cckbrhr8hr0) | I3: triggered by a Kubernetes upgrade, but the cause was a GPU diagnostics timeout in a provider's boot script; no cluster object or version named |
| D2IQ Prow and cert-manager (dev.to/orsenthil) | I3: no versions, and the fault is described only as "a bug in the version" |
| [Claudio Kuenzler, Rancher 1.13 to 1.14, Sep 2019](https://www.claudiokuenzler.com/blog/896/kubernetes-rancher-upgrade-gone-bad-lost-dns-1.13-to-1.14) | I3: the report says why the CoreDNS job failed is unknown; I1: organisation not named |
| DFDS PM2021-002, PM2021-003 (Flux) | I3: no versions or cause beyond an unpinned version |
| DFDS PM2021-005 (VPC CNI replaced) | I2: add-on management moved to Terraform; no version change stated |
| DFDS PM2021-007 | I2: Terraform provider upgrade |
| DFDS PM2022-009, PM2024-002 | I2: node image faults, not a Kubernetes or add-on version |
| DFDS PM2020-008, PM2021-009, PM2021-010, PM2022-008, PM2023-001, PM2024-001, PM2024-003, PM2025-002 | I2: not triggered by an upgrade |
| [Monzo, Oct 2017](https://community.monzo.com/t/resolved-current-account-payments-may-fail-major-outage-27-10-2017/26296?page=5) | I2: etcd was upgraded and resized two weeks earlier, and the report blames the "cluster reconfiguration"; the trigger on the day was a service deployment |
| GKE: [nodepool upgrade failures, Oct 2023](https://status.cloud.google.com/incidents/WMmjrixdPfBGFKCohYGd) | I3: cause not stated; no workload impact reported |
| GKE: [Calico crash-loop, Dec 2022](https://status.cloud.google.com/incidents/sLoN8jK7DDdp5yVYPLuu); [Persistent Disk on 1.25, Sep 2023](https://status.cloud.google.com/incidents/EBxyHQgEPnbM3Syag5yL); [GPU plugin, Jul 2023](https://status.cloud.google.com/incidents/tAVcafsXVQRqBqoWQvWz) | I2: tied to versions, but no update says an upgrade triggered it |
| GKE: [HPA on 1.24+, Jan 2023](https://status.cloud.google.com/incidents/cRkfNr6MLK8aP2hZsusU) | I2: newly created clusters only |
| Google Cloud blog, three-layer GKE network mystery | I2: not triggered by an upgrade |
| Datadog, Mar 2023 | I2: operating-system update |
| OpenAI, Dec 2024 | I2: telemetry rollout |
| Wikimedia, [Sep 2019](https://wikitech.wikimedia.org/wiki/Incidents/2019-09-16_kubernetes-dns) and [Sep 2021](https://wikitech.wikimedia.org/wiki/Incidents/2021-09-29_eqiad-kubernetes) | I2: first CoreDNS rollout, and a restart of all pods |
| Zalando, [Jan 2019](https://kubernetes-on-aws.readthedocs.io/en/latest/postmortems/jan-2019-dns-outage.html) and [Jun 2019](https://kubernetes-on-aws.readthedocs.io/en/latest/postmortems/jun-2019-kubelet-qps.html) | I2: load spike, and rescaling |
| GitLab #6955, #6400; Grafana Labs load balancers; Fyra Labs, Apr 2023; dex at an unnamed client | I2: not triggered by an upgrade, or cause unknown |
| [Browsertrix #3732](https://github.com/webrecorder/browsertrix/issues/3732) | I2: the reporter later found a DNS cause that also hit a cluster that had not been upgraded |
| [Kannan Anandakrishnan, CoreDNS on EKS, Jun 2026](https://www.kannanak.com/p/coredns-time-bomb-how-a-schema-valid) | I2: configuration change exposed by a node update |
| LavX News / Darshan Turakhia, PDB blocks an EKS node update, Dec 2026 | I2: node image update; I1: organisation not named |
| notfromiit.com, EKS 1.32 to 1.33 | No outage described |
| Wintermute Core, ingress, Feb 2026 | I2: no upgrade |
| Raynix (kubelet 1.35, `--pod-infra-container-image`), pgmac (microk8s 1.35), Damola (EKS 1.33), vincentdu (GKE ingress) | I1: personal clusters, or no organisation named |
| johal.in and dev.to/johalputt posts | I1: no identifiable organisation, and claims that could not be checked |
| kubernetes #99790, Calico #6995, #7813, #8453, #13698, #15129, Azure/AKS #3315, NetApp and Red Hat knowledge-base articles | I1: bug reports and support articles, not incident reports by an affected organisation |

### Found but not read

These could still qualify. Nothing about them beyond the search snippet is known, so none is counted as included or excluded.

| Candidate | Why it was not read |
|---|---|
| Jetstack, admission webhook on GKE, 2019 | The original page is gone and the archived copy was not available to the tools used |
| [Altinity, GKE auto-upgrade and kube-proxy](https://altinity.com/blog/when-a-gke-auto-upgrade-broke-kube-proxy-what-happened-and-how-we-responded) | The download was blocked in the session |
| James Hartig, GKE Cilium ClusterIP timeout, 2026; opinionatedops, Kyverno deadlock; easontechtalk, stuck GKE upgrade; dev.to/distr, failure compilation; Red Rock, Gateway API CRDs on a managed cluster | The download was blocked in the session |
| Medium and aws.plainenglish.io posts: adidas (ingress controller migration), Kiran Iyer (EKS 1.25), abdennoor (1.27 to 1.28), friendstrs982, "Kubernetes 1.35 and half my EKS nodes", "Our Kubernetes Upgrade Took 3 Months" | The site refuses automated readers |
| Scaleway (Kapsule and Kosmos), devops-hof.de, greptalks.ai (KubeCon EU 2025 panel) | The site refused or could not be reached |

### Limits of this search

- One search engine, English queries, one day.
- Collection entries were screened by title and tags, not opened one by one.
- DigitalOcean's history was not readable and Azure's only in part.
- Published reports favour incidents with an interesting cause, so the label counts say what KubePulse covers among these reports, not how often such upgrades fail.
