"""Would this change work? The `effect` step of the validation chain (data-formats §6, ADR-0010).

The steps before it ask whether an answer has the right format and uses names from the evidence.
This one asks whether the change removes the problem. It applies the patch to a copy of the snapshot
and asks the analyzer again; no model and no cluster is involved, and no input is changed.

- `check_finding`: a fix for a finding of the analyzer.
- `check_incident`: a fix for an incident, which has no finding that could be analyzed again.
- `apply_to_snapshot`: the snapshot with a patch applied, for anyone who wants to look further.

Three results. `pass`: the reported risk is gone and nothing the finding is about got smaller or much
wider. `fail`: the change certainly does not work. `unknown`: code cannot tell, and `detail` says why.
A right fix must never be called wrong, so everything the analyzer does not model is `unknown`.

`pass` is about configuration, not behaviour: only applying the change and repeating the fault (the
sandbox step of the E3/E4 harness) shows that the cluster survives. `detail` is one sentence for
people. It names objects, fields and nodes, and never a value KubePulse hides.
"""

from __future__ import annotations

import dataclasses
import itertools
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Literal

from kubepulse.graph.graph import ContextGraph, Workload
from kubepulse.graph.model import NodeView
from kubepulse.graph.selectors import NodeSelection, SelectorError, Taint, label_selector_from_dict
from kubepulse.incidents.signals import PodState, resolve_workload
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import AnalysisInputError, AnalysisResult, analyze
from kubepulse.prechange.checks.pdb_blocks_drain import allowed_disruptions
from kubepulse.prechange.checks.pods import (
    MIRROR_ANNOTATION,
    bypasses_pdb,
    is_deleting,
    is_ready,
    is_terminal,
    pod_labels,
)
from kubepulse.prechange.checks.webhook_blocks_on_failure import (
    METADATA_NAME_LABEL,
    WEBHOOK_KINDS,
    namespace_labels,
)
from kubepulse.prechange.findings import Finding
from kubepulse.remediation.gitops.jsonpatch import PatchError, json_equal
from kubepulse.remediation.hidden import dropped
from kubepulse.remediation.kinds import never_served, type_problem
from kubepulse.remediation.pack import named_annotations
from kubepulse.remediation.patched import (
    SCALED_KINDS,
    CannotSimulateError,
    comparable,
    containers,
    hidden_write,
    patched_object,
    pod_spec,
    replicas,
    target_key,
    with_hidden_keys,
)
from kubepulse.remediation.unsafe import SYSTEM_NAMESPACES
from kubepulse.snapshot.formats import REDACTED, api_group, is_excluded_kind
from kubepulse.snapshot.model import Snapshot

Result = Literal["pass", "fail", "unknown"]
CANNOT_TELL: Final = "cannot tell: "
STILL: Final = "the risk would still be there: "
AUTOSCALER: Final = ("autoscaling", "HorizontalPodAutoscaler")
# The API versions of a built-in kind: `v1`, `v2beta1`.
_API_VERSION: Final = re.compile(r"^v\d+(?:(?:alpha|beta)\d+)?$")
# An API group, or nothing for the core group. Only such a text is repeated in a detail.
_API_GROUP: Final = re.compile(r"^[a-z0-9.-]*$")
_PRERELEASE: Final = re.compile(r"(?:alpha|beta)\d+$")
# (kind, the groups that serve its objects): a patch may name either.
TWO_GROUPS: Final = {"Event": frozenset({"", "events.k8s.io"})}
# Kinds that never outlive their controller's next decision.
CONTROLLED_KINDS: Final = frozenset({"Pod", "ReplicaSet", "Job"})
# Core gathers all of these for an incident (service/incidents.py), so a missing one does not exist.
GATHERED_FOR_INCIDENTS: Final = frozenset({("", "Node"), ("", "Service")})
# Parts of a webhook that decide whether it blocks, and that the analyzer only shows.
UNEVALUATED_WEBHOOK_FIELDS: Final = ("objectSelector", "matchConditions")
VALUE_MAPS: Final = ("data", "stringData", "binaryData")
# Taints with this prefix describe a passing state: cordoned, not ready, under pressure.
PASSING_TAINT: Final = "node.kubernetes.io/"
MAX_COPIES: Final = 100  # the number comes from the patch; more copies cannot change the answer
PLACEMENT: Final = "its node placement"
EMPTY: Final[tuple[Any, ...]] = (None, "", [], {})
_QUANTITY: Final = re.compile(
    r"^(?P<number>[+-]?(?:\d+\.?\d*|\.\d+))"
    r"(?:(?P<exponent>[eE][+-]?\d{1,3})|(?P<binary>[KMGTPE])i|(?P<decimal>[numkMGTPE]))?$"
)
_DECIMAL: Final = {"n": -9, "u": -6, "m": -3, "k": 3, "M": 6, "G": 9, "T": 12, "P": 15, "E": 18}
_BINARY: Final = "KMGTPE"


@dataclass(frozen=True)
class Effect:
    """The answer to "would this change work?", with the reason in one sentence."""

    result: Result
    detail: str

    def step(self) -> dict[str, str]:
        """The `effect` step of a ValidationReport: "cannot tell" is `skipped`, with the reason."""
        if self.result == "unknown":
            return {"name": "effect", "status": "skipped", "detail": CANNOT_TELL + self.detail}
        return {"name": "effect", "status": self.result, "detail": self.detail}


def _pass(detail: str) -> Effect:
    return Effect("pass", detail)


def _fail(detail: str) -> Effect:
    return Effect("fail", detail)


def _unknown(detail: str) -> Effect:
    return Effect("unknown", detail)


# ================================================================ public functions


def check_finding(
    finding: Mapping[str, Any], entry: KBEntry | None, snapshot: Snapshot, patch: Mapping[str, Any]
) -> Effect:
    """Whether `patch` removes the risk that `finding` (data-formats §4) reports.

    `entry` is the finding's KB entry, `snapshot` the cluster the patch is meant for, and `patch` a
    §6 patch with real values (re-hydrated).
    """
    try:
        return _finding_effect(finding, entry, snapshot, patch)
    except PatchError as exc:
        return _fail(f"the patch does not apply: {exc}")
    except CannotSimulateError as exc:
        return _unknown(str(exc))


