# Stand-in LLM provider (testbed only)

A tiny OpenAI-compatible server for trying **Suggest a fix** on a kind sandbox without a hosted API key
or a local model. **It is not a model.** It answers with a fixed rule:

- **The drain-blocking PDB demo finding** (`readiness-pdb-blocks-drain`): it proposes scaling the
  protected Deployment or StatefulSet up by one replica, using only values from the grounding pack, and
  cites F1, K1 and the pack items it used.
- **Any other finding:** `insufficient_context`, with no patch.
- **Explain with AI on the S14 bad-image incident** (an `image_pull` incident whose pack holds the image
  change record, rollback possible): it names that change as the likely trigger, answers a `rollback`
  action that references the change id only (core computes the patch from the change record and
  validates it), plus a `manual` registry check, citing I1, the C item and the failing status or event
  items. Any other incident gets `insufficient_context`.

- **The pick of a fix** ("Find a fix", ADR-0011): the first listed change whose text matches the regular
  expression `KP_STUB_PICK` (set it for `up.sh`), else "none of these".

Every summary (and every incident probable cause and action description) starts with
`[Stand-in provider, not an AI model]`. The reported model name is
`kubepulse-llm-stub-not-a-model`, so the audit log and the dashboard show where the answer came from.
Its answers are never results of E3 or E4. E3 only uses it to plant wrong picks on purpose, to see
whether KubePulse undoes them (`experiments/PREREG.md`, E3.7).

## Use it

```bash
bash testbed/llm-stub/up.sh kind-kubepulse-default
KUBEPULSE_EXTRA_VALUES=testbed/llm-stub/values.yaml \
  bash hack/install.sh install kind-kubepulse-default --dashboard-token
```

Then:
1. Read the dashboard token with the command `install.sh` prints.
2. Port-forward core and sign in to the dashboard.
3. Open the `readiness-pdb-blocks-drain` finding and click **Suggest a fix**.

To try it, you need a PDB that allows no disruptions, for example a one-replica Deployment with
`minAvailable: 1`.

For **Explain with AI**, run scenario S14 fault A (a missing image tag), open the `image_pull` incident
and click **Explain with AI**. Needs `incidents.explain` other than `off` and token auth for the POST.
`tests/remediation/test_llm_stub.py` (core) runs the stub's answer through core's checks on the recorded S14 pack.

## What it exercises

The real path: core builds and redacts the pack, calls the provider over HTTP, then runs the validation
chain (schema, evidence, unsafe checks), the audit log, SSE `remediation.updated` and the dashboard panel.

What it does not exercise is the quality of a real model's answer. Use a hosted or local
OpenAI-compatible model for that (chart README, "AI provider").

## Remove it

```bash
kubectl --context kind-kubepulse-default delete namespace kp-llm-stub
```

Then reinstall without the extra values file.
