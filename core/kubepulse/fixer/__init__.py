"""The fixer: applies one change to a cluster after a person approved exactly that change, and puts the
old values back when it did not work (ADR-0011; docs/specs/crds.md, "RemediationFix").

It is the only part of KubePulse that writes to workloads. It runs as its own Deployment and
ServiceAccount (`kubepulse fixer`), talks to nothing but the Kubernetes API server, and shares nothing
with core but the `RemediationFix` resource. When in doubt, it changes nothing and says why.

Pure, and tested without a cluster:
- `model`: the resource as the fixer reads it, and the hash of a plan (core uses the same function);
- `allow`: what the operator allowed with the start-up flags. The resource can never widen it;
- `change`: one change from the plan to the undo, built from `fields` (single fields) and `revision`
  (a whole pod template);
- `owners`: which other program changed a field;
- `privacy`: which values may be stored at all, and what may be shown of an API server's message;
- `decide`: **the decision table**. One function says what happens next.

Input and output:
- `api`: the few requests the fixer sends;
- `loop`: reads, asks `decide`, does that one step, stores the result;
- `metrics`, `health`, `run`: the process around it.
"""
