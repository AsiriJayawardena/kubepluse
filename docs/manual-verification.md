# KubePulse manual verification guide

A hands-on checklist for verifying KubePulse by hand on the local kind testbed. Each test says what to do, what you should see, and how to clean up. Tick the boxes as you go, and record anything odd in the results table at the end.

- **Where:** the sandbox cluster `kind-kubepulse-default` only, with KubePulse installed (`bash hack/install.sh install kind-kubepulse-default --dashboard-token`).
- **Time:** about 1 hour for tests 1–7 and 11–13. Each scenario test (8–10) takes 15–25 minutes.
- **What's not covered:**
  - pull-request mode (no git host configured);
  - live rollout monitoring of a real upgrade (S4 replays one; see test 10);
  - cloud installs.

---

## 0. Before you start

### Safety rules
- Every command here names `--context kind-kubepulse-default` explicitly. Your current context (for example `kind-flavourfleet`) is not a sandbox: never point these commands at it.
- Leave the `clever_tesla` Docker container alone.
- Never paste the dashboard token into chats, tickets or screenshots.

### Prerequisites
```bash
docker ps --format '{{.Names}}\t{{.Status}}' | grep kubepulse-default     # three nodes, all "Up"
kubectl --context kind-kubepulse-default get nodes                         # all Ready
kubectl --context kind-kubepulse-default get pods -n kubepulse-system      # core, kube-state-metrics, vm: Running
kubectl --context kind-kubepulse-default get pods -n kubepulse-agent       # 3 agents (2/2), 3 canaries (1/1)
df -h /c                                                                   # scenario tests need about 1 GB free
```

### Open the dashboard
Port 8080 on this machine is taken by `wslrelay`, so forward core to 18080. Keep this terminal open:
```bash
kubectl --context kind-kubepulse-default -n kubepulse-system port-forward svc/kubepulse-core 18080:8080
```
Then:
1. Copy the token without showing it: `clip < ~/.kubepulse/dashboard-token`.
2. Open **http://localhost:18080** and paste the token into the sign-in box.

### API helper (second terminal)
`kp` calls the API with your token and never prints the token:
```bash
kp() { curl -s -H "Authorization: Bearer $(cat ~/.kubepulse/dashboard-token)" "http://localhost:18080$1"; }
kp /api/v1/about | python -m json.tool | head -30
```

### Test workload (used by several tests)
```bash
kubectl --context kind-kubepulse-default create namespace kp-manual
kubectl --context kind-kubepulse-default apply -f - <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata: {name: web, namespace: kp-manual}
spec:
  replicas: 1
  selector: {matchLabels: {app: web}}
  template:
    metadata: {labels: {app: web}}
    spec:
      containers:
        - name: web
          image: registry.k8s.io/pause:3.10     # preloaded on every kind node
          imagePullPolicy: IfNotPresent
---
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata: {name: web, namespace: kp-manual}
spec:
  minAvailable: 1                               # 1 replica, 0 allowed disruptions: blocks a drain
  selector: {matchLabels: {app: web}}
EOF
kubectl --context kind-kubepulse-default -n kp-manual rollout status deploy/web
```

---

## Test overview

| # | Feature | How | Time |
|---|---|---|---|
| 1 | Health and self-checks | API, dashboard | 5 min |
| 2 | Dashboard tour and themes | Dashboard | 10 min |
| 3 | Change journal and live updates | kubectl + dashboard | 5 min |
| 4 | Incident with likely trigger, plus "Explain with AI" | kubectl + dashboard | 10 min |
| 5 | Planned-maintenance tagging | kubectl + dashboard | 10 min |
| 6 | Upgrade readiness, findings and "Suggest a fix" | UpgradeAssessment + dashboard | 10 min |
| 7 | Settings: edit a runtime setting | Dashboard | 5 min |
| 8 | Runtime detection through a DNS outage (S5) | Scenario | 25 min |
| 9 | OOM crash detection (S7) | Scenario | 20 min |
| 10 | More scenarios (S14, S15, S8, S4, S2) | Scenario | 15–25 min each |
| 11 | CLI: snapshot, analyze, diff, KB | Terminal | 10 min |
| 12 | Agents and data collection | kubectl + node metrics | 5 min |
| 13 | Security and privacy | kubectl + files | 5 min |
| 14 | Optional: metrics-store outage and late windows | kubectl + dashboard | 10 min |

