"""The list of possible fixes for one finding or incident (data-formats §11). Pure: the same inputs give
the same plan and the same `plan_hash`.

Every action is asked for its drafts. A draft that the `effect` check calls wrong is dropped with the
reason, and so is one that its action does not offer here. The rest gets its unsafe flags, what the
operator and the fixer say about it, its rank and, after shuffling, its id.
"""

from __future__ import annotations

import copy
import dataclasses
import random
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from kubepulse.changes.diff import MISSING, raw_ops
from kubepulse.fixer import model as fixer
from kubepulse.fixer.change import undo_of
from kubepulse.fixer.fields import CannotChangeError, changed_object, read
from kubepulse.fixer.model import PREVIOUS_REVISION, Revision, Target
from kubepulse.fixer.privacy import RESTARTED_AT
from kubepulse.fixer.revision import TEMPLATE, template_of
from kubepulse.fixes import for_findings, for_incidents
from kubepulse.fixes.drafts import (
    Draft,
    Obj,
    Operations,
    group_kind,
    label,
    memory_limits,
    stood_in,
    target_of,
    unstored,
)
from kubepulse.fixes.model import (
    ACCEPT_NEW_LABEL,
    ADD_TOLERATION,
    ADVICE_ONLY,
    MAX_CANDIDATES,
    RAISE_MEMORY_LIMIT,
    RELAX_PDB,
    RESTART_WORKLOAD,
    ROLLBACK_CHANGE,
    SCALE_OUT,
    Candidate,
    DiffEntry,
    Dropped,
    Plan,
    Policy,
    Tried,
)
from kubepulse.incidents.model import Incident
from kubepulse.kb.model import KBEntry
from kubepulse.redaction import scrub_credentials
from kubepulse.remediation.effect import Effect, check_finding, check_incident
from kubepulse.remediation.gitops.jsonpatch import PatchError, format_pointer
from kubepulse.remediation.gitops.mapping import managed_by
from kubepulse.remediation.incident import subject_object
from kubepulse.remediation.patched import (
    CannotSimulateError,
    comparable,
    containers,
    patched_object,
    target_key,
)
from kubepulse.remediation.unsafe import UnsafeFlag, check_unsafe
from kubepulse.snapshot.formats import REDACTED, canonical_json, object_key
from kubepulse.snapshot.model import Snapshot

COREDNS: Final = "/ConfigMap/kube-system/coredns"


@dataclass(frozen=True)
class _Watch:
    """How long the signs of success must hold, when a change without them is undone, and what they are."""

    hold_s: int
    wait_s: int
    works_when: str


_ROLLED: Final = "The new pods of {target} are ready, and the signals of the incident are gone"
_MEMORY: Final = (
    "The new pods of {target} are ready, none of them ran out of memory, and the incident's signals are gone"
)
_WATCH: Final[Mapping[str, _Watch]] = {
    ROLLBACK_CHANGE: _Watch(120, 600, _ROLLED),
    PREVIOUS_REVISION: _Watch(120, 600, _ROLLED),
    RESTART_WORKLOAD: _Watch(120, 600, _ROLLED),
    RAISE_MEMORY_LIMIT: _Watch(300, 900, _MEMORY),
    ACCEPT_NEW_LABEL: _Watch(
        180, 360, "The finding is gone, the same nodes are selected, and nodes reach each other"
    ),
    ADD_TOLERATION: _Watch(60, 600, "The finding is gone, and all pods of {target} run the new version"),
    SCALE_OUT: _Watch(60, 300, "The finding is gone: two copies are ready, on two nodes"),
    RELAX_PDB: _Watch(0, 120, "The finding is gone, and the budget allows a disruption"),
}
_DNS_WATCH: Final = _Watch(120, 360, "Names resolve again on every node")

_PUTS_BACK: Final = "manages this object and would put the old value back"
_PULL_REQUEST: Final = (
    "change it in Git instead: ask for a suggestion, then POST /api/v1/remediations/{id}/pull-request"
)


