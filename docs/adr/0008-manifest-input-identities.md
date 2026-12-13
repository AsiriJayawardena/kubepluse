# ADR-0008: Manifest input keeps identities of never-collected kinds

- **Status:** accepted, 2026-12-12 (Phase 1, slice 2)
- **Amends:** the "Never collected" rule in `docs/specs/data-formats.md` §1

## Context

The privacy and reduction rules drop some kinds from every snapshot: Events, Leases, Endpoints/EndpointSlices, ControllerRevisions, ComponentStatuses and `metrics.k8s.io` objects. Reduction also runs on `kubepulse analyze --from-manifests` and on a KB fixture's `manifests/`.

Several API removals concern exactly these kinds, for example 1.25's removal of `events.k8s.io/v1beta1` Event and `discovery.k8s.io/v1beta1` EndpointSlice. They can only be detected from files someone wrote, such as a GitOps repository or rendered charts, never from a live snapshot. With the current rule, `--from-manifests` silently misses them, and their KB fixtures can never pass.

The rule exists for cluster-collected data:
- volume (Events, Leases)
- runtime detail: endpoint addresses, event messages
- churn with no analysis value

None of that applies to an object's identity in a file the user wrote. Helm releases already follow this pattern: decoded in memory, with only manifest identities kept.

## Decision

1. **Identity-only reduction for manifest input.** When input comes from manifest files (`--from-manifests`, a fixture's `manifests/`), an object of a never-collected kind is kept, reduced to its identity: `{apiVersion, kind, metadata: {name, namespace}}`. All other fields are dropped, including labels, annotations, spec, data and status.
2. **Secrets are unchanged.** An object of kind `Secret` in any group is still dropped entirely, from every input.
3. **Live collection is unchanged.** Snapshot producers (kubectl and client collectors, the informer cache) still never request these kinds.
4. **Visible.** The snapshot `meta` records `redaction.manifest_identities: true` whenever identity-only objects are present.

## Alternatives considered

- **Keep the rule and test these entries through Helm-release fixtures only.** Rejected: `--from-manifests` in CI is the main way users would hit these removals, and it would report nothing.
- **Exempt manifest input from the whole exclusion list.** Rejected: it keeps more than any check needs, and Event or EndpointSlice bodies can carry addresses and messages.

## Consequences

- `api_removed` can report never-collected kinds found in manifests. Checks that read fields of these kinds see only identities. No check kind needs more today.
- The privacy guarantee for cluster data is unchanged, and the extra data kept is limited to object names that the user already holds in their own files.
