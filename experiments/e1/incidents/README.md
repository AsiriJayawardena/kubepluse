# Held-out incident study (PREREG E1.10)

Eleven public outages that followed an upgrade of Kubernetes or a cluster add-on, rebuilt from their reports. The study asks which of them KubePulse would have flagged beforehand. How they were found, and every one that was left out, is in [`docs/research/search-log.md`](../../../docs/research/search-log.md).

**These files are written and committed before any tool runs on them.** After that commit they change only with a dated note in this file that says what changed and why.

## Files

One directory per incident, `H01` to `H11`:

| File | Content |
|---|---|
| `incident.yaml` | Sources with quotes, the trigger, facts from the report, assumptions, and the label a miss will get |
| `meta.yaml`, `objects.yaml` | The snapshot, in fixture form (`docs/specs/data-formats.md` §1) |

## How the snapshots were built

1. **Facts first.** Object names, arguments, versions and numbers in the report are used as written. Everything else is listed under `assumptions`.
2. **Installer defaults.** Where a report is silent about an add-on, its published chart or manifest is rendered with default values. The exact command is in `rendered_with`.
3. **Versions the report does not state.** An add-on chart is the newest release before the report. A Kubernetes version is the oldest minor still supported upstream on the day of the outage. An incident that uses better evidence says so.
4. **Which moment.** For a Kubernetes upgrade, the snapshot is the state before the step that failed. For an add-on upgrade, it is the cluster as the change would leave it, before any pod of the new version runs, and the target equals the current Kubernetes version.
5. **No node facts.** No report gives any, so none are invented.
6. **Left out.** Secrets, Helm hooks and the schemas of CRDs.

## How the outcomes will be decided

The rules are fixed here, before the run:

- **`detected`:** a finding names one of `trigger.objects` and is about the triggering change, under `trigger.category` when one is given. `counts_as_detected` says it in words.
- **Not detected:** the incident gets the label in `if_not_detected`. It changes only if the reason given there proves wrong, and the report then says so.
- `category: null` means that none of E1's scored categories fits the trigger.
- Findings that do not concern the trigger are listed but do not count either way.

## How it will be run

- KubePulse's code and `kb/` at commit `04e065d` (tag `kb-v1`), the versions E1 used, not the current `kb/`.
- `kubepulse analyze --snapshot DIR --current <run.current> --target <run.target> --include-readiness --format json`.
- Pluto, kubent and kubepug on the views of the same snapshot, with the commands of PREREG E1.5.
- Results are reported per incident with counts per label, and never pooled with the Tier 1 tables.

## Limits

- **Not blind.** The snapshots were written with the help of an AI assistant that had worked on the knowledge base. Quotes were checked word for word against the saved reports.
- **Old versions.** `kb-v1` covers upgrades to Kubernetes 1.24 and later. Seven incidents target older versions (H01 to H07), so a miss there says as much about the version range as about the kinds of check.
- **Thin reports.** H02 does not name the missing setting, H05 has no Calico version, H07's cause is the author's belief, and H08 names no versions.