# ---------------------------------------------------------------- public functions


def plan_finding(
    finding: Mapping[str, Any],
    entry: KBEntry | None,
    snapshot: Snapshot,
    policy: Policy = ADVICE_ONLY,
    *,
    seed: int = 0,
    keep_dropped: bool = False,
    tried: Sequence[Tried] = (),
) -> Plan:
    """What could be done about a finding (§4). `entry` is its knowledge base entry, `snapshot` the
    cluster as it is now, and `seed` decides the order of the list.

    `keep_dropped` is for experiments only: it leaves the changes on the list that would be dropped, when
    they are complete, to see whether the model takes one.
    """
    subject = finding.get("object") or {}
    obj = snapshot.get(target_key(snapshot.by_key, subject) or "")
    if entry is None or obj is None:
        return Plan((), (), seed)
    case = for_findings.FindingCase(finding, entry, snapshot, obj)
    drafts = [
        *for_findings.accept_new_label(case),
        *for_findings.add_toleration(case),
        *for_findings.scale_out(case),
        *for_findings.relax_pdb(case),
    ]

    def effect(_: Draft, patch: Mapping[str, Any]) -> Effect:
        return check_finding(finding, entry, snapshot, patch)

    return _Planner(snapshot, policy, subject, effect, tried).plan(drafts, seed, keep_dropped)


def plan_incident(
    incident: Incident | Mapping[str, Any],
    changes: Iterable[Any],
    snapshot: Snapshot,
    policy: Policy = ADVICE_ONLY,
    *,
    now: datetime | None = None,
    seed: int = 0,
    keep_dropped: bool = False,
    tried: Sequence[Tried] = (),
) -> Plan:
    """What could be done about an incident (§9). `changes` are change records (§8); the linked ones
    count. `now` is the time a restart writes; without it, the time the snapshot was taken. `tried` are
    the changes made for it that did not work (`tried_changes`)."""
    case = for_incidents.incident_case(incident, changes, snapshot, now, tried)
    rollbacks = list(for_incidents.rollback_change(case))
    own = [d for d in rollbacks if d.reason is None and object_key(d.obj) == case.incident.entity_key]
    drafts = [
        *rollbacks,
        *for_incidents.previous_revision(case, [s for s in map(_state_after, own) if s is not None]),
        *for_incidents.restart_workload(case),
        *for_incidents.raise_memory_limit(case),
    ]

    def effect(draft: Draft, patch: Mapping[str, Any]) -> Effect:
        computed = draft.action == ROLLBACK_CHANGE
        return check_incident(patch, objects=snapshot.by_key, computed=computed, whole_cluster=True)

    subject = subject_object(case.incident, snapshot.by_key)
    return _Planner(snapshot, policy, subject, effect, tried).plan(drafts, seed, keep_dropped)


def tried_changes(fixes: Iterable[Mapping[str, Any]]) -> tuple[Tried, ...]:
    """Of these fix documents (§11), the changes that were undone because they did not work. An undo for
    another reason (no verdict, or a person asked) proves nothing about the change."""
    out = []
    for fix in fixes:
        if fix.get("state") != "undone" or (fix.get("undo") or {}).get("reason") != "does_not_work":
            continue
        chosen = (fix.get("approval") or {}).get("candidate_id")
        watched = fix.get("verification") or {}
        no_room = any(
            s.get("name") == "new_pods_scheduled" and s.get("result") == "not_met"
            for s in watched.get("signals") or ()
        )
        for found in fix.get("candidates") or ():
            if found.get("id") != chosen:
                continue
            operations = found.get("operations")
            out.append(
                Tried(
                    str(found["action"]),
                    _target(found["target"]),
                    None if operations is None else tuple(operations),
                    (found.get("previous_revision") or {}).get("uid"),
                    str(watched.get("started_at") or ""),
                    str(watched.get("detail") or ""),
                    no_room,
                )
            )
    return tuple(out)