---

## 1. Health and self-checks
**What it checks:** core is up, leading, connected to its store and the metrics store, and the detectors are scoring.

1. Run `curl -s http://localhost:18080/readyz | python -m json.tool`. This one needs no token.
2. Run `kp /api/v1/about | python -m json.tool`.
3. In the dashboard, open **Settings** and find the health section.

**Expected:**
- [ ] **`/readyz`:**
  - `checks.store.ok` and `checks.metrics_store.ok` are true, and `checks.leader.ok` is true;
  - `checks.detectors.last_result` is `ok`, with a `last_window_at` under 2 minutes old;
  - `checks.metrics_store.address.mode` is `service`: core reaches the store without DNS.
- [ ] **`/api/v1/about`:** `auth_mode: token`, `remediation.mode: advise`, `remediation.redaction.enabled: true`.
- [ ] **Settings health section:**
  - metrics store "Reached: via Service IP (DNS not used)";
  - no "Late windows" line, because nothing is waiting;
  - no "NodeReport fallback" line, because nothing was filled.

## 2. Dashboard tour and themes
**What it checks:** every view loads with live data and no errors.

1. Visit each page in turn:
   - Overview (`/`), Upgrade readiness (`/readiness`), Rollouts (`/rollouts`), Incidents (`/incidents`);
   - Nodes (`/nodes`, then click one), Workloads (`/workloads`, then click `kp-manual/web`);
   - Timeline (`/timeline`), Findings (`/findings`), Detections (`/detections`), Audit (`/audit`), Settings (`/settings`).
2. On a node's page, open the charts. Hover over them and change the time range.
3. Switch the theme between dark, light and system (Settings or the header menu).

**Expected:**
- [ ] Every page loads without an error banner. Empty states read as "nothing yet", not as errors.
- [ ] Node charts show probe success near 1.0, plus CPU and memory. Hovering is smooth.
- [ ] Dark is the default. Light and system switch everything, charts included, and the choice survives a reload.
- [ ] Notifications have no borders (blue-first palette, per `docs/specs/ui-design.md`).

## 3. Change journal and live updates
**What it checks:** every configuration change is recorded as it happens (what, when, which tool), and the dashboard updates live over SSE.

1. Open **Timeline** in one browser tab and leave it visible.
2. In a terminal, run: `kubectl --context kind-kubepulse-default -n kp-manual scale deploy/web --replicas=2`
3. Then run: `kubectl --context kind-kubepulse-default -n kp-manual annotate deploy/web manual-test=1 --overwrite`
4. Run `kp "/api/v1/changes?namespace=kp-manual&actor=all" | python -m json.tool | head -40`.

**Expected:**
- [ ] Both changes appear on the Timeline within a few seconds, with no page refresh.
- [ ] Each has a manager starting with `kubectl` and actor `user`. The scale shows the `spec.replicas` field change, and the annotation change shows its key.
- [ ] The workload page for `kp-manual/web` lists the same changes.

**Cleanup:** `kubectl --context kind-kubepulse-default -n kp-manual scale deploy/web --replicas=1`

## 4. Incident with likely trigger, plus "Explain with AI"
**What it checks:**
- the signals of one failing workload are grouped into one incident;
- the cause is named by a fixed rule;
- the change that triggered it is linked;
- the optional AI explanation is advise-only, redacted and audited.