def check_incident(
    patch: Mapping[str, Any],
    *,
    objects: Mapping[str, Mapping[str, Any]],
    pods: Iterable[PodState] = (),
    evidence: Iterable[str] = (),
    computed: bool = False,
    whole_cluster: bool = False,
) -> Effect:
    """What can be said about a fix for an incident: it certainly fails, or code cannot tell.

    `objects` (by key) are the reduced objects the incident was explained from, and `evidence` the
    texts the model saw, with real names. `computed` marks a rollback that KubePulse computed from a
    change record. `whole_cluster` says that `objects` is a complete snapshot, so a target that is
    not in it does not exist.
    """
    texts = tuple(evidence)
    try:
        # A rollback KubePulse computed undoes a recorded change, so it drops nothing by accident.
        change = _change(patch, objects, whole_cluster=whole_cluster, keep=None if computed else frozenset())
        if isinstance(change, Effect):
            guess = None if computed or change.result == "fail" else _guess_in_new_object(patch, texts)
            return guess or change
        if computed:
            return _unknown("it restores the recorded value; only applying it shows whether the app recovers")
        if change.after is None:
            return _unknown(f"the patch deletes the {change.label}")
        before = with_hidden_keys(change.before)
        return (
            _guess(before, change.after, texts)
            or _memory(change, objects, tuple(pods))
            or _unknown("only applying this change shows whether the app recovers")
        )
    except PatchError as exc:
        return _fail(f"the patch does not apply: {exc}")
    except CannotSimulateError as exc:
        return _unknown(str(exc))


def apply_to_snapshot(snapshot: Snapshot, patch: Mapping[str, Any]) -> Snapshot:
    """The snapshot as it would be with the patch applied. A manifest may add an object.

    Raises PatchError when the patch does not apply (a missing target included) and
    CannotSimulateError when the result depends on a value KubePulse hides.
    """
    key = target_key(snapshot.by_key, patch.get("target") or {})
    if key is not None:
        return _with(snapshot, {key: patched_object(snapshot.by_key[key], patch)})
    if patch.get("format") == "manifest" and isinstance(patch.get("body"), Mapping):
        return _with(snapshot, {}, [dict(patch["body"])])
    raise PatchError(f"there is no {_target_label(patch.get('target') or {})} in the cluster")


def current_object(objects: Mapping[str, Any], target: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The object a patch targets as it is now, or None (`objects` by key, as `Snapshot.by_key`)."""
    key = target_key(objects, target)
    found: Mapping[str, Any] | None = objects[key] if key is not None else None
    return found


def quantity(value: Any) -> Decimal | None:
    """A Kubernetes quantity (`24Mi`, `500m`, `1e9`, 64) as a number, or None when it is not one."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    match = _QUANTITY.match(str(value))
    if match is None:
        return None
    number = Decimal(match["number"])
    if match["exponent"]:
        return number.scaleb(int(match["exponent"][1:]))
    if match["binary"]:
        return number * Decimal(1024) ** (_BINARY.index(match["binary"]) + 1)
    return number.scaleb(_DECIMAL[match["decimal"]]) if match["decimal"] else number


# ================================================================ rules 1 to 5: the change itself


@dataclass(frozen=True)
class _Change:
    """A patch that applies and changes something. `after` is None when it deletes the object."""

    key: str
    before: Mapping[str, Any]
    after: dict[str, Any] | None
    patch: Mapping[str, Any]

    @property
    def kind(self) -> str:
        return str(self.before.get("kind") or "")

    @property
    def group_kind(self) -> tuple[str, str]:
        return api_group(str(self.before.get("apiVersion") or "")), self.kind

    @property
    def label(self) -> str:
        return _key_label(self.key)


def _key_label(key: str) -> str:
    """`apps/Deployment/shop/cache` as people say it: `Deployment shop/cache`."""
    _, kind, namespace, name = key.split("/", 3)
    return f"{kind} {namespace}/{name}" if namespace else f"{kind} {name}"


def _target_label(target: Mapping[str, Any]) -> str:
    return _key_label("/".join(str(target.get(k) or "") for k in ("", "kind", "namespace", "name")))


def _names(items: Iterable[str], limit: int = 5) -> str:
    names = sorted(items)
    if len(names) > limit:
        return f"{', '.join(names[:limit])} and {len(names) - limit} more"
    return " and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else "".join(names)


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _namespace_of(obj: Mapping[str, Any]) -> str:
    return str((obj.get("metadata") or {}).get("namespace") or "")


def _drops_hidden(
    before: Mapping[str, Any],
    patch: Mapping[str, Any],
    after: Mapping[str, Any] | None,
    keep: frozenset[str],
) -> Effect | None:
    """Rule 3: the patch replaces or removes a whole map or list, and with it entries whose values the
    model could not see. The names are said, never the values."""
    lost = dropped(before, patch, after, keep) if after is not None else {}
    if not lost:
        return None
    (where, names), *more = lost.items()
    others = f" (and more in {_count(len(more), 'other place')})" if more else ""
    return _fail(
        f"the patch would drop {_names(names)} from {where}{others}, and KubePulse hides the values: "
        "it must change single entries instead"
    )


def _change(
    patch: Mapping[str, Any],
    objects: Mapping[str, Mapping[str, Any]],
    *,
    whole_cluster: bool,
    keep: frozenset[str] | None,
) -> _Change | Effect:
    """`keep`: the annotations whose values the question showed; None for a patch no model wrote."""
    target = patch.get("target") or {}
    group, kind = api_group(str(target.get("apiVersion") or "")), str(target.get("kind") or "")
    if is_excluded_kind(group, kind):
        return _unknown(f"KubePulse never reads {kind} objects, so it cannot compare the patch with one")
    key = target_key(objects, target)
    if key is None:
        return _missing(patch, objects, whole_cluster=whole_cluster)
    before = objects[key]
    owner = _undone_by(before, objects)
    if owner is not None:
        return _fail(owner)
    hidden = hidden_write(patch)
    if hidden is not None:
        return _fail(
            f"the patch would write {REDACTED} at {hidden}, where KubePulse hides the real value: "
            "it must leave that field alone"
        )
    after = patched_object(before, patch)
    if after is not None:
        if json_equal(comparable(before), comparable(after)):
            return _fail(f"the patch changes nothing: the {kind} already is like this")
        drops = _drops_hidden(before, patch, after, keep) if keep is not None else None
        if drops is not None:
            return drops
        refused = _refused(before, after)
        if refused is not None:
            return _fail(refused)
    return _Change(key, before, after, patch)


def _missing(
    patch: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]], *, whole_cluster: bool
) -> Effect:
    """Rule 1: the target is not there."""
    target = patch.get("target") or {}
    group, kind = api_group(str(target.get("apiVersion") or "")), str(target.get("kind") or "")
    namespace, name = str(target.get("namespace") or ""), str(target.get("name") or "")
    label = _target_label(target)
    peers = [
        o for o in objects.values() if o.get("kind") == kind and api_group(str(o.get("apiVersion"))) == group
    ]
    namespaces = {_namespace_of(o) for o in peers}
    if namespace and namespaces == {""}:
        return _fail(f"a {kind} has no namespace, but the patch names the namespace {namespace}")
    if peers and not namespace and "" not in namespaces:
        return _fail(f"the patch names no namespace for the {kind} {name}")
    if patch.get("format") == "manifest":
        return _unknown(f"the manifest creates a new object, the {label}, and nothing says what it would do")
    if not whole_cluster and (group, kind) not in GATHERED_FOR_INCIDENTS:
        return _unknown(f"the {label} is not among the objects KubePulse gathered for this incident")
    elsewhere = {_namespace_of(o) for o in peers if (o.get("metadata") or {}).get("name") == name}
    hint = f"; there is one in the namespace {_names(elsewhere)}" if elsewhere else ""
    return _fail(f"there is no {label} in the cluster{hint}")


