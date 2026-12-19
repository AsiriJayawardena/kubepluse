---
name: kb-entry
description: Procedure for building KubePulse's knowledge base - sweeping Kubernetes changelogs into the inventory, choosing among the 12 check kinds, writing version-change entries, add-on compatibility matrices and readiness rules, quoting primary sources, writing positive and negative fixtures, validating, handing over for human verification, freezing KB versions, and running LLM-assisted extraction. Use whenever anything under kb/ changes.
---

# Knowledge base

- Format and JSON Schema: `docs/specs/data-formats.md` §3
- Candidate backlog (unverified): `references/seed-backlog.md`
- LLM-assisted extraction (Phase 3): `references/llm-extraction.md`

## Layout (`kb/`)

```
k8s/<minor>/<id>.yaml          version changes (directory = applies.version)
addons/<component>/<id>.yaml   add-on compatibility matrices (component_version)
readiness/<id>.yaml            any_upgrade rules (pdb_blocks_drain, webhook_blocks_on_failure)
fixtures/<id>/{positive,negative}/{meta.yaml, expect.yaml, objects.yaml?, nodefacts.yaml?, manifests/?, helm-releases.yaml?}
                               (data-formats §1; `manual` entries may have no fixtures)
inventory/<minor>.csv          every upgrade note reviewed, checkable or not
inventory/README.md            sweep method and columns
schema/kb-entry.schema.json    from data-formats §3.3
(no validate.py)               `make kb-validate` = `cd core && uv run kubepulse kb validate ../kb` (core/kubepulse/kb/):
                               schema, id = file name, directory = version, fixtures, expect consistency
```

**Inventory columns:** `minor, component, summary, source_url, category, checkable (yes|partial|no), kb_id, notes`.

**Sweep order per minor:**
1. `CHANGELOG-1.xx.md` (Urgent Upgrade Notes, Deprecation, API Change, kubeadm)
2. the Deprecated API Migration Guide
3. the release and "sneak peek" blog posts

## Procedure for one entry

1. Find or add the inventory row first.
2. Open the primary source and copy a quote of at most 300 characters verbatim. Record the `retrieved` date. If the source isn't upstream, add an upstream one, or leave `UNVERIFIED:` in `notes`.
3. Choose the check kind:

   | The change… | Check kind |
   |---|---|
   | removes or renames a node label | `selector_depends_on_label` |
   | adds a taint | `toleration_missing_for_taint` |
   | stops serving an API group/version | `api_removed` |
   | removes or ignores an object field | `field_removed` |
   | changes a default that objects rely on | `default_changed` |
   | removes a component flag | `flag_removed` |
   | requires a node runtime, cgroup mode, kernel or OS | `node_requirement` |
   | changes a value in a config object | `config_value` |
   | narrows add-on version support | `component_version` |
   | blocks drains or admission during any upgrade | `pdb_blocks_drain`, `webhook_blocks_on_failure` |
   | none of the above | `manual` |

4. Write the entry. The id is `k8s-<minor>-<component>-<slug>`, `addon-<component>-<slug>` or `readiness-<slug>`.
5. Choose the severity:
   - `critical`: networking, the control plane or a node goes down
   - `high`: a class of workloads breaks at upgrade time
   - `medium`: it breaks later or partially
   - `low`: warning or deprecation
   - `info`: everything else

   The analyzer adjusts severity by documented rules (`graph-model`).
6. Write the fixtures. The positive is the smallest cluster that triggers exactly this entry. The negative is the nearest safe variant. Versions must trigger `applies`.
   - **Pod-spec fields:** use `path_mode: pod_spec`, so one entry covers Pod, the workload controllers and CronJob.
   - **Removals seen only in manifests:** put the manifests in `manifests/`.
   - **Predicate values:** write them as strings (`"true"`, `"1"`); data-formats §3.2 has the typing rules.
   - **Component:** use the specific component (`kube-controller-manager`, `kube-scheduler`, `etcd`, or the add-on name), not `kubernetes`, when the change belongs to it.
7. Run `make kb-validate`, then `cd core && uv run pytest -q tests/kb tests/prechange -k <id>`. A change under `kb/` selects exactly those two folders (`make test-core-affected`); the full suite runs once before a commit.
8. Hand over as `draft` with a checklist for the author: URLs opened, quote, version, check semantics.

## Add-on compatibility matrices

- Use the vendor's official compatibility or requirements page for each add-on minor (Calico requirements, Cilium compatibility, CoreDNS and kubeadm version tables, ingress-nginx support matrix, metrics-server compatibility).
- One entry per add-on holds a `supported[]` table. `image_regex` must extract the version from the workload image.
- If the target Kubernetes minor has no row, the analyzer reports `info: unknown compatibility`.

## Readiness rules

They apply to every upgrade (`trigger: any_upgrade`) and have no version. Their sources are the official docs describing the behaviour (PDB semantics, webhook failure policy), not changelogs.

## API removals

- Generate one `api_removed` entry per removed group/version/kind per minor from the Deprecated API Migration Guide.
- Cross-check against Pluto's version data and record any differences.
- Parity with the API scanners is expected; the contribution is in the other categories.

## KB freeze

- Before E1: the inventory is complete for 1.24–1.37, entries are verified, and the repo is tagged `kb-v1`.
- After the tag, never edit a `kb-v1` entry to fix an evaluation miss. Add `kb-v1.1` and report it separately.
- Remediation grounding (E3/E4) uses the frozen KB too.

## Pitfalls

- "Deprecated in X" is not "removed in X". Deprecations are `deprecation_warning` with severity `low`.
- Alpha feature gates don't apply by default. Record the gate and its default.
- kubeadm, kOps and managed providers behave differently. `component` says whose behaviour the entry describes.
- Prefer upstream wording for quotes. Never paste long changelog sections.