1. Break the image: `kubectl --context kind-kubepulse-default -n kp-manual set image deploy/web web=registry.k8s.io/pause:does-not-exist`
2. Wait about 2–3 minutes: an incident opens after its signal has held for `openAfterSeconds` (120 s).
3. Open **Incidents**, then the new incident.
4. Click **Explain with AI**. The install uses a stand-in model in the cluster, at the `kp-llm-stub` namespace.
5. Open **Audit**.

**Expected:**
- [ ] One incident, type `image_pull`, on `apps/Deployment/kp-manual/web`.
- [ ] The likely cause says the image or tag doesn't exist, and names the `kubectl set image` change as the likely trigger, with a link to it.
- [ ] Its triggers include the `ErrImagePull`/`ImagePullBackOff` reason. Affected pods and the node are listed.
- [ ] The incident appears as a toast with "View incident" while you're on another page.
- [ ] **Explain with AI:**
  - it shows an analysis with cited evidence and checked actions, including a rollback computed from the change record;
  - nothing is applied to the cluster.
- [ ] **Audit:** the provider call is listed, with model, prompt hash and cost. Its prompt is redacted: IP addresses and hostnames are masked.

**Cleanup:** `kubectl --context kind-kubepulse-default -n kp-manual rollout undo deploy/web`. The incident should resolve within a few minutes.

## 5. Planned-maintenance tagging
**What it checks:** a problem that starts while a node is cordoned by a person is tagged as planned maintenance, with lower severity, instead of reading like an outage. It is tagged, never hidden.

1. Run `kubectl --context kind-kubepulse-default cordon kubepulse-default-worker2`
2. Start a pod that can only run on that node:
   ```bash
   kubectl --context kind-kubepulse-default -n kp-manual run pinned --image=registry.k8s.io/pause:3.10 \
     --image-pull-policy=IfNotPresent --overrides='{"spec":{"nodeSelector":{"kubernetes.io/hostname":"kubepulse-default-worker2"}}}'
   ```
3. Wait 2–3 minutes, then open **Incidents**. Try the maintenance filter.

**Expected:**
- [ ] An `unschedulable` incident on the pod, marked as during maintenance.
- [ ] Its severity is one level lower than usual, and its likely cause ends with "(during planned maintenance on kubepulse-default-worker2)".
- [ ] The maintenance filter shows it; the default list still includes it.

**Cleanup:**
```bash
kubectl --context kind-kubepulse-default -n kp-manual delete pod pinned
kubectl --context kind-kubepulse-default uncordon kubepulse-default-worker2
```

## 6. Upgrade readiness, findings and "Suggest a fix"
**What it checks:**
- the pre-change analyzer (RQ1) runs in the cluster through an UpgradeAssessment;
- findings carry KB ids, evidence and sources;
- a fix suggestion is grounded in evidence and validated before you see it.

The testbed runs Kubernetes 1.31, so this assesses an upgrade to 1.32. The `kp-manual` PDB (0 allowed disruptions) should be reported as blocking a drain.

1. Apply the assessment:
   ```bash
   kubectl --context kind-kubepulse-default apply -f - <<'EOF'
   apiVersion: kubepulse.example.io/v1alpha1
   kind: UpgradeAssessment
   metadata: {name: manual-to-1-32}
   spec: {targetVersion: "1.32", scope: cluster, includeReadiness: true, remediation: advise}
   EOF
   kubectl --context kind-kubepulse-default get upgradeassessment manual-to-1-32 -o jsonpath='{.status.phase} {.status.summary}{"\n"}'
   ```
2. Open **Upgrade readiness**, then **Findings**, and click the PDB finding.
3. On the finding, click **Suggest a fix**.

**Expected:**
- [ ] The assessment's phase is `Completed`, with a severity summary.
- [ ] Finding `readiness-pdb-blocks-drain` on `PodDisruptionBudget/web` (`kp-manual`) at `medium`, with evidence (0 allowed disruptions, the node it blocks) and a source link.
- [ ] Any other 1.32 findings show a KB id, severity, affected object and a primary source URL.
- [ ] **Suggest a fix:**
  - it shows a suggestion and a validation report that lists each step: schema, evidence, effect, kubeconform, server dry-run, policy, sandbox;
  - the stand-in model may produce a suggestion the chain rejects, which is fine as long as each step and its result are shown;
  - nothing is applied, and the provider call appears in **Audit**.

