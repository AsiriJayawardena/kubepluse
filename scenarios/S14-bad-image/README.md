# S14: bad image (everyday incident)

Spec: `docs/specs/scenarios.md` (S14). Ground truth: `scenario.yaml`. Runner and directory contract: `.claude/skills/fault-scenario/SKILL.md`. This scenario tests the change journal and incidents (ADR-0009; data-formats sections 8 to 10), outside RQ1 to RQ4.

## What it reproduces

A healthy 3-replica Deployment `s14/s14-web` is updated with `kubectl set image` to a bad image:

| Variant | Image | What happens | Expected incident |
|---|---|---|---|
| A (default) | `localhost:30501/s14-web:v2`, a tag the registry never had | `ErrImagePull` / `ImagePullBackOff`, containerd says `... s14-web:v2: not found` | `image_pull`, rule `image_pull.not_found` |
| B (`S14_VARIANT=B`) | `localhost:30501/s14-web:v3`, which prints `FATAL: config file /etc/s14/app.yaml not found` and exits 1 | `CrashLoopBackOff` | `crash_loop`, rule `crash_loop` |

The default rolling update keeps the 3 old replicas, so the Service stays up and no updated replica ever becomes ready.

| Script | What it does |
|---|---|
| `setup.sh` | `testbed/up.sh default`; checks that KubePulse is installed and its incident loop is running (on a cluster the run created it installs KubePulse with the stand-in provider and token auth); waits out the gap since the previous S14 run on this cluster; starts the registry container; builds and pushes `v1` and `v3` (never `v2`); applies the NodePort front (`manifests/registry.yaml.tmpl`) and the workload (`manifests/s14.yaml.tmpl`); waits for `verify.sh` healthy. Writes `artifacts/s14-setup.json` (image digests, registry address) |
| `inject.sh` | `kc -n s14 set image deploy/s14-web web=localhost:30501/s14-web:v2` (A) or `:v3` (B) |
| `control.sh` | `kc -n s14 set image ... :v1` plus a pod-template annotation patch, so a healthy rollout happens |
| `verify.sh` | Ready replicas of the Deployment's current ReplicaSet. Healthy at 1 or more; impacted when none is ready 120 s after that ReplicaSet was created |
| `collect.sh DIR` | Evidence. Before the action it starts the incident watcher (`scenarios/lib/kpcore.py watch`); after the window it runs the ground-truth check (`kpcore.py check --scenario S14`), which writes `<run>/ground-truth.json` |
| `recover.sh` | Fault A with an analysis: applies KubePulse's computed rollback in the sandbox and checks `verify.sh` is healthy again |
| `cleanup.sh` | Deletes `s14` and `s14-registry`, the registry container and the `s14-web` images; deletes the cluster only if this run created it |

```bash
bash scenarios/run.sh scenarios/S14-bad-image --check
# On kubepulse-default (KubePulse installed): --reuse-cluster, so the runs are not reportable.
bash scenarios/run.sh scenarios/S14-bad-image --reuse-cluster --run-id dev-control-1 --control
S14_VARIANT=A bash scenarios/run.sh scenarios/S14-bad-image --reuse-cluster --run-id dev-fault-a-1
S14_VARIANT=B bash scenarios/run.sh scenarios/S14-bad-image --reuse-cluster --run-id dev-fault-b-1
```

For the API-level checks (incident type and entity, cause rule, linked change, rollback, Event triggers, the analysis), read the dashboard token yourself and export it before the run. The scripts never read it:

```bash
export KUBEPULSE_DASHBOARD_TOKEN="$(kubectl --context kind-kubepulse-default -n kubepulse-system get secret kubepulse-dashboard-token -o jsonpath='{.data.token}' | base64 -d)"
```

Without it the check reads only core's metrics (port 8081, `kubepulse_core_incidents_open{type}`) and `/readyz`, records every API item as `skipped`, and `ground_truth.status` is at best `partial`.

## How the incident is observed

- `collect.sh` (pre) starts `kpcore.py watch` in the background. Every 5 s it reads core's metrics and `/readyz` (and, with the token, `GET /incidents`) through its own port-forward, writes `artifacts/incident-watch/samples.jsonl`, and appends a `detect` event to `events.jsonl` when an incident opens. **T_detect** is the incident's `opened_at` with the token; without it, it is `/readyz` `checks.incidents.last_evaluation_at` at the first poll where the open count of the expected type rose (the evaluation that opened it, within one 15 s evaluation), and the line says so.
- `collect.sh` (post) runs `kpcore.py check`, which waits for the end of the 4-minute window, stops the watcher and writes `ground-truth.json`. The runner embeds it in `result.json` as `ground_truth`. `pass` in `result.json` is still the impact check.

## Registry

The spec asks for the kind docs' local registry. That recipe points containerd at the registry with a `config_path` patch when the cluster is created, and the docs say "the containerd config patch is not necessary with images from kind v0.27.0+". `kubepulse-default` runs the kind v0.25.0 node image and was created without the patch, so containerd ignores `/etc/containerd/certs.d`. Instead:

