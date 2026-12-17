# S2: removed APIs (README in progress; no S2 run has been made)

Spec: `docs/specs/scenarios.md` (S2). Ground truth: `scenario.yaml`.

## Setup rule (a bug was reported against an earlier setup; not rerun)

- The manifests must be applied to the **1.24 source** cluster (`PROFILE`, `single-v1-24`). The removed API versions (`batch/v1beta1` CronJob, `policy/v1beta1` PodDisruptionBudget and PodSecurityPolicy) are only served there.
- The impact check is a **server-side dry-run** (`kubectl apply --dry-run=server`) of the same manifests against the **1.25 target** cluster (`TARGET_PROFILE`, `single-v1-25`). Nothing is applied to the target except the `s2` namespace.
- `setup.sh`, `lib-s2.sh` and `verify.sh` implement exactly this. The reviewer finding gave no further detail about the bug, so no code was changed on this pass. Confirm on the first real run (needs Docker and disk).

## Known gaps

- No fault or control runs yet (0 of 3 + 3).
- `kb_tag` will be null in the run manifests until the KB is frozen (`kb-v1` pending).