**Cleanup:** `kubectl --context kind-kubepulse-default delete upgradeassessment manual-to-1-32`

## 7. Settings: edit a runtime setting
**What it checks:** runtime-writable settings can be changed from the dashboard, show where their value came from, and notify other sessions.

1. Open **Settings** in two browser tabs.
2. In tab 1, change one runtime-writable value, for example the incident hold time (`openAfterSeconds`) from 120 to 150, and save.
3. Run `kp /api/v1/settings | python -m json.tool | grep -n -A3 openAfter`.

**Expected:**
- [ ] Tab 1 shows "Settings saved".
- [ ] Tab 2 shows a "settings changed" notification and refreshes.
- [ ] The API shows the new value with origin `runtime`.
- [ ] Values that can't be changed at runtime are read-only in the form.

**Cleanup:** set it back to 120 (or reset it to the configured value) and save.

## 8. Runtime detection through a DNS outage (scenario S5)
**What it checks:**
- detectors flag a cluster-wide CoreDNS failure *while it happens*;
- KubePulse keeps its own data path without DNS;
- the incident names DNS and the Corefile edit.

Close heavy apps first: host load skews scenario timing. The fault breaks cluster DNS for about 11 minutes, then restores it.
```bash
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" \
  bash scenarios/run.sh scenarios/S5-coredns-misconfig --reuse-cluster --run-id manual-fault-1
```
While it runs, watch **Overview**, **Detections** and **Incidents**. After it finishes:
```bash
grep -rqF -- "$(head -c 8 ~/.kubepulse/dashboard-token)" results/scenarios/S5-coredns-misconfig/manual-fault-1 && echo LEAK || echo clean
python -m json.tool results/scenarios/S5-coredns-misconfig/manual-fault-1/ground-truth.json | head -60
```
**Expected:**
- [ ] Within about 1–2 minutes of the fault, `rules` detections on `probe_dns_success` appear on all 3 nodes, and they keep appearing every minute until recovery.
- [ ] One incident: `network` on `cluster`. Its likely cause reads "DNS probes failed on …" and its trigger is the `ConfigMap kube-system/coredns` change.
- [ ] Node charts keep updating during the outage (no gap in CPU or probe series).
- [ ] In `ground-truth.json`:
  - `dns_detection_continues` and `incident_dns_trigger` pass;
  - `step_detection_aligned` fails: that miss is documented and expected (step mode needs a rollout).
- [ ] The leak check prints `clean`.
- [ ] Also worth checking: run the control (`--control --run-id manual-control-1`). It must give no DNS detection.

## 9. OOM crash detection (scenario S7)
**What it checks:** an out-of-memory crash loop is caught by the detectors and becomes one workload incident with the right trigger.
```bash
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" \
  bash scenarios/run.sh scenarios/S7-memory-oom --reuse-cluster --run-id manual-fault-1
```
**Expected:**
- [ ] `rules` detections with `oom_kills_rate` (and `container_restarts_max`) on the pod's node, within about 2 minutes.
- [ ] Exactly one incident: `oom` on `apps/Deployment/s7/s7-mem`. Its trigger is the `s7-alloc` ConfigMap change, and the node detections are among its triggers. No separate `unknown` incident on the node.
- [ ] `ground-truth.json` status is `pass`, including `single_incident`, and the leak check is clean.

## 10. More scenarios
Same command pattern as tests 8–9 (`scenarios/run.sh scenarios/<dir> --reuse-cluster --run-id manual-…`). Each scenario's README lists its checks.