- The registry (`registry:2.8.3`, pinned) runs as a container on the docker network `kind`, as in the kind docs, published on `127.0.0.1:30501` for `docker push`.
- Images are named `localhost:30501/s14-web:<tag>`. containerd 1.7's CRI plugin pulls localhost registries over plain HTTP (`pkg/cri/server/image_pull.go` at v1.7.18: `func defaultScheme(host string) string { if docker.IsLocalhost(host) { return "http" } ...`).
- On the nodes, `localhost:30501` is the NodePort of the selector-less Service `s14-registry/registry`, whose EndpointSlice points at the registry container's address on the `kind` network. kube-proxy in iptables mode serves NodePorts on localhost (kube-proxy reference, `--iptables-localhost-nodeports`, default true: "If false, kube-proxy will disable the legacy behavior of allowing NodePort services to be accessed via localhost. (Applies only to iptables mode and IPv4 ...)"); `net.ipv4.conf.all.route_localnet` is 1 on the kind nodes.
- `setup.sh` checks that every node gets HTTP 200 from `http://localhost:30501/v2/` and that the registry lists `v1` and `v3` but not `v2`. Pulling `v2` fails with `rpc error: code = NotFound desc = failed to pull and unpack image "localhost:30501/s14-web:v2": failed to resolve reference ...: not found` (checked with `crictl pull` on a node, 2026-12-19).

No containerd config is changed and no node is restarted. Sources retrieved 2026-12-19.

## Runs

All on `kubepulse-default` with `--reuse-cluster` (not reportable), `git_dirty: true`, 2026-12-19: `dev-*` at git_sha 353349e, `token-*` at f489f27. `token-*` runs had `KUBEPULSE_DASHBOARD_TOKEN` exported from a file the user wrote; each run directory was grepped for the token's first 8 characters afterwards and is clean.

| Run directory | Mode | Token | `pass` (impact) | `ground_truth` | T_detect − T_inject | Notes |
|---|---|---|---|---|---|---|
| `results/scenarios/S14-bad-image/dev-control-1` | control | no | true | pass | none | no incident of any type in 52 samples; healthy rollout completed |
| `results/scenarios/S14-bad-image/dev-fault-a-1` | fault A | no | true (128 s) | partial | 134 s (metrics) | `image_pull` count rose at 17:22:13; API items skipped. A runtime detection also opened an `unknown` incident (17:22:58) and a `network` incident (17:23:58) whose entity the metrics don't show; the metrics-store ping failed once at 17:22:17 (host load). Not attributed to S14 |
| `results/scenarios/S14-bad-image/token-control-1` | control | yes | true | pass | none | API: 0 incidents opened after the control; `GET /rollouts?phase=Watching` empty |
| `results/scenarios/S14-bad-image/token-fault-a-1` | fault A | yes | true (124 s) | **pass** | 123.5 s (API `opened_at`) | `i_2f59300a68dcb504`: `image_pull` on `apps/Deployment/s14/s14-web`, rule `image_pull.not_found` (confidence 0.9), cause change `c_51011904908ea36c` (`kubectl-set`, actor `user`, "image web: ...:v1 → ...:v2"), rollback possible and restores v1, 2 Event triggers (Failed, BackOff). Analysis `a_90592f12ba4f0191` (stand-in): completed, outcome ok, cites C1, rollback `patch_source: computed`, `valid: true`. recover.sh applied the computed rollback; verify.sh healthy 3 s later |

Variant B (`crash_loop`) has not been run.

## Known gaps and deviations from reality

- **Not reportable.** The runs reuse `kubepulse-default` (`--reuse-cluster`), which carries the KubePulse install. The 3 fault and 3 control runs on fresh clusters are not done. On a fresh cluster `setup.sh` installs KubePulse from the working tree (`kp_ensure_kubepulse`); that path has not been run.
- **Runs on one cluster share an entity.** Every run's incident is on `apps/Deployment/s14/s14-web`. An open incident absorbs later signals (its type only moves up the rules table, so `image_pull` would hide a later `crash_loop`), and a resolved one re-opens within `resolveAfterMinutes`. `setup.sh` therefore waits until `2 x resolveAfterMinutes + 60 s` (21 min at the defaults) have passed since the previous S14 fault run on the same cluster.
- **Without the token** the incident check is by type only: the metrics do not name the entity, so another workload's `image_pull` incident in the same window would count. The API-level items are `skipped`.
- **Log templates (B).** Core does not read log templates yet (api.md "Incidents", "Inputs not wired yet"), and `agent.logTemplates.enabled` is false in the kind install, so "B also attaches the new error log template" is expected to fail with the token. It is reported as a miss, not removed from the ground truth.
- **The analysis uses the stand-in provider** (`testbed/llm-stub`), which is not a model. It exercises the pack, the checks, the computed rollback and its validation, not the quality of an explanation.
- **Registry differences.** A missing tag on Docker Hub or a private registry often answers with an authorization error instead of "not found", which KubePulse maps to `image_pull.auth`. That case is not covered.
- **The fault is never reverted by the runner** without an analysis: `cleanup.sh` deletes the namespace.