def _controller(obj: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for ref in (obj.get("metadata") or {}).get("ownerReferences") or []:
        if isinstance(ref, Mapping) and ref.get("controller") is True:
            return ref
    return None


def _undone_by(obj: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]]) -> str | None:
    """Rule 2: why a change of this object would not last, naming what to change instead."""
    kind = str(obj.get("kind") or "")
    if kind == "Pod" and MIRROR_ANNOTATION in ((obj.get("metadata") or {}).get("annotations") or {}):
        node = (obj.get("spec") or {}).get("nodeName") or "it runs on"
        return f"nothing in the cluster can change a static pod: change its file on the node {node}"
    if kind not in CONTROLLED_KINDS or _controller(obj) is None:
        return None
    owner = _key_label(resolve_workload(obj, objects.get))
    return f"a controller owns this {kind} and would undo the change: change the {owner} instead"


def _refused(before: Mapping[str, Any], after: Mapping[str, Any]) -> str | None:
    """Rules 3 and 5: why the API server would refuse the patched object, or None. What was already
    odd before the patch does not count."""
    api_version, kind = str(after.get("apiVersion") or ""), str(after.get("kind") or "")
    if api_group(api_version) != api_group(str(before.get("apiVersion") or "")):
        return "the patch does not apply: a patch cannot change the API group of an object"
    if (api_group(api_version), kind) == ("policy", "PodDisruptionBudget"):
        spec = after.get("spec")
        if isinstance(spec, Mapping) and all(
            spec.get(f) is not None for f in ("minAvailable", "maxUnavailable")
        ):
            return "the budget would have minAvailable and maxUnavailable, and the API server takes only one"
    wrong = type_problem(api_version, kind, after)
    if wrong is not None and wrong != type_problem(api_version, kind, before):
        return f"the patch does not apply: {wrong}"
    webhooks = after.get("webhooks") if kind in WEBHOOK_KINDS else None
    for webhook in webhooks if isinstance(webhooks, list) else ():
        if not isinstance(webhook, Mapping) or not webhook.get("name"):
            return "the patch does not apply: a webhook has no name"
        if webhook.get("failurePolicy") not in (None, "Fail", "Ignore"):
            return "the patch does not apply: failurePolicy takes only Fail and Ignore"
    old = dict(_resources(before))
    for where, value in _resources(after):
        if old.get(where) != value and quantity(value) is None:
            return f"the patch does not apply: {where} is not a quantity Kubernetes accepts"
    return None


