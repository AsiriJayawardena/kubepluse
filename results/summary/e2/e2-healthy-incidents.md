# E2: every incident opened in healthy time (product check)

| Run | Opened | Type | Severity | Entity |
|---|---|---|---|---|
| e2-s1-control-2 | 2026-12-28T01:34:51Z | crash_loop | medium | apps/Deployment/kubepulse-system/kubepulse-kube-state-metrics |
| e2-s1-control-2 | 2026-12-28T01:50:01Z | config_error | medium | apps/Deployment/tigera-operator/tigera-operator |
| e2-s1-control-2 | 2026-12-28T01:50:01Z | probe_failure | medium | operator.tigera.io/Installation/calico-system/default |
| e2-s1-control-1 | 2026-12-27T21:41:20Z | probe_failure | medium | operator.tigera.io/Installation/calico-system/default |
| e2-s1-control-1 | 2026-12-27T21:41:35Z | config_error | medium | apps/Deployment/tigera-operator/tigera-operator |
| e2-s1-control-1 | 2026-12-27T21:41:50Z | crash_loop | medium | apps/Deployment/kubepulse-system/kubepulse-kube-state-metrics |
| e2-s7-fault-2 | 2026-12-28T01:03:35Z | probe_failure | low | apps/Deployment/kubepulse-system/kubepulse-kube-state-metrics |
| e2-s5-fault-3 | 2026-12-28T18:01:19Z | probe_failure | low | apps/Deployment/kubepulse-system/kubepulse-kube-state-metrics |
| e2-s4-control-2 | 2026-12-28T14:03:05Z | probe_failure | low | apps/Deployment/kubepulse-system/kubepulse-kube-state-metrics |
| e2-s1-control-3 | 2026-12-28T19:34:04Z | config_error | medium | apps/Deployment/tigera-operator/tigera-operator |
| e2-s1-control-3 | 2026-12-28T19:34:19Z | crash_loop | medium | apps/Deployment/kubepulse-system/kubepulse-kube-state-metrics |

- Healthy time watched: 124.9 hours.
- Not in the false-alarm table, which counts detections.