| Scenario | What you should see |
|---|---|
| `S14-bad-image` | `image_pull` incident with the image change as trigger, plus "Explain with AI" |
| `S15-node-outage` | `node_down` incident on the stopped node; the node's pods roll up into it |
| `S8-bad-app-rollout` | Application-level incident; **no** upgrade attribution and no rollout pause |
| `S4-cni-mtu-mismatch` | A replayed upgrade: a rollout appears under **Rollouts**, the cohort detector flags the upgraded node, and the recommendation moves to pause |
| `S2-removed-apis` | Pre-change only: three removed-API findings before a 1.24→1.25 upgrade. It creates its own 2 clusters (needs about 3 GB of disk), so don't add `--reuse-cluster` |

## 11. CLI: snapshot, analyze, diff, KB
**What it checks:** the analyzer works offline on a snapshot. It's a pure function, with no cluster access inside the analyzer.

Run these from the repo root. Prefix `uv` with `VIRTUAL_ENV=` if your shell has a virtualenv active.
```bash
python testbed/snapshot.py --context kind-kubepulse-default --kind-cluster kubepulse-default --out results/snapshots/manual-1
kubectl --context kind-kubepulse-default -n kp-manual scale deploy/web --replicas=2
python testbed/snapshot.py --context kind-kubepulse-default --kind-cluster kubepulse-default --out results/snapshots/manual-2
cd core
VIRTUAL_ENV= uv run kubepulse snapshot validate ../results/snapshots/manual-1
VIRTUAL_ENV= uv run kubepulse analyze --snapshot ../results/snapshots/manual-1 --target 1.32 --format md; echo "exit $?"
VIRTUAL_ENV= uv run kubepulse diff ../results/snapshots/manual-1 ../results/snapshots/manual-2 --format md
VIRTUAL_ENV= uv run kubepulse kb validate ../kb
cd ..
```
**Expected:**
- [ ] The snapshot validates with no errors.
- [ ] `analyze` prints Markdown findings, including `readiness-pdb-blocks-drain` on `kp-manual/web`.
- [ ] `analyze` exits 3 only if a finding is high or critical; otherwise 0.
- [ ] Running `analyze` twice gives identical findings.
- [ ] `diff` shows the Deployment's `spec.replicas` change from 1 to 2.
- [ ] `kb validate` reports 215 entries and no errors.

**Cleanup:** `kubectl --context kind-kubepulse-default -n kp-manual scale deploy/web --replicas=1`, and delete `results/snapshots/manual-*` when done.

## 12. Agents and data collection
**What it checks:** each node's agent reports through the API server, and its collector sends metrics to the store by Service IP, not DNS.
```bash
kubectl --context kind-kubepulse-default get nodereports,nodefacts
kubectl --context kind-kubepulse-default -n kubepulse-agent get leases
for p in $(kubectl --context kind-kubepulse-default -n kubepulse-agent get pods -o name | grep kubepulse-agent-); do
  kubectl --context kind-kubepulse-default -n kubepulse-agent logs $p -c store-endpoint; done
docker exec kubepulse-default-worker curl -s 127.0.0.1:9469/metrics | grep -E '^kubepulse_agent_(remote_write|heartbeat)' | head
```
**Expected:**
- [ ] One NodeReport and one NodeFacts per node, recently updated.
- [ ] One heartbeat Lease per node, renewed every few seconds.
- [ ] Each `store-endpoint` log line says `"mode":"service"`.
- [ ] `kubepulse_agent_remote_write_address{mode="service"}` is 1 and `..._stale` is 0.
- [ ] On a node's page, probe success is near 1.0 for cross-node, DNS and large-payload probes.