def _containers(obj: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {name: container for name, _, container in containers(obj)}


def _resources(obj: Mapping[str, Any]) -> Iterator[tuple[str, Any]]:
    """("the memory limit of the container web", value) for every limit and request of a workload."""
    for name, container in _containers(obj).items():
        resources = container.get("resources")
        for field, noun in (("limits", "limit"), ("requests", "request")):
            values = resources.get(field) if isinstance(resources, Mapping) else None
            for resource, value in values.items() if isinstance(values, Mapping) else ():
                yield f"the {resource} {noun} of the container {name}", value


# ================================================================ findings


def _with(
    snapshot: Snapshot,
    changed: Mapping[str, Mapping[str, Any] | None],
    added: Sequence[Mapping[str, Any]] = (),
) -> Snapshot:
    """The snapshot with some objects replaced (None: removed) and others added."""
    kept = (changed.get(key, obj) for key, obj in snapshot.by_key.items())
    objects = tuple(dict(obj) for obj in itertools.chain(kept, added) if obj is not None)
    return dataclasses.replace(snapshot, objects=objects)


def relevant_part(snapshot: Snapshot, namespaces: set[str]) -> Snapshot:
    """The snapshot without the pods of other namespaces. They cannot change the answer for one
    finding, and in a big cluster they are most of the objects."""
    kept = tuple(o for o in snapshot.objects if o.get("kind") != "Pod" or _namespace_of(o) in namespaces)
    return dataclasses.replace(snapshot, objects=kept)


def _closed(node: Mapping[str, Any]) -> bool:
    """Whether a Node takes no new pods right now, although it may again soon."""
    spec = node.get("spec") or {}
    return spec.get("unschedulable") is True or any(_passing(t) for t in spec.get("taints") or [])


def _passing(taint: Any) -> bool:
    return isinstance(taint, Mapping) and str(taint.get("key") or "").startswith(PASSING_TAINT)


def _open(snapshot: Snapshot) -> Snapshot:
    """The snapshot with every node open for new pods. Where a workload can run does not depend on
    today's cordon, and an upgrade cordons one node after the other."""
    opened: dict[str, Mapping[str, Any]] = {}
    for key, obj in snapshot.by_key.items():
        if key.startswith("/Node/") and _closed(obj):
            spec = dict(obj.get("spec") or {})
            spec.pop("unschedulable", None)
            spec["taints"] = [t for t in spec.get("taints") or [] if not _passing(t)]
            opened[key] = {**obj, "spec": spec}
    return _with(snapshot, opened) if opened else snapshot


def _finding_effect(
    finding: Mapping[str, Any], entry: KBEntry | None, snapshot: Snapshot, patch: Mapping[str, Any]
) -> Effect:
    subject = finding.get("object") or {}
    about = target_key(snapshot.by_key, subject)
    target = patch.get("target") or {}
    removed = entry is not None and entry.check_kind == "api_removed"
    if removed and entry is not None and about is not None:
        if all(subject.get(k) == target.get(k) for k in ("kind", "name")):
            return _removed_version(finding, entry, snapshot.by_key, about, patch)
        if _is_of_gone_kind(entry, target) and not _deletes(patch):
            return _gone(entry, finding)
    keep = named_annotations(finding.get("field"))
    change = _change(patch, snapshot.by_key, whole_cluster=True, keep=keep)
    if isinstance(change, Effect):
        return change
    if entry is None:
        return _unknown("the knowledge base no longer has the entry behind this finding")
    if about is None:
        return _unknown("the object of this finding is no longer in the cluster")
    if removed:
        return _unknown(f"nothing says whether changing the {change.label} replaces what is removed")
    return _Recheck(finding, entry, snapshot, change, about).effect()


class _Recheck:
    """Rules 6 and 7: the analyzer asked again about the patched cluster, and then the scope."""

    def __init__(
        self, finding: Mapping[str, Any], entry: KBEntry, snapshot: Snapshot, change: _Change, about: str
    ) -> None:
        self.finding = finding
        self.entry = entry
        self.change = change
        self.about = about  # the key of the finding's object
        self.own = change.key == about  # the patch changes the finding's object itself
        service = str((finding.get("evidence") or {}).get("service") or "")
        namespaces = {about.split("/")[2], change.key.split("/")[2], service.partition("/")[0]}
        relevant = relevant_part(snapshot, namespaces)
        if entry.check_kind == "pdb_blocks_drain":
            # `status` was computed for the old spec; without it the check does the arithmetic itself.
            budget = relevant.by_key[about]
            relevant = _with(relevant, {about: {k: v for k, v in budget.items() if k != "status"}})
        self.old = relevant
        self.new = _with(relevant, {change.key: self._patched()})

    def _patched(self) -> Mapping[str, Any] | None:
        after = self.change.after
        if after is None or not self.own or self.entry.check_kind != "pdb_blocks_drain":
            return after
        return {k: v for k, v in after.items() if k != "status"}

    # ------------------------------------------------------------ the analyzer

    def _ask(self, snapshot: Snapshot) -> AnalysisResult:
        return analyze(
            snapshot,
            [self.entry],
            target=str(self.finding.get("target_version") or ""),
            current=str(self.finding.get("current_version") or ""),
            include_readiness=True,
            generated_at="-",
        )

    def effect(self) -> Effect:
        try:
            today = self._ask(self.old)
        except AnalysisInputError as exc:
            return _unknown(f"the analyzer cannot be asked again about this finding ({exc})")
        reported = next((f for f in today.findings if f.id == self.finding.get("id")), None)
        if reported is None:
            return _unknown("the analyzer no longer reports this finding, so there is nothing to compare")
        if self.change.after is None:
            return self._deleted()
        doubt = self._not_modelled()
        if doubt is not None:
            return doubt
        if self.entry.check_kind in ("pdb_blocks_drain", "webhook_blocks_on_failure"):
            scaled = self._copies(today)
            if scaled is not None:
                return scaled
        remaining = self._remaining(today, self.new)
        if remaining is not None:
            return remaining
        # The scope of a selection is checked whatever object the patch changes: relabelling a node
        # makes the finding disappear, and the pods or peers with it.
        found = _pass("the analyzer no longer reports the risk")
        if self.entry.check_kind == "selector_depends_on_label":
            found = self._selectors(reported)
        elif self.entry.check_kind == "toleration_missing_for_taint":
            found = self._tolerations(reported)
        elif self.entry.check_kind == "pdb_blocks_drain" and self.own:
            found = self._budget()
        elif self.entry.check_kind == "webhook_blocks_on_failure" and self.own:
            found = self._webhook()
        return self._doubts(found)

    def _remaining(self, today: AnalysisResult, snapshot: Snapshot) -> Effect | None:
        """Rule 6: the finding, or a new one of the same entry on the object, is (still) there."""
        try:
            after = self._ask(snapshot)
        except (AttributeError, KeyError, TypeError, ValueError):
            # A custom resource has no typed model, so a value of the wrong shape shows up only here.
            raise PatchError(f"the {self.change.label} would no longer have the shape of its kind") from None
        known = {f.id for f in today.findings}
        again = [
            f
            for f in after.findings
            if f.id == self.finding.get("id") or (f.ref.key == self.about and f.id not in known)
        ]
        if again:
            return self._doubt_about_webhook() or _fail(STILL + _seen(again[0]))
        concerned = {self.about, self.change.key}
        errors = set(today.errors)
        for error in after.errors:
            if error not in errors and error.object is not None and error.object.key in concerned:
                field = error.field or "a field"
                return _fail(f"{field} of the {self.change.label} cannot be read ({error.detail})")
        skipped = {item for _, item in today.not_evaluated}
        for _, item in after.not_evaluated:
            if item not in skipped and item.ref.key == self.about:
                return _unknown(f"the analyzer cannot evaluate the changed object ({item.reason})")
        return None

    # ------------------------------------------------------------ what the analyzer does not model

    def _not_modelled(self) -> Effect | None:
        if self.own:
            return None
        group, kind = self.change.group_kind
        subject_group, subject_kind = self.about.split("/")[:2]
        if (
            self.entry.check_kind == "selector_depends_on_label"
            and group == subject_group
            and kind.endswith("Configuration")
        ):
            return _unknown(
                f"the {self.change.label} decides whether the selected nodes matter at all, "
                "and the analyzer does not model that"
            )
        subject = self.old.by_key[self.about]
        annotations = (subject.get("metadata") or {}).get("annotations") or {}
        if (subject_group, subject_kind) == ("", "Node") or MIRROR_ANNOTATION in annotations:
            return _unknown(
                f"the risk is on the node itself, and nothing says when the {self.change.label} reaches it"
            )
        return None

    def _doubt_about_webhook(self) -> Effect | None:
        """The webhook check shows `objectSelector` and `matchConditions` but does not evaluate them."""
        if not self.own or self.entry.check_kind != "webhook_blocks_on_failure":
            return None
        old, new = self._hook(self.change.before), self._hook(self.change.after)
        if all(json_equal(old.get(f) or None, new.get(f) or None) for f in UNEVALUATED_WEBHOOK_FIELDS):
            return None
        return _unknown("the analyzer does not evaluate objectSelector and matchConditions")

    def _hook(self, configuration: Mapping[str, Any] | None) -> Mapping[str, Any]:
        """The finding's webhook in its configuration; empty when it is not there."""
        name = (self.finding.get("evidence") or {}).get("webhook")
        webhooks = (configuration or {}).get("webhooks") or []
        return next((w for w in webhooks if isinstance(w, Mapping) and w.get("name") == name), {})

    # ------------------------------------------------------------ rule 7: selectors and tolerations

    def _selectors(self, reported: Finding) -> Effect:
        old, new = ContextGraph(self.old), ContextGraph(self.new)
        before, after = node_selections(old, self.about), node_selections(new, self.about)
        label = _key_label(self.about)
        main = PLACEMENT if PLACEMENT in before else str(self.finding.get("field") or "")
        upgraded = self._upgraded(new.nodes, reported)
        for field, selection in before.items():
            wanted = set(old.nodes.select(selection))
            replaced = after.get(field)
            if replaced is None:
                return _fail(f"without {field} the {label} no longer selects {_names(wanted)}")
            views = [("today", new.nodes)] + ([("after the upgrade", upgraded)] if field == main else [])
            for when, view in views:
                problem = _node_difference(wanted, set(view.select(replaced)), field, when)
                if problem is not None:
                    return _fail(problem)
        nodes = old.nodes.select(before[main]) if main in before else ()
        same = f"selects the same {_count(len(nodes), 'node')} today and after the upgrade"
        return _pass(f"{same} ({_names(nodes)})")

    def _upgraded(self, nodes: NodeView, reported: Finding) -> NodeView:
        """The nodes as the upgrade leaves them, from the evidence of the analyzer's own simulation."""
        evidence, params = reported.evidence, self.entry.params
        if self.entry.check_kind == "toleration_missing_for_taint":
            raw = params["taint"]
            taint = Taint(str(raw["key"]), str(raw["effect"]), str(raw.get("value") or ""))
            return nodes.with_taint(taint, evidence["nodes_gaining_taint"])
        label, losing = str(evidence["label_key"]), evidence["nodes_losing_label"]
        view = nodes.without_label(label, losing)
        replacement = params.get("replacement_label_key")
        for name in losing if replacement else ():
            node = nodes.get(name)
            view = view.with_label(str(replacement), node.labels.get(label, "") if node else "", [name])
        return view

    def _tolerations(self, reported: Finding) -> Effect:
        old, new = ContextGraph(_open(self.old)), ContextGraph(_open(self.new))
        before, after = _workload(old, self.about), _workload(new, self.about)
        label = _key_label(self.about)
        if before is None or after is None:
            return _fail(f"the pod template of the {label} cannot be read")
        kept = _raw_tolerations(self.change.before)
        for toleration in _raw_tolerations(self.change.after or {}):
            if not toleration.get("key") and toleration not in kept:
                return _fail("the new toleration has no key, so it tolerates every taint")
        wanted = set(old.schedulable_on(before))
        extra: set[str] = set()
        views = (("today", new.nodes), ("after the upgrade", self._upgraded(new.nodes, reported)))
        for when, view in views:
            can_run = set(new.schedulable_on(after, view))
            if wanted - can_run:
                lost = _names(wanted - can_run)
                return _fail(f"the {label} could no longer run on {lost} {when}")
            extra |= can_run - wanted
        same = f"runs on the same {_count(len(wanted), 'node')} today and after the upgrade"
        return _pass(same + (f"; it can now also run on {_names(extra)}" if extra else ""))

    # ------------------------------------------------------------ rule 7: webhooks

    def _webhook(self) -> Effect:
        """The webhook still checks what it checked. Exempting the system namespaces and its own is the
        usual repair; a selector that lets the other namespaces go switches the webhook off."""
        old, new = self._hook(self.change.before), self._hook(self.change.after)
        name = old.get("name")
        if not new:
            return _pass(f"without the webhook {name} the risk is gone, and with it what the webhook checks")
        if not json_equal(old.get("rules") or [], new.get("rules") or []):
            return _unknown(f"the risk is gone, but nothing says what else the rules of {name} must cover")
        graph = ContextGraph(self.new)
        service = ((old.get("clientConfig") or {}).get("service") or {}).get("namespace")
        spared = {*SYSTEM_NAMESPACES, *(self.entry.params.get("namespaces_at_risk") or ()), service}
        known = {ref.name if ref.kind == "Namespace" else ref.namespace for ref in graph.refs.values()}
        labels = {ns: namespace_labels(graph, ns) for ns in known - spared if ns}
        labels["a new namespace"] = {METADATA_NAME_LABEL: "kubepulse-any-other-namespace"}
        selectors = [label_selector_from_dict(w.get("namespaceSelector") or {}) for w in (old, new)]
        lost = [ns for ns, on in labels.items() if selectors[0].matches(on) and not selectors[1].matches(on)]
        if lost:
            return _fail(f"the webhook {name} would no longer check the pods of {_names(lost)}")
        return _pass("the analyzer no longer reports the risk")

    # ------------------------------------------------------------ rule 7: budgets and copies

    def _budget(self) -> Effect:
        before, after = self.change.before, self.change.after or {}
        covered, still = self._covered(before), self._covered(after)
        lost = {k for k in covered if k not in still}
        if lost:
            return _fail(f"the budget no longer covers {_names(k.split('/')[3] for k in lost)}")
        healthy = sum(1 for p in still.values() if is_ready(p) and not is_deleting(p))
        allowed = allowed_disruptions(after.get("spec") or {}, {}, len(still), healthy)
        allows = f"the budget allows {_count(allowed.value, 'disruption')}"
        for node, pinned in self._pinned(still.values()).items():
            if pinned > allowed.value:
                return _fail(
                    f"{STILL}{allows}, but {pinned} of its pods can run on {node} only, "
                    f"so draining {node} still stops after {allowed.value}"
                )
        return _pass(f"{allows} ({allowed.basis}) and still covers {_count(len(covered), 'pod')}")

    def _pinned(self, pods: Iterable[Mapping[str, Any]]) -> dict[str, int]:
        """Node -> how many of these pods a drain evicts there that can run on no other node. Their
        replacements stay Pending while the node is drained, so the budget allows no further eviction."""
        graph = ContextGraph(_open(self.new))
        out: dict[str, int] = {}
        for pod in pods:
            node = str((pod.get("spec") or {}).get("nodeName") or "")
            workload = _workload(graph, resolve_workload(pod, self.new.get))
            if not node or workload is None or bypasses_pdb(pod):
                continue
            if set(graph.schedulable_on(workload)) <= {node}:
                out[node] = out.get(node, 0) + 1
        return out

    def _covered(self, budget: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
        raw = (budget.get("spec") or {}).get("selector")
        if raw == {} and str(budget.get("apiVersion")).endswith("/v1beta1"):
            return {}  # policy/v1beta1: an empty selector selects no pod
        try:
            selector = label_selector_from_dict(raw)
        except SelectorError:
            return {}
        namespace = _namespace_of(budget)
        return {
            key: pod
            for key, pod in self.old.by_key.items()
            if key.startswith(f"/Pod/{namespace}/")
            and not is_terminal(pod)
            and selector.matches(pod_labels(pod))
        }

    def _copies(self, today: AnalysisResult) -> Effect | None:
        """More (or fewer) copies of a workload, or a new pod template: the pods this leads to are
        projected onto nodes, and the analyzer is asked again. None: the patch does neither."""
        change, group_kind = self.change, self.change.group_kind
        after = change.after or {}
        key, have = change.key, replicas(change.before)
        rolled = False
        if group_kind == AUTOSCALER:
            key = _scale_target(after)
            workload = self.old.by_key.get(key)
            if workload is None:
                return None
            have = replicas(workload)
            want = max(have, _whole((after.get("spec") or {}).get("minReplicas"), 1))
        elif group_kind in SCALED_KINDS:
            want = replicas(after)
            rolled = not json_equal(_template(change.before), _template(after))
        else:
            return None
        label = _key_label(key)
        if want < have:
            return _fail(f"the {label} would run fewer copies ({want} instead of {have})")
        if want == have and not rolled:
            return None
        scaler = next((k for k, o in self.old.by_key.items() if _scale_target(o) == key), None)
        if want != have and scaler is not None and group_kind != AUTOSCALER:
            return _fail(
                f"the {_key_label(scaler)} sets the number of copies and would undo this: "
                "raise its minReplicas instead"
            )
        projected = self._projected(key, want, 0 if rolled else have, rolled=rolled)
        if isinstance(projected, Effect):
            return projected
        remaining = self._remaining(today, projected)
        if remaining is not None:
            return remaining
        if rolled:
            return _unknown("the risk is gone once the new pods are ready, which only a rollout shows")
        new = "the new pod becomes ready on another node" if want - have == 1 else "the new pods become ready"
        return self._doubts(_pass(f"the risk is gone if {new}"))

    def _projected(self, key: str, want: int, have: int, *, rolled: bool) -> Snapshot | Effect:
        """The patched snapshot with the pods a workload would get: copies of a Ready pod of it, on
        nodes it can run on. Without a pod that is Ready today nothing says that a new one would be."""
        graph = ContextGraph(_open(self.new))
        workload, label = _workload(graph, key), _key_label(key)
        pods = {
            k: o
            for k, o in self.new.by_key.items()
            if k.startswith("/Pod/") and not is_terminal(o) and resolve_workload(o, self.new.get) == key
        }
        source = next((o for o in pods.values() if is_ready(o) and not is_deleting(o)), None)
        if workload is None or source is None:
            return _unknown(f"no pod of the {label} is ready, so nothing says that a new one would be")
        nodes = graph.schedulable_on(workload)
        if not nodes:
            return _fail(f"the {label} could run on no node")
        if want > 1 and len(nodes) == 1:
            return _fail(f"the {label} can run on {nodes[0]} only, so draining it still stops every copy")
        used = set() if rolled else {str((o.get("spec") or {}).get("nodeName") or "") for o in pods.values()}
        closed = [n for n in nodes if _closed(self.new.by_key.get(f"/Node//{n}") or {})]
        usable = [n for n in nodes if n not in closed]
        places = [n for n in usable if n not in used] or (usable if not closed else [])
        if not places:
            return _unknown(f"{_names(closed)}, where the {label} could run too, is cordoned or not ready")
        labels = None
        if rolled:
            template = _template(self.new.by_key[key])
            labels = (template.get("metadata") or {}).get("labels") or {}
        copies = [
            _copy_of_pod(source, number, node, labels)
            for number, node in zip(
                range(min(want - have, MAX_COPIES)), itertools.cycle(places), strict=False
            )
        ]
        return _with(self.new, dict.fromkeys(pods) if rolled else {}, copies)

    # ------------------------------------------------------------ deletions and doubts

    def _deleted(self) -> Effect:
        label = self.change.label
        if self.own and self.entry.check_kind == "pdb_blocks_drain":
            return _pass("deleting the budget removes the risk, and with it the protection of its pods")
        if self.own and self.entry.check_kind == "webhook_blocks_on_failure":
            return _pass(f"deleting the {label} removes the risk, and with it what the webhook checks")
        if self.own and self.entry.check_kind in (
            "selector_depends_on_label",
            "toleration_missing_for_taint",
        ):
            return _fail(f"the patch deletes the {label} instead of repairing it")
        return _unknown(f"the patch deletes the {label}, and nothing says what still needs it")

    def _doubts(self, found: Effect) -> Effect:
        """What a `pass` still depends on: a manifest that leaves things out, or an operator."""
        if found.result != "pass":
            return found
        if self.change.patch.get("format") == "manifest":
            dropped = _left_out(comparable(self.change.before), comparable(self.change.after or {}))
            ignored = [str(self.finding.get("field") or "-").split("[")[0]]
            if self.change.group_kind == ("policy", "PodDisruptionBudget"):
                ignored += ["spec.minAvailable", "spec.maxUnavailable"]
            dropped = [d for d in dropped if not d.startswith(tuple(ignored))]
            if dropped:
                return _unknown(
                    f"the risk is gone, but the manifest leaves out or shortens {_names(dropped)}"
                )
        owner = _controller(self.change.before)
        if owner is not None:
            manager = f"{owner.get('kind')} {owner.get('name')}"
            return _unknown(f"the risk is gone, but the {manager} manages this object and may change it back")
        return found


def _seen(finding: Finding) -> str:
    """What the analyzer still sees, in its own words."""
    detail = str(finding.evidence.get("detail") or "the analyzer reports the same finding")
    basis = finding.evidence.get("basis")
    return f"no disruption is allowed with {basis} ({detail})" if basis else detail


def node_selections(graph: ContextGraph, key: str) -> dict[str, NodeSelection]:
    """The node selections of one object by field. A workload has one: nodeSelector and required
    affinity together, so moving a label from one to the other changes nothing."""
    workload = _workload(graph, key)
    if workload is not None:
        return {PLACEMENT: workload.placement}
    return {b.field.field: b.selection for b in graph.bindings if b.ref.key == key}


def _workload(graph: ContextGraph, key: str) -> Workload | None:
    return next((w for w in graph.workloads if w.ref.key == key), None)


def _node_difference(wanted: set[str], selected: set[str], field: str, when: str) -> str | None:
    if wanted and not selected:
        return f"{field} selects no node {when}, and it must keep selecting {_names(wanted)}"
    if wanted - selected:
        return f"{field} no longer selects {_names(wanted - selected)} {when}"
    if selected - wanted:
        return f"{field} also selects {_names(selected - wanted)} {when}, which it did not before"
    return None


def _raw_tolerations(obj: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = pod_spec(obj).get("tolerations")
    return [t for t in raw if isinstance(t, Mapping)] if isinstance(raw, list) else []


def _whole(value: Any, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _template(workload: Mapping[str, Any]) -> Mapping[str, Any]:
    template = (comparable(workload).get("spec") or {}).get("template")
    return template if isinstance(template, Mapping) else {}


def _scale_target(scaler: Mapping[str, Any]) -> str:
    """The key of the workload an autoscaler scales; an empty text for any other object."""
    if scaler.get("kind") != AUTOSCALER[1]:
        return ""
    ref = (scaler.get("spec") or {}).get("scaleTargetRef") or {}
    group = api_group(str(ref.get("apiVersion") or ""))
    return f"{group}/{ref.get('kind')}/{_namespace_of(scaler)}/{ref.get('name')}"


def _copy_of_pod(
    pod: Mapping[str, Any], number: int, node: str, labels: Mapping[str, Any] | None
) -> dict[str, Any]:
    metadata = dict(pod.get("metadata") or {})
    metadata["name"] = f"{metadata.get('name')}-copy-{number + 1}"
    if labels is not None:
        metadata["labels"] = dict(labels)
    return {**pod, "metadata": metadata, "spec": {**(pod.get("spec") or {}), "nodeName": node}}


def _left_out(before: Any, after: Any, path: str = "") -> list[str]:
    """Fields `before` has and `after` lacks, as dotted paths. Empty values do not count, and neither
    does `metadata`, whose missing parts stay when a manifest is applied."""
    if isinstance(before, Mapping):
        if not isinstance(after, Mapping):
            return [path] if before else []
        out: list[str] = []
        for name, value in before.items():
            here = f"{path}.{name}" if path else str(name)
            if here == "metadata" or value in EMPTY:
                continue
            if name not in after:
                out.append(here)
            else:
                out += _left_out(value, after[name], here)
        return out
    if isinstance(before, list) and before:
        if not isinstance(after, list) or len(after) < len(before):
            return [path]
        return list(
            dict.fromkeys(d for b, a in zip(before, after, strict=False) for d in _left_out(b, a, path))
        )
    return []


def _changed_fields(before: Any, after: Any, path: str = "") -> list[str]:
    """Dotted paths of what differs between two `comparable` objects, `apiVersion` left out."""
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        out: list[str] = []
        for name in [*before, *(n for n in after if n not in before)]:
            here = f"{path}.{name}" if path else str(name)
            if here == "apiVersion":
                continue
            out += _changed_fields(before.get(name), after.get(name), here)
        return out
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        pairs = zip(before, after, strict=True)
        return list(dict.fromkeys(d for b, a in pairs for d in _changed_fields(b, a, path)))
    empty = before in EMPTY and after in EMPTY
    return [] if empty or json_equal(before, after) else [path]


# ================================================================ rule 8: removed API versions


def _stated_version(patch: Mapping[str, Any]) -> str | None:
    """The apiVersion a patch gives the object, or None when it leaves it as it is."""
    body = patch.get("body")
    if isinstance(body, Mapping):
        stated = body.get("apiVersion")
        return str(stated) if stated else None
    stated = None
    for op in body if isinstance(body, list) else ():
        if op.get("op") not in ("add", "replace"):
            continue
        if op.get("path") == "/apiVersion":
            stated = op.get("value")
        elif op.get("path") == "" and isinstance(op.get("value"), Mapping):
            stated = op["value"].get("apiVersion")
    return str(stated) if stated else None


def _successor(entry: KBEntry) -> tuple[str, str]:
    """(apiVersion, kind) that replaces the removed one; empty texts when the entry names none. The entry
    writes `group/version`, or `group/version Kind` when the successor is another kind."""
    words = str(entry.params.get("replacement") or "").split()
    if not words:
        return "", ""
    kind = words[1] if len(words) > 1 and words[1][:1].isupper() else str(entry.params["kind"])
    return words[0], kind


def _is_gone(entry: KBEntry) -> bool:
    """Whether no version of the kind is left: only another kind, or nothing, takes its place."""
    return _successor(entry)[1] != str(entry.params["kind"])


def _is_of_gone_kind(entry: KBEntry, target: Mapping[str, Any]) -> bool:
    group = api_group(str(target.get("apiVersion") or ""))
    return _is_gone(entry) and target.get("kind") == entry.params["kind"] and group == entry.params["group"]


def _deletes(patch: Mapping[str, Any]) -> bool:
    body = patch.get("body")
    if isinstance(body, Mapping):
        return body.get("$patch") == "delete"
    ops = body if isinstance(body, list) else []
    return any(op.get("op") == "remove" and op.get("path") == "" for op in ops)


def _release(finding: Mapping[str, Any]) -> str:
    return str(finding.get("target_version") or "the new release")


def _gone(entry: KBEntry, finding: Mapping[str, Any]) -> Effect:
    kind = str(entry.params["kind"])
    api_version, successor = _successor(entry)
    instead = f" (the knowledge base names {api_version} {successor}, another kind)" if successor else ""
    return _fail(
        f"Kubernetes {_release(finding)} serves no version of {kind}; "
        f"it has to be removed or replaced by something else{instead}"
    )


def _unserved(entry: KBEntry, finding: Mapping[str, Any], stated: str) -> Effect | None:
    """For a kind that stays: `fail` when no release serves it at `stated`, None when one may."""
    kind, group = str(entry.params["kind"]), str(entry.params["group"])
    replacement = _successor(entry)[0]
    if stated == replacement:
        return None
    named_group, _, version = stated.rpartition("/")
    release = _release(finding)
    names = f"the knowledge base names {replacement} as the replacement"
    if not _API_VERSION.match(version) or not _API_GROUP.match(named_group):
        return _fail(f"the patch gives the {kind} an apiVersion that is no group/version; {names}")
    groups = {group, api_group(replacement)} | TWO_GROUPS.get(kind, frozenset())
    if named_group not in groups or never_served(group, kind, version, release):
        return _fail(f"Kubernetes {release} serves no {stated} {kind}; {names}")
    return None


def _outlives(entry: KBEntry, release: str) -> bool:
    """Whether the entry's replacement is sure to be served by `release`: a stable version stays, an
    alpha or beta one is known only for the release the entry is about."""
    if not _PRERELEASE.search(_successor(entry)[0]):
        return True
    minor, known = release.rpartition(".")[2], str(entry.version or "").rpartition(".")[2]
    return minor.isdigit() and known.isdigit() and int(minor) <= int(known)


def _removed_version(
    finding: Mapping[str, Any],
    entry: KBEntry,
    objects: Mapping[str, Mapping[str, Any]],
    about: str,
    patch: Mapping[str, Any],
) -> Effect:
    """A patch on an object that was applied with an API version the target release does not serve.

    The object in the cluster is not the problem: the API server serves it at the new version already.
    The files, charts and clients that still use the old one are. So a patch is judged twice, as an
    edit of the file and as a change of the object in the cluster, and only what holds both ways passes.
    """
    evidence, target = finding.get("evidence") or {}, patch.get("target") or {}
    before = objects[about]
    removed, replacement = str(evidence.get("api_version") or ""), _successor(entry)[0]
    release = _release(finding)
    kind = str(before.get("kind") or "")
    if str(target.get("namespace") or "") != _namespace_of(before):
        return _missing(patch, objects, whole_cluster=True)
    if _is_gone(entry) and not _deletes(patch):
        return _gone(entry, finding)
    hidden = hidden_write(patch)
    if hidden is not None:
        return _fail(
            f"the patch would write {REDACTED} at {hidden}, where KubePulse hides the real value: "
            "change only the apiVersion in the file instead"
        )
    after = patched_object(before, patch)
    if after is None:
        return _unknown(f"the patch deletes the {_key_label(about)}, and nothing says what still needs it")
    drops = _drops_hidden(before, patch, after, named_annotations(finding.get("field")))
    if drops is not None:
        return drops
    wrong = type_problem(str(after.get("apiVersion") or ""), kind, after)
    if wrong is not None and wrong != type_problem(str(before.get("apiVersion") or ""), kind, before):
        return _fail(f"the patch does not apply: {wrong}")
    stated = _stated_version(patch)
    if stated is None or stated == removed:
        fate = "deprecates" if entry.change_type == "deprecation_warning" else "no longer serves"
        return _fail(f"{STILL}the {kind} stays at {removed}, which {release} {fate}")
    unserved = _unserved(entry, finding, stated)
    if unserved is not None:
        return unserved
    if stated != replacement:
        return _unknown(f"the knowledge base names {replacement} as the replacement, not {stated}")
    if not _outlives(entry, release):
        return _unknown(
            f"the knowledge base names {stated} for Kubernetes {entry.version}, "
            f"and nothing says that {release} still serves it"
        )
    other = _changed_fields(comparable(before), comparable(after))
    if other:
        return _unknown(f"it moves to {stated}, but it also changes {_names(other)}")
    if patch.get("format") == "manifest":
        return _pass(f"the manifest uses {stated}, which {release} serves, and keeps every other field")
    return _unknown(
        f"right in the file the {kind} is applied from: it moves to {stated} and keeps every other field; "
        "patched into the cluster it changes nothing"
    )


# ================================================================ incidents


def _held(value: str, texts: Sequence[str]) -> bool:
    """Whether every line of `value` appears as a whole word or phrase in some evidence text."""
    for line in filter(None, (part.strip() for part in value.splitlines())):
        whole = re.compile(rf"(?<![A-Za-z0-9_./-]){re.escape(line)}(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])")
        if not any(whole.search(text) for text in texts):
            return False
    return True


def _new_values(before: Mapping[str, Any], after: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """(what it is, value) of every configuration value `after` sets: `data` of a ConfigMap or
    Secret, and literal env values."""
    if after.get("kind") in ("ConfigMap", "Secret"):
        for field in VALUE_MAPS:
            old, new = before.get(field) or {}, after.get(field)
            for name, value in new.items() if isinstance(new, Mapping) else ():
                if value is not None and old.get(name) != value:
                    yield f"the value of {name}", str(value)
        return
    earlier = _containers(before)
    for name, container in _containers(after).items():
        old = _env(earlier.get(name))
        for variable, value in _env(container).items():
            if old.get(variable) != value:
                yield f"the value of {variable} in the container {name}", value


def _env(container: Mapping[str, Any] | None) -> dict[str, str]:
    env = (container or {}).get("env")
    entries = [e for e in env if isinstance(e, Mapping)] if isinstance(env, list) else []
    return {str(e.get("name")): str(e["value"]) for e in entries if e.get("value") is not None}


def _guess(before: Mapping[str, Any], after: Mapping[str, Any], texts: Sequence[str]) -> Effect | None:
    guessed = [what for what, value in _new_values(before, after) if not _held(value, texts)]
    if not guessed:
        return None
    return _fail(f"{_names(guessed)} is the model's own guess: no evidence holds it")


def _guess_in_new_object(patch: Mapping[str, Any], texts: Sequence[str]) -> Effect | None:
    """A guessed value in an object that KubePulse cannot compare: a new one, or a Secret."""
    body = patch.get("body")
    if not isinstance(body, Mapping):
        return None
    target = patch.get("target") or {}
    return _guess({}, {"apiVersion": target.get("apiVersion"), "kind": target.get("kind"), **body}, texts)


def _memory(
    change: _Change, objects: Mapping[str, Mapping[str, Any]], pods: Sequence[PodState]
) -> Effect | None:
    """A changed memory limit of a container that ran out of memory. None when there is none."""
    old, new = _containers(change.before), _containers(change.after or {})
    for name, hit in limits_hit(change.key, change.before, objects, pods).items():
        if name not in new or _memory_limit(old.get(name)) == _memory_limit(new[name]):
            continue
        limit = _memory_limit(new[name])
        if limit is None:
            return _unknown(
                f"without a memory limit the container {name} may take all the memory of its node"
            )
        value, reached = quantity(limit), quantity(hit)
        if value is None or reached is None:
            return None
        if value <= reached:
            return _fail(f"the container {name} ran out of memory at {hit}, and {limit} is not more")
        return _unknown(
            f"{limit} is more than the {hit} at which the container {name} ran out of memory, "
            "but only applying it shows whether it is enough"
        )
    return None


def _memory_limit(container: Mapping[str, Any] | None) -> Any:
    resources = (container or {}).get("resources")
    limits = resources.get("limits") if isinstance(resources, Mapping) else None
    return limits.get("memory") if isinstance(limits, Mapping) else None


def limits_hit(
    key: str,
    workload: Mapping[str, Any],
    objects: Mapping[str, Mapping[str, Any]],
    pods: Sequence[PodState] = (),
) -> dict[str, Any]:
    """Container name -> the memory limit at which a pod of the workload `key` was OOMKilled. The
    failing pod's own limit counts, because the workload may have been changed since."""
    killed: list[tuple[str, str]] = [
        (state.key, container.name)
        for state in pods
        if key in (state.workload, state.key)
        for container in state.containers
        if container.last_reason == "OOMKilled"
    ]
    for pod_key, obj in objects.items():
        if pod_key.startswith("/Pod/") and key in (pod_key, resolve_workload(obj, objects.get)):
            killed += [(pod_key, name) for name in _oom_killed(obj)]
    template = _containers(workload)
    out: dict[str, Any] = {}
    for pod_key, name in killed:
        pod = objects.get(pod_key)
        limit = _memory_limit(_containers(pod).get(name) if pod else template.get(name))
        highest = quantity(out.get(name))
        value = quantity(limit)
        if value is not None and (highest is None or value > highest):
            out[name] = limit
    return out


def _oom_killed(pod: Mapping[str, Any]) -> list[str]:
    status = pod.get("status") or {}
    out = []
    for field in ("containerStatuses", "initContainerStatuses"):
        for container in status.get(field) or []:
            for state in ("lastState", "state"):
                ended = (container.get(state) or {}).get("terminated") or {}
                if ended.get("reason") == "OOMKilled":
                    out.append(str(container.get("name") or ""))
    return out