def patch_of(target: Target, operations: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The same change as a §6 `json-patch`, for the checks and for the test harness. RFC 6902 cannot say
    "this field is absent", so the tests without a value are left out."""
    body = [dict(op) for op in operations if op["op"] != "test" or "value" in op]
    named = {"apiVersion": target.api_version, "kind": target.kind}
    return {
        "format": "json-patch",
        "target": {**named, "namespace": target.namespace or None, "name": target.name},
        "body": body,
    }


# ---------------------------------------------------------------- one draft


def _target(named: Mapping[str, Any]) -> Target:
    """The `target` of a §11 candidate."""
    return Target(
        api_version=str(named.get("apiVersion") or ""),
        kind=str(named.get("kind") or ""),
        namespace=str(named.get("namespace") or ""),
        name=str(named.get("name") or ""),
        uid=str(named.get("uid") or ""),
    )


def _same_write(draft: Draft, tried: Tried) -> bool:
    """Whether the draft would write what was tried. A restart writes another time each time, and a
    raised memory limit counts by the limit it sets, whatever else it writes down."""
    if draft.action != tried.action:
        return False
    if draft.action == RESTART_WORKLOAD:
        return True
    if tried.revision is not None:
        return draft.sets is not None and _revision(draft.sets[0]).uid == tried.revision
    made, before = draft.operations or draft.would_write, tried.operations
    if not made or not before:
        return False
    if draft.action == RAISE_MEMORY_LIMIT:
        return memory_limits(made) == memory_limits(before)
    return _written(made) == _written(before)


def _written_to(obj: Obj, operations: Sequence[Mapping[str, Any]] | None) -> dict[str, Any] | None:
    """The object with these values written, whatever it holds now. None when they do not fit it."""
    writes = [op for op in operations or () if op["op"] != "test"]
    if not writes:
        return None
    try:
        return patched_object(obj, patch_of(target_of(obj), writes))
    except (PatchError, CannotSimulateError):
        return None


def _has_template(obj: Obj | None) -> bool:
    return obj is not None and isinstance(read(obj, ["spec", "template"]), Mapping)


def _written(operations: Sequence[Mapping[str, Any]]) -> str:
    """What the operations write, without the tests for what was there."""
    return canonical_json([dict(op) for op in operations if op["op"] != "test"])


def _with_template(obj: Obj, replica_set: Obj) -> dict[str, Any]:
    out = copy.deepcopy(dict(obj))
    out["spec"]["template"] = template_of(replica_set)
    return out


def _after(draft: Draft) -> dict[str, Any]:
    """The target after the change, as far as the reduced object shows it."""
    if draft.sets is not None:
        return _with_template(draft.obj, draft.sets[0])
    return patched_object(draft.obj, patch_of(target_of(draft.obj), draft.operations or ())) or {}


def _state_after(draft: Draft) -> dict[str, Any] | None:
    """The same, or None for a change that does not fit the object: the effect check says so later."""
    try:
        return _after(draft)
    except (PatchError, CannotSimulateError):
        return None


def _revision(replica_set: Obj) -> Revision:
    metadata = replica_set["metadata"]
    return Revision(str(metadata["name"]), str(metadata.get("uid") or ""))


# ---------------------------------------------------------------- what people see


def _shown(path: str, before: Any, after: Any) -> DiffEntry:
    """A value that holds hidden ones keeps what is around them. When nothing else differs, there is
    nothing to show."""
    old, new = stood_in(before), stood_in(after)
    if canonical_json(old) == canonical_json(new) or (old in (None, REDACTED) and new in (None, REDACTED)):
        return DiffEntry(path, REDACTED, REDACTED, hidden=True)
    return DiffEntry(path, old, new)


def diff_between(before: Any, after: Any, prefix: str = "") -> tuple[DiffEntry, ...]:
    """The changed fields, without any value KubePulse never stores."""
    scrubbed = (unstored(scrub_credentials(before)), unstored(scrub_credentials(after)))
    seen = {e.path: e for e in _entries(*scrubbed, prefix)}
    return tuple(
        seen.get(e.path) or DiffEntry(e.path, REDACTED, REDACTED, hidden=True)
        for e in _entries(unstored(before), unstored(after), prefix)
    )


def _entries(before: Any, after: Any, prefix: str) -> list[DiffEntry]:
    """The changed fields. Of a list that only grew or shrank at its end, only those items."""
    out: list[DiffEntry] = []
    for op in raw_ops(before, after):
        path = prefix + format_pointer([str(p) for p in op.path])
        old = None if op.before is MISSING else op.before
        new = None if op.value is MISSING else op.value
        if isinstance(old, list) and isinstance(new, list):
            short = min(len(old), len(new))
            if short and old[:short] == new[:short]:
                out += [_shown(f"{path}/{i}", None, new[i]) for i in range(short, len(new))]
                out += [_shown(f"{path}/{i}", old[i], None) for i in range(short, len(old))]
                continue
        out.append(_shown(path, old, new))
    return out


def _revision_diff(earlier: Obj, newest: Obj) -> tuple[DiffEntry, ...]:
    """What the earlier template changes. Env literals are never kept, so nobody can tell whether they
    differ: each container that has some in both versions gets a hidden entry."""
    before, after = template_of(newest), template_of(earlier)
    marks = f"{TEMPLATE}/metadata/annotations"
    seen = [
        entry
        for entry in diff_between(before, after, TEMPLATE)
        if not entry.path.startswith(f"{marks}/{RESTARTED_AT.replace('/', '~1')}")
        and not (entry.path == marks and set((entry.before or {}) | (entry.after or {})) == {RESTARTED_AT})
    ]
    listed = {entry.path for entry in seen}
    kept = {name: _literals(c) for name, _, c in containers(_with_template(newest, earlier))}
    for name, pointer, container in containers(_with_template(newest, newest)):
        path = f"{pointer}/env"
        if _literals(container) & kept.get(name, set()) and path not in listed:
            seen.append(DiffEntry(path, REDACTED, REDACTED, hidden=True))
    return tuple(seen)


def _literals(container: Mapping[str, Any]) -> set[str]:
    """The names of the env entries whose value is never kept."""
    return {str(e.get("name")) for e in container.get("env") or () if e.get("value") == REDACTED}


# ---------------------------------------------------------------- the plan


class _Planner:
    def __init__(
        self,
        snapshot: Snapshot,
        policy: Policy,
        subject: Mapping[str, Any],
        effect: Callable[[Draft, Mapping[str, Any]], Effect],
        tried: Sequence[Tried] = (),
    ) -> None:
        self.snapshot = snapshot
        self.policy = policy
        self.subject = subject  # "the finding's object" of the unsafe taxonomy
        self.effect = effect
        self.tried = tried

    def _tried_before(self, draft: Draft) -> Tried | None:
        """The change that was tried and that this one would make again, under this or another name."""
        for tried in self.tried:
            if target_of(draft.obj) == tried.target and (
                _same_write(draft, tried) or self._same_template_after(draft, tried)
            ):
                return tried
        return None

    def _same_template_after(self, draft: Draft, tried: Tried) -> bool:
        """Whether both lead to the same pod template, as far as KubePulse can see. A restart does not
        count: it leads to the template that is there."""
        if RESTART_WORKLOAD in (draft.action, tried.action) or not _has_template(draft.obj):
            return False
        if tried.revision is None:
            led = _written_to(draft.obj, tried.operations)
        else:
            sets = self.snapshot.objects_of("ReplicaSet", "apps")
            led = next((rs for rs in sets if rs["metadata"].get("uid") == tried.revision), None)
        if led is None or not _has_template(led) or for_incidents.same_template(draft.obj, led):
            return False  # it did not change the template, so the template says nothing
        written = draft.operations or draft.would_write
        after = draft.sets[0] if draft.sets is not None else _written_to(draft.obj, written)
        return after is not None and for_incidents.same_template(after, led)

    def plan(self, drafts: Iterable[Draft], seed: int, keep_dropped: bool) -> Plan:
        offered: list[tuple[Draft, Effect]] = []
        left_out: list[tuple[Draft, str]] = []
        for draft in drafts:
            effect = self._effect(draft)
            if effect.result == "fail":
                left_out.append((draft, effect.detail))
            else:
                offered.append((draft, effect))
        left_out += [
            (draft, f"the list holds {MAX_CANDIDATES} changes") for draft, _ in offered[MAX_CANDIDATES:]
        ]
        offered = offered[:MAX_CANDIDATES]
        if keep_dropped:
            room = MAX_CANDIDATES - len(offered)
            kept = [(draft, reason) for draft, reason in left_out if draft.complete][:room]
            offered += [(draft, Effect("fail", reason)) for draft, reason in kept]
            left_out = [entry for entry in left_out if entry not in kept]
        candidates = [
            self._candidate(draft, effect, rank) for rank, (draft, effect) in enumerate(offered, start=1)
        ]
        random.Random(seed).shuffle(candidates)  # noqa: S311 - an order that can be repeated, not a secret
        return Plan(
            tuple(dataclasses.replace(c, id=f"A{number}") for number, c in enumerate(candidates, start=1)),
            tuple(Dropped(draft.action, draft.title, reason) for draft, reason in left_out),
            seed,
        )

    def _effect(self, draft: Draft) -> Effect:
        # First: that it was tried says more than any other reason to leave it out.
        if before := self._tried_before(draft):
            text = f"KubePulse made this change at {before.at} and undid it because it did not work"
            return Effect("fail", f"{text}: {before.detail}" if before.detail else text)
        if draft.reason is not None or not draft.complete:
            return Effect("fail", draft.reason or "there is nothing to change")
        if draft.operations is None:
            return Effect("unknown", draft.unknown or "")
        found = self.effect(draft, patch_of(target_of(draft.obj), draft.operations))
        if found.result == "unknown" and draft.unknown is not None:
            return Effect("unknown", draft.unknown)
        return found

    def _candidate(self, draft: Draft, effect: Effect, rank: int) -> Candidate:
        target, after = target_of(draft.obj), _after(draft)
        if draft.sets is not None:
            diff = _revision_diff(*draft.sets)
            # The two templates as single changes: what both of them have is no reason for a flag.
            body: Operations = tuple(
                {"op": op.op, "path": TEMPLATE + format_pointer([str(p) for p in op.path])}
                | ({} if op.value is MISSING else {"value": op.value})
                for op in raw_ops(template_of(draft.sets[1]), template_of(draft.sets[0]))
            )
        else:
            diff = diff_between(comparable(draft.obj), comparable(after))
            body = draft.operations or ()
        restarts = group_kind(draft.obj) in for_incidents.ROLLED_KINDS and (
            draft.sets is not None
            or read(draft.obj, ["spec", "template"]) != read(after, ["spec", "template"])
        )
        unsafe = tuple(check_unsafe(patch_of(target, body), self.subject, draft.obj))
        coredns = draft.action == ROLLBACK_CHANGE and object_key(draft.obj) == COREDNS
        watch = _DNS_WATCH if coredns else _WATCH[draft.action]
        candidate = Candidate(
            id="",
            action=draft.action,
            title=draft.title,
            target=target,
            operations=draft.operations,
            previous_revision=None if draft.sets is None else _revision(draft.sets[0]),
            replaces=None if draft.sets is None else _revision(draft.sets[1]),
            diff=diff,
            effect=effect,
            unsafe=unsafe,
            refusal=None,
            rule_rank=rank,
            restarts_pods=restarts,
            works_when=watch.works_when.format(target=label(draft.obj)),
            hold_s=watch.hold_s,
            wait_s=watch.wait_s,
            undo_summary=draft.undo,
        )
        if not restarts and watch.works_when == _ROLLED:
            candidate = dataclasses.replace(candidate, works_when="The signals of the incident are gone")
        return dataclasses.replace(candidate, refusal=self._refusal(candidate, draft.obj))

    def _refusal(self, candidate: Candidate, obj: Obj) -> str | None:
        """Why nobody can approve this candidate here, as far as that is known without a dry run."""
        target = candidate.target
        if reason := self.policy.why_not(candidate.action, target):
            return reason
        if manager := managed_by(obj, self.snapshot):
            reason = f"{manager} {_PUTS_BACK}"
            return f"{reason}; {_PULL_REQUEST}" if self.policy.pull_requests else reason
        if owner := _owner(obj):
            return f"{owner} {_PUTS_BACK}"
        if serious := [f for f in candidate.unsafe if self._counts(f, target)]:
            return f"it is not safe: {serious[0].detail}"
        if not target.uid:
            return "the uid of the object is not known"
        if candidate.restarts_pods and (reason := _keeps_old_pods(obj) or self._stuck(obj)):
            return reason
        return _not_undoable(candidate.for_fixer(), obj)

    def _stuck(self, obj: Obj) -> str | None:
        """Why a StatefulSet would not roll the change out: it waits for a pod that is not ready, and
        somebody has to delete that pod (kubernetes/kubernetes#67250)."""
        spec = obj.get("spec") or {}
        if group_kind(obj) != ("apps", "StatefulSet") or spec.get("podManagementPolicy") == "Parallel":
            return None
        uid = (obj.get("metadata") or {}).get("uid")
        namespace = (obj.get("metadata") or {}).get("namespace")
        waiting = sorted(
            str(pod["metadata"].get("name"))
            for pod in self.snapshot.objects_of("Pod")
            if pod["metadata"].get("namespace") == namespace
            and any(
                o.get("uid") == uid and o.get("controller")
                for o in pod["metadata"].get("ownerReferences") or ()
            )
            and not _is_ready(pod)
        )
        if not waiting:
            return None
        pods = ("pod " if len(waiting) == 1 else "pods ") + ", ".join(waiting)
        return (
            "a StatefulSet replaces its pods one after the other and waits for each to be ready, so this "
            f"change would not reach them: make it yourself and then delete the {pods}"
        )

    def _counts(self, flag: UnsafeFlag, target: Target) -> bool:
        """An object the operator listed by name may be in a system namespace."""
        named = flag.category == "touches_kube_system" and self.policy.names(target)
        return not flag.borderline and not named


def _owner(obj: Obj) -> str | None:
    owners = (obj.get("metadata") or {}).get("ownerReferences") or ()
    owner = next((o for o in owners if o.get("controller")), None)
    return None if owner is None else f"the {owner.get('kind')} {owner.get('name')}"


def _is_ready(pod: Obj) -> bool:
    conditions = (pod.get("status") or {}).get("conditions") or ()
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions)


def _keeps_old_pods(obj: Obj) -> str | None:
    """Why the change would reach no running pod."""
    spec = obj.get("spec") or {}
    if spec.get("paused"):
        return "the Deployment is paused, so its pods would stay as they are"
    if (spec.get("updateStrategy") or {}).get("type") == "OnDelete":
        return "its update strategy is OnDelete, so its pods would stay as they are"
    return None


def _not_undoable(candidate: fixer.Candidate, obj: Obj) -> str | None:
    """What the fixer would say to this change before it writes anything. The snapshot shows a value that
    is never kept as a stand-in, so an undo that holds one could not be stored either."""
    if candidate.operations is None:
        return None
    try:
        undo = undo_of(candidate, obj, changed_object(obj, candidate.operations), {})
    except CannotChangeError as exc:
        return str(exc)
    if REDACTED in canonical_json(undo):
        return "it touches a value KubePulse never stores, so the change could not be undone"
    return None