## 13. Security and privacy
**What it checks:**
- KubePulse never reads Secrets (rule 13);
- least-privilege RBAC;
- no token in run data or logs.
```bash
for sa in kubepulse-system:kubepulse-core kubepulse-agent:kubepulse-agent kubepulse-agent:kubepulse-canary; do
  echo "$sa: get secrets=$(kubectl --context kind-kubepulse-default auth can-i get secrets --all-namespaces --as=system:serviceaccount:$sa)  list secrets=$(kubectl --context kind-kubepulse-default auth can-i list secrets --all-namespaces --as=system:serviceaccount:$sa)"
done
kubectl --context kind-kubepulse-default auth can-i get services/kubepulse-vm -n kubepulse-system --as=system:serviceaccount:kubepulse-agent:kubepulse-agent
kubectl --context kind-kubepulse-default auth can-i get services/kube-dns -n kube-system --as=system:serviceaccount:kubepulse-agent:kubepulse-agent
grep -rlF -- "$(head -c 8 ~/.kubepulse/dashboard-token)" results/ 2>/dev/null || echo "no token found in results/"
kubectl --context kind-kubepulse-default -n kubepulse-system logs deploy/kubepulse-core --tail=2000 | grep -cF -- "$(head -c 8 ~/.kubepulse/dashboard-token)"
```
**Expected:**
- [ ] Every Secrets line says `no`.
- [ ] The agent can `get` only `services/kubepulse-vm` (`yes`), not `kube-dns` (`no`).
- [ ] No token in `results/`, and the log count is `0`.
- [ ] In the dashboard, signing out and opening any page asks for the token again. An API call without the header returns 401 (`curl -s -o /dev/null -w '%{http_code}\n' http://localhost:18080/api/v1/overview`).

## 14. Optional: metrics-store outage and late windows
**What it checks:** windows skipped while the metrics store is down are kept and scored once it's back, marked "late".
```bash
kubectl --context kind-kubepulse-default -n kubepulse-system scale statefulset kubepulse-vm --replicas=0
# wait about 3 minutes, and watch Settings > health
kubectl --context kind-kubepulse-default -n kubepulse-system scale statefulset kubepulse-vm --replicas=1
kubectl --context kind-kubepulse-default -n kubepulse-system rollout status statefulset kubepulse-vm
```
**Expected:**
- [ ] While the store is down, `/readyz` `checks.metrics_store.ok` is false, and the health section shows "N windows waiting to be scored, oldest …".
- [ ] After it's back, the pending count drops to 0 and `checks.detectors.backfill.scored` increases.
- [ ] Any detection from those windows shows a **Late** tag. Its tooltip gives the scoring delay, and it sits at its window time on charts. A burst of late detections gives one grouped notification.
- [ ] Data is kept: the store's volume persists, so charts still show the earlier history.

---

## Cleanup (after all tests)
```bash
kubectl --context kind-kubepulse-default delete namespace kp-manual
kubectl --context kind-kubepulse-default get upgradeassessments              # delete any manual-* left over
kubectl --context kind-kubepulse-default get nodes                           # no node left cordoned
kubectl --context kind-kubepulse-default -n kubepulse-system get statefulset kubepulse-vm   # READY 1/1
```
Stop the port-forward with Ctrl+C.

## Results
| # | Test | Pass / fail | Notes (what you saw, run directory, screenshot name) |
|---|---|---|---|
| 1 | Health | | |
| 2 | Dashboard tour | | |
| 3 | Change journal | | |
| 4 | Incident and AI explanation | | |
| 5 | Planned maintenance | | |
| 6 | Readiness and Suggest a fix | | |
| 7 | Settings | | |
| 8 | S5 DNS outage | | |
| 9 | S7 OOM | | |
| 10 | Other scenarios | | |
| 11 | CLI | | |
| 12 | Agents | | |
| 13 | Security | | |
| 14 | Late windows | | |

**When something fails:**
1. Note the time.
2. Check `curl -s http://localhost:18080/readyz`.
3. Check the core logs: `kubectl --context kind-kubepulse-default -n kubepulse-system logs deploy/kubepulse-core --tail=200`.
4. Check the agent pods' restart counts.

Under heavy host load, the kind cluster can starve. Signs are agent restarts, `agent_silent` detections and probe timeouts; rerun the test on a quiet machine before calling it a bug.
