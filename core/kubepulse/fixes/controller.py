"""Approved fixes, core's side (data-formats §11, ADR-0011): the plan, the approval and the hand-over to the
fixer. It orchestrates. The rules are in pure modules: `plan` and `choose` (what could be done), `refusals`
(who may ask for what), `follow` (what comes next) and `resource` (the RemediationFix).

**Nothing here changes a workload.** Core creates RemediationFix objects, changes their `spec` and deletes
old ones. Only `approve` leads to a change by the fixer, and only the approve route calls it.

**Any replica** takes requests and stores decisions, each in one transaction of the store. **The leader**
does the rest (`run`). Every 2 seconds, or as soon as this replica stored something, a round (`turn`)

1. looks after every open fix: ends what is paused, expired or interrupted, takes over what the fixer
   says, and sends the resource what it has to hear;
2. withdraws every resource that still waits although its fix has ended or was never stored, and tells a
   fixer that comes back late what was decided meanwhile;
3. deletes old resources, every 10 minutes;
4. starts a planning job for each new request, and cancels the jobs of fixes that have ended.

**A change that is made** is watched (`watcher.py`). Before the approval is sent, the leader stores how
things are then, to compare with it. The verdict is stored first and sent afterwards, like a decision of a
person.

**A planning job** computes the plan from the cluster cache, lets the model pick, stores both and creates
the resource. From then on the rounds take over. A job belongs to one process: after a restart or a
change of leader its fix is `failed` (`interrupted`), and a person asks again.

Everything that matters is in the store and in the resource, so a crash at any point leaves a state that
the next round understands. Logs name fixes and states, never a prompt, a value or a person.

**While the feature is switched off** nothing is asked of the API server, and every request is refused but
a read and `acknowledge`. The leader only ends what was still open (`follow.switched_off`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Final

from kubepulse.fixer.model import ENDED as ENDED_PHASES
from kubepulse.fixer.model import IN_HAND, VERIFYING, BadFix, Fix, format_time, parse_fix, parse_time
from kubepulse.fixer.privacy import readable
from kubepulse.fixes.choose import (
    Choice,
    ChooseConfig,
    Prepared,
    Question,
    ask,
    by_rules,
    prepare_finding,
    prepare_incident,
    provider_call,
)
from kubepulse.fixes.fits import replica_set, why_not
from kubepulse.fixes.follow import (
    SILENT_S,
    Gone,
    Look,
    Paused,
    failed,
    next_change,
    next_patch,
    owes,
    switched_off,
)
from kubepulse.fixes.for_incidents import incident_case, revision_number
from kubepulse.fixes.model import Plan
from kubepulse.fixes.plan import plan_finding, plan_incident, tried_changes
from kubepulse.fixes.policy import (
    Known,
    asks_model,
    choose_config,
    document,
    operator_policy,
    why_no_model,
)
from kubepulse.fixes.record import Record, candidate, seconds_after, verdict
from kubepulse.fixes.refusals import (
    Approval,
    Here,
    acknowledging,
    approving,
    disabled,
    keeping,
    planning,
    rejecting,
    undoing,
    why_paused,
)
from kubepulse.fixes.resource import (
    BEFORE_WRITE,
    as_the_fixer_reads,
    id_of,
    manifest,
    name_of,
    outdated,
    undo_command,
)
from kubepulse.fixes.scene import Cluster, by_key
from kubepulse.fixes.watcher import Watcher
from kubepulse.kb.loader import KnowledgeBase
from kubepulse.remediation.metrics import (
    FIX_CHOICE_SECONDS,
    FIX_CHOICES,
    FIXES,
    PROVIDER_REQUESTS,
    PROVIDER_SECONDS,
)
from kubepulse.remediation.provider import Attempt, LLMProvider
from kubepulse.service.crds import REMEDIATION_FIXES
from kubepulse.service.fixwatch import FixWatch
from kubepulse.service.kube import KubeApiError, KubeClient
from kubepulse.service.leader import LeaseClient
from kubepulse.service.settings import Settings
from kubepulse.snapshot.model import Snapshot
from kubepulse.store.fixes import (
    ENDED,
    PLANNED,
    WORKING,
    Audit,
    Change,
    Changed,
    Facts,
    FixFilter,
    Step,
    StoredFix,
    Trigger,
)
from kubepulse.store.repo import Store

log = logging.getLogger(__name__)

INTERVAL_S: Final = 2.0
MAX_BACKOFF_S: Final = 30.0
REQUEST_S: Final = 10.0  # one request to the API server
CLEAN_EVERY_S: Final = 600.0
STOP_S: Final = 1.5  # core gives the leader's tasks 2 seconds to end
SEEN_S: Final = 5.0  # the fixer's Lease is read at most this often
PERSISTENT_FAILURES: Final = 5
FIXER_LEASE: Final = "kubepulse-fixer"
WATCHED: Final = ("verifying", "partly_works")
TRIED_FIXES: Final = 50  # undone fixes of one trigger that a new plan looks at...
TRIED_S: Final = 86400.0  # ... when they are not older than a day: by then the cluster may have changed

Decide = Callable[[Facts], Change | None]


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class _Case:
    """What a planning job found out about a finding or an incident."""

    plan: Plan
    prepare: Callable[[ChooseConfig], Prepared] | None = None  # the question to the model
    solved: str | None = None  # why there is nothing to do any more


@dataclass(frozen=True)
class _Round:
    states: Mapping[str, str]  # of the fixes that were open when the round began, as they are now
    unplanned: tuple[StoredFix, ...]  # requests that no process has picked up
    trouble: bool  # a fix could not be looked after


class FixController:
    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        kube: KubeClient,
        namespace: str | None,
        watch: FixWatch,
        cluster: Cluster,
        snapshot: Callable[[], Snapshot],
        kb: Callable[[], KnowledgeBase],
        provider: Callable[[], LLMProvider],
        publish: Callable[[str, Mapping[str, Any]], None],
        ready: Callable[[], bool] = lambda: True,
        behind: Callable[[], bool] = lambda: False,
        same_node: Callable[[], bool | None] = lambda: None,
        identity: str = "core",
        paused_in_chart: bool = False,
        clock: Callable[[], datetime] = _utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """`cluster` is the cluster cache, `behind` says whether it shows the past, and `provider` gives the
        model provider in use now. NotAllowedError when the operator's list is one the fixer refuses to
        start with."""
        self.settings = settings
        self._store = store
        self._kube = kube
        self._namespace = namespace or ""
        self._watch = watch
        self._cluster = cluster
        self._snapshot = snapshot
        self._kb = kb
        self._provider = provider
        self._publish = publish
        self._ready = ready
        self._behind = behind
        self._same_node = same_node
        self._identity = identity
        self._paused_in_chart = paused_in_chart
        self._clock = clock
        self._monotonic = monotonic
        self._watcher = Watcher(
            settings=settings,
            store=store,
            cluster=cluster,
            snapshot=snapshot,
            kb=kb,
            readable=self._sees,
            clock=clock,
            monotonic=monotonic,
        )
        self._policy = operator_policy(settings.remediation, self._namespace) if self.enabled else None
        self._jobs: dict[str, asyncio.Task[None]] = {}
        self._plans: dict[str, Plan] = {}  # of the fixes this process plans, until they are checked
        self._wake = asyncio.Event()
        self._owed: dict[str, float] = {}  # since when the fixer has something to do, as this process saw it
        self._settled: dict[str, str] = {}  # ended resources without an open fix, and the version compared
        self._clean_at = 0.0
        self._fixer_seen: datetime | None = None
        self._fixer_asked: float | None = None
        self.failures = 0

    def _sees(self) -> bool:
        """Whether the cluster cache shows the cluster as it is now."""
        return self._ready() and not self._behind()

    @property
    def enabled(self) -> bool:
        return self.settings.remediation.fix.enabled

    @property
    def failing(self) -> bool:
        return self.failures >= PERSISTENT_FAILURES

    def reconfigure(self, settings: Settings) -> None:
        """Take settings with new runtime overrides. The switch and the lists are chart-only."""
        self.settings = self._watcher.settings = settings
        if self.enabled:
            self._policy = operator_policy(settings.remediation, self._namespace)
        self._wake.set()

    # ------------------------------------------------------------ requests, on any replica

    def require_enabled(self) -> None:
        if not self.enabled:
            raise disabled()

    def _here(self) -> Here:
        config = self.settings.remediation
        return Here(
            paused_in_chart=self._paused_in_chart,
            synced=self._ready(),
            concurrent_jobs=config.limits.concurrent_jobs,
            max_per_hour=config.fix.max_per_hour,
        )

    async def submit(
        self, trigger: Trigger, *, model: bool, actor: str, request_id: str | None = None
    ) -> dict[str, Any]:
        """Store a request for a fix. The leader plans it. Raises JobRefused."""
        self.require_enabled()
        here, fix_id = self._here(), f"fx_{secrets.token_hex(8)}"
        asked = f"{actor} asked for a fix."
        stored = await asyncio.to_thread(
            lambda: self._store.start_fix(
                fix_id,
                trigger=trigger,
                ask_model=model,
                requested_by=actor,
                request_id=request_id,
                text=asked if model else f"{asked} The model is not asked.",
                check=lambda facts: planning(facts, trigger, here),
                audit=Audit(actor, "fix.request", {trigger[0]: trigger[1], "model": model}, request_id),
            )
        )
        self._announce(stored, (stored["state"],))
        return stored

    async def approve(self, fix_id: str, wanted: Approval) -> dict[str, Any]:
        """Store a person's approval of one candidate. The leader sends it to the fixer. Raises
        JobRefused. The approve route is the only caller."""
        self.require_enabled()
        here = self._here()

        def store() -> Changed | None:
            record = self._store.get_fix(fix_id)
            chosen = None if record is None else candidate(record, wanted.candidate_id)
            changed = not_allowed = None
            if chosen is not None and chosen["approvable"]:
                plan = as_the_fixer_reads(chosen)
                changed = why_not(plan, by_key(self._cluster)) if here.synced else None
                not_allowed = None if self._policy is None else self._policy.why_not(plan.action, plan.target)
            return self._store.change_fix(
                fix_id,
                lambda facts: approving(facts, wanted, here, changed=changed, not_allowed=not_allowed),
            )

        return self._decided(await asyncio.to_thread(store))

    async def reject(self, fix_id: str, *, by: str, reason: str, request_id: str | None) -> dict[str, Any]:
        """Decline a plan, or cancel one that is still being made. Raises JobRefused."""
        self.require_enabled()
        return self._decided(
            await asyncio.to_thread(
                self._store.change_fix,
                fix_id,
                lambda facts: rejecting(facts, by=by, reason=reason, request_id=request_id),
            )
        )

    async def undo(self, fix_id: str, *, by: str, request_id: str | None) -> dict[str, Any]:
        """Ask the fixer to put the old values back. Raises JobRefused."""
        self.require_enabled()

        def store() -> Changed | None:
            gone = isinstance(self._resource(name_of(fix_id), ask=True), Gone)
            return self._store.change_fix(
                fix_id, lambda facts: undoing(facts, by=by, request_id=request_id, gone=gone)
            )

        return self._decided(await asyncio.to_thread(store))

    async def keep(self, fix_id: str, *, by: str, request_id: str | None) -> dict[str, Any]:
        """Keep a change that partly works. Raises JobRefused."""
        self.require_enabled()
        return self._decided(
            await asyncio.to_thread(
                self._store.change_fix, fix_id, lambda facts: keeping(facts, by=by, request_id=request_id)
            )
        )

    async def acknowledge(
        self, fix_id: str, *, by: str, stated_name: str, request_id: str | None
    ) -> dict[str, Any]:
        """Store that a person has seen a failed undo, also while the feature is switched off. Raises
        JobRefused."""
        return self._decided(
            await asyncio.to_thread(
                self._store.change_fix,
                fix_id,
                lambda facts: acknowledging(facts, by=by, stated_name=stated_name, request_id=request_id),
            )
        )

    def _decided(self, changed: Changed | None) -> dict[str, Any]:
        assert changed is not None  # noqa: S101 - a decision changes the fix or raises
        self._announce(changed.document, changed.states, news=True)
        return changed.document

    def _announce(self, record: Record, states: Sequence[str], *, news: bool = False) -> None:
        """Tell the dashboard, the metrics and, when this replica leads, the next round. `news`: something
        else than the state has changed that a person wants to see."""
        for state in states or ([record["state"]] if news else []):
            self._publish(
                "fix.updated",
                {
                    "id": record["id"],
                    "state": state,
                    "trigger": record["trigger"],
                    "verdict": verdict(record),
                },
            )
        for state in states:
            if state in ENDED or state == "undo_failed":
                FIXES.labels(state=state).inc()
            log.info("fix %s: %s", record["id"], state)
        with contextlib.suppress(RuntimeError):  # called from a round's thread: the round goes on anyway
            asyncio.get_running_loop()
            self._wake.set()

    # ------------------------------------------------------------ what the dashboard asks

    def counts(self) -> dict[str, int]:
        """The overview's `fixes`. Blocking."""
        return self._store.fix_counts()

    def policy_document(self) -> dict[str, Any]:
        """The `FixPolicy`. Blocking."""
        config, now = self.settings.remediation, self._clock()
        unseen = self._store.unacknowledged_fix()
        if not self.enabled:
            return document(config, Known(now, unacknowledged=unseen))
        stored = self._store.fix_pause()
        known = Known(
            now=now,
            paused=why_paused(stored, self._paused_in_chart),
            stored_pause=stored,
            unacknowledged=unseen,
            last_outcome=self._store.last_provider_outcome(),
            same_node=self._same_node() if asks_model(config) else None,
            fixer_seen=self._last_seen(),
            choice_ms=self._store.recent_choice_ms(),
        )
        return document(config, known)

    def _last_seen(self) -> datetime | None:
        """When the fixer renewed its Lease. Without an answer of the API server, the last known time."""
        now = self._monotonic()
        if self._fixer_asked is None or now - self._fixer_asked >= SEEN_S:
            self._fixer_asked = now
            try:
                lease = LeaseClient(self._kube, self._namespace, FIXER_LEASE).get()
                renewed = ((lease or {}).get("spec") or {}).get("renewTime")
                self._fixer_seen = None if renewed is None else parse_time(renewed)
            except (KubeApiError, BadFix) as exc:
                log.warning("the fixer's Lease cannot be read (%s)", exc.__class__.__name__)
        return self._fixer_seen

    # ------------------------------------------------------------ the leader

    async def run(self) -> None:
        """The leader's loop, until it is cancelled."""
        self._plans.clear()
        self._owed.clear()
        self._watcher.forget_all_but(())
        try:
            while True:
                self._wake.clear()
                try:
                    await self.turn()
                except Exception as exc:  # noqa: BLE001 - the loop must survive anything but a stop
                    self.failures += 1
                    log.warning("fixes: a round failed (%s)", exc.__class__.__name__)
                delay = min(MAX_BACKOFF_S, INTERVAL_S * 2 ** min(self.failures, 4))
                if not self.enabled and not self.failures:
                    delay = CLEAN_EVERY_S
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), delay * random.uniform(0.9, 1.1))  # noqa: S311
        finally:
            await self._stop_jobs()

    async def turn(self) -> None:
        """One round (module docstring), then the planning jobs it asks for."""
        if not self.enabled:
            await asyncio.to_thread(self._end_all)
            self.failures = 0
            return
        working = frozenset({*self._jobs, *self._plans})
        done = await asyncio.to_thread(self._round, working)
        self.failures = self.failures + 1 if done.trouble else 0
        for fix_id in working:
            state = done.states.get(fix_id, "failed")
            if state not in PLANNED:
                self._plans.pop(fix_id, None)
                if (job := self._jobs.get(fix_id)) is not None:
                    job.cancel()
        for fix in done.unplanned:
            fix_id = str(fix.document["id"])
            job = asyncio.create_task(self._plan(fix_id, fix), name=f"fix-{fix_id}")
            self._jobs[fix_id] = job
            job.add_done_callback(self._forget(fix_id))

    def _forget(self, fix_id: str) -> Callable[[asyncio.Task[None]], None]:
        def done(_: asyncio.Task[None]) -> None:
            self._jobs.pop(fix_id, None)

        return done

    async def idle(self) -> None:
        """Wait for the planning jobs of this process (tests)."""
        if self._jobs:
            await asyncio.wait(list(self._jobs.values()))

    async def _stop_jobs(self) -> None:
        jobs = list(self._jobs.values())
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.wait(jobs, timeout=STOP_S)

    # ------------------------------------------------------------ a round, on a worker thread

    def _round(self, working: frozenset[str]) -> _Round:
        names = self._watch.names()  # first: a record is stored before its resource is created
        fixes = self._store.open_fixes()
        paused = why_paused(self._store.fix_pause(), self._paused_in_chart)
        states: dict[str, str] = {}
        trouble = False
        for fix in fixes:
            fix_id = str(fix.document["id"])
            states[fix_id] = str(fix.document["state"])
            try:
                states[fix_id] = self._look_after(fix, paused, fix_id in working)
            except Exception as exc:  # noqa: BLE001 - one fix in trouble must not hold up the others
                trouble = True
                log.warning("fix %s: not looked after (%s)", fix_id, exc.__class__.__name__)
        for name in names:
            if id_of(name) in states or not isinstance(seen := self._parse(self._watch.get(name)), Fix):
                continue
            try:
                self._look_after_the_rest(seen, states)
            except Exception as exc:  # noqa: BLE001 - as above
                trouble = True
                log.warning("%s: not looked after (%s)", name, exc.__class__.__name__)
        self._owed = {fix_id: at for fix_id, at in self._owed.items() if fix_id in states}
        self._settled = {name: version for name, version in self._settled.items() if name in names}
        self._clean_up(names, states)
        self._watcher.forget_all_but(i for i, state in states.items() if state in WATCHED)
        unplanned = [
            f for f in fixes if f.owner is None and states[str(f.document["id"])] == "planning" and not paused
        ]
        return _Round(states, tuple(unplanned), trouble)

    def _end_all(self) -> None:
        for fix in self._store.open_fixes():
            self._change(
                str(fix.document["id"]),
                lambda facts: None if facts.fix is None else switched_off(facts.fix, facts.now),
            )

    def _change(self, fix_id: str, decide: Decide) -> Changed | None:
        """Store a decision and tell everybody, on a worker thread. Both happen there, so a job that is
        cancelled meanwhile does not lose the news."""
        before = self._store.get_fix(fix_id)
        changed = self._store.change_fix(fix_id, decide)
        if changed is not None:
            after = changed.document
            self._announce(after, changed.states, news=_signs(before) != _signs(after))
        return changed

    def _look_after(self, fix: StoredFix, paused: Paused | None, working: bool) -> str:
        """Bring one fix on, and say its state."""
        look = self._look(fix, paused, working)
        if next_change(fix, look, self._now()) is not None:  # a quiet round takes no write lock
            changed = self._change(
                fix.document["id"],
                lambda facts: None if facts.fix is None else next_change(facts.fix, look, facts.now),
            )
            if changed is not None:
                fix = changed.fix
        if isinstance(look.resource, Fix):
            self._send(look.resource.name, next_patch(fix, look.resource, self._now(), paused))
        return str(fix.document["state"])

    def _look_after_the_rest(self, seen: Fix, states: dict[str, str]) -> None:
        """A resource without an open fix. A plan that still waits is withdrawn. After the write the fixer
        can come back late: it hears what was decided, and the record of a failure that a person has seen
        follows. What has ended is compared once."""
        if self._settled.get(seen.name) == seen.resource_version:
            return
        fix_id = id_of(seen.name)
        fix = None if seen.phase in BEFORE_WRITE else self._store.stored_fix(fix_id)
        if fix is not None and fix.document["state"] == "undo_failed":
            state = self._look_after(fix, None, False)
            if state != "undo_failed" or seen.phase in IN_HAND:
                states[fix_id] = state
        else:
            self._send(seen.name, next_patch(fix, seen, self._now(), None))
        if seen.phase in ENDED_PHASES:
            self._settled[seen.name] = seen.resource_version

    def _owed_s(self, fix_id: str, seen: Fix) -> float:
        """How long the fixer has owed an answer. It counts only while core sees what happens."""
        if not (self._sees() and owes(seen, self._now())):
            self._owed.pop(fix_id, None)
            return 0.0
        now = self._monotonic()
        return now - self._owed.setdefault(fix_id, now)

    def _fixer_runs(self) -> bool:
        seen = self._last_seen()
        return seen is not None and (self._clock() - seen).total_seconds() < SILENT_S

    def _look(self, fix: StoredFix, paused: Paused | None, working: bool) -> Look:
        fix_id, state = str(fix.document["id"]), fix.document["state"]
        if state in WORKING:
            return Look(paused=paused, working=working)
        # A plan that waits for its check has its own time limit, and a failed undo needs no more proof.
        seen = self._resource(name_of(fix_id), ask=state not in ("checking", "undo_failed"))
        newest = seen.last if isinstance(seen, Gone) else seen
        command = fix.undo_command or (None if newest is None else self._command(newest))
        look = Look(seen, paused, working, self._plans.get(fix_id), command)
        if not isinstance(seen, Fix):
            return look
        if state == "applying" and seen.phase in BEFORE_WRITE and fix.baseline is None and paused is None:
            return replace(look, baseline=self._watcher.baseline(fix))
        owed_s = self._owed_s(fix_id, seen)
        look = replace(look, owed_s=owed_s, fixer_runs=owed_s < SILENT_S or self._fixer_runs())
        if state in WATCHED and seen.phase == VERIFYING:
            found = self._watcher.look(fix)
            if found is not None:
                return replace(look, readings=found.readings, watched_since=found.since, helped=found.helped)
        return look

    # ------------------------------------------------------------ the resource

    def _resource(self, name: str, *, ask: bool) -> Fix | Gone | None:
        """The resource as the watch knows it. The watch can be late, so before a resource counts as gone
        the API server is asked."""
        held = self._watch.get(name)
        if held is None:
            if not ask or not self._watch.listed:
                return None
            try:
                held = self._kube.request("GET", self._path(name), timeout=REQUEST_S, retry=False)
            except KubeApiError as exc:
                if exc.status != 404:
                    return None
                last = self._parse(self._watch.last(name))
                return last if isinstance(last, Gone) else Gone(last)
        return self._parse(held)

    @staticmethod
    def _parse(obj: Mapping[str, Any] | None) -> Fix | Gone | None:
        try:
            return None if obj is None else parse_fix(obj)
        except BadFix:
            return Gone()

    def _command(self, seen: Fix) -> str | None:
        """What a person can run when the fixer cannot undo this change."""
        applied = seen.applied
        chosen = None if applied is None else seen.candidate(applied.candidate_id)
        if applied is None or chosen is None:
            return None
        old = applied.undo_revision
        found = None if old is None else replica_set(old, chosen.target.namespace, by_key(self._cluster))
        number = None if found is None else revision_number(found) or None
        return undo_command(applied, chosen.target, number)

    def _path(self, name: str = "") -> str:
        return REMEDIATION_FIXES.path(namespace=self._namespace, name=name)

    def _send(self, name: str, patch: Mapping[str, Any] | None) -> None:
        """Change the resource once. The next round tries again."""
        if patch is None:
            return
        try:
            self._kube.request(
                "PATCH",
                self._path(name),
                body=patch,
                content_type="application/merge-patch+json",
                timeout=REQUEST_S,
                retry=False,
            )
        except KubeApiError as exc:
            log.warning("%s: the RemediationFix cannot be changed (%s)", name, exc.status)

    def _clean_up(self, names: list[str], open_fixes: Mapping[str, str]) -> None:
        """crds.md, "Retention"."""
        now = self._monotonic()
        if now < self._clean_at:
            return
        self._clean_at = now + CLEAN_EVERY_S
        held = [obj for name in names if (obj := self._watch.get(name)) is not None]
        for name in outdated(held, self._now()):
            fix_id = id_of(name)
            if fix_id in open_fixes or (self._undo_failed(name) and self._store.get_fix(fix_id) is None):
                continue  # not followed to its end, or a failed undo that nobody has acknowledged
            try:
                self._kube.request("DELETE", self._path(name), timeout=REQUEST_S, retry=False)
            except KubeApiError as exc:
                if exc.status != 404:
                    log.warning("%s: the old RemediationFix cannot be deleted (%s)", name, exc.status)

    def _undo_failed(self, name: str) -> bool:
        held = self._watch.get(name)
        return held is not None and (held.get("status") or {}).get("phase") == "UndoFailed"

    def _now(self) -> str:
        return format_time(self._clock())

    # ------------------------------------------------------------ the planning job

    async def _plan(self, fix_id: str, fix: StoredFix) -> None:
        try:
            await self._plan_it(fix_id, fix)
        except Exception as exc:  # noqa: BLE001 - a failure is stored and shown, never lost
            log.warning("fix %s: planning failed (%s)", fix_id, exc.__class__.__name__)
            self._plans.pop(fix_id, None)
            broke = failed(f"internal error ({exc.__class__.__name__})", "Planning broke.")
            with contextlib.suppress(Exception):  # then the next round sees that nobody plans it
                await self._store_change(fix_id, self._mine(PLANNED, broke))

    async def _plan_it(self, fix_id: str, fix: StoredFix) -> None:
        if await self._store_change(fix_id, self._claim) is None:
            return  # a person or the pause was faster
        config = self.settings.remediation
        case = await asyncio.to_thread(self._case, fix.document["trigger"], secrets.randbelow(2**31))
        plan = case.plan
        if not plan.for_fixer:
            nothing = Change((Step("no_action", case.solved or _nothing(plan)),), plan.to_dict())
            await self._store_change(fix_id, self._mine(("planning",), nothing))
            return

        prepared: Prepared | None = None
        why = why_no_model(config)
        if fix.ask_model and asks_model(config) and case.prepare is not None:
            try:
                prepared = await asyncio.to_thread(case.prepare, choose_config(self.settings))
            except Exception as exc:  # noqa: BLE001 - the list is worth more than the pick
                log.warning("fix %s: no question to the model (%s)", fix_id, exc.__class__.__name__)
                why = f"internal error ({exc.__class__.__name__})"
        many = f"{len(plan.candidates)} possible change{'s' if len(plan.candidates) > 1 else ''}"
        text = f"{many}. " + ("The model picks one." if prepared else "The fixed order decides.")
        found = {**plan.to_dict(), "pack": None if prepared is None else prepared.evidence.stored()}
        if not await self._store_change(
            fix_id, self._mine(("planning",), Change((Step("choosing", text),), found))
        ):
            return

        choice = by_rules(plan, why) if prepared is None else await self._pick(fix_id, prepared)
        FIX_CHOICES.labels(by=choice.by).inc()
        self._plans[fix_id] = plan  # before the state: a round without the plan would call it interrupted
        ttl = config.fix.approval_ttl_minutes * 60
        stored = await self._store_change(fix_id, self._mine(("choosing",), _picked(choice), ttl=ttl))
        if stored is None:
            self._plans.pop(fix_id, None)
            return
        try:
            await asyncio.to_thread(self._create, stored.document, plan)
        except KubeApiError as exc:
            log.warning("fix %s: the RemediationFix cannot be created (%s)", fix_id, exc.status)
            error = f"the RemediationFix cannot be created: {readable(exc)}"
            broke = failed(error, "The plan could not be handed to the fixer.")
            await self._store_change(fix_id, self._mine(("checking",), broke))

    def _case(self, trigger: Mapping[str, Any], seed: int) -> _Case:
        """Collect the evidence and compute the candidates. Blocking."""
        kind, ref = trigger["type"], trigger["id"]
        policy = self._policy or operator_policy(self.settings.remediation, self._namespace)
        solved = f"The {kind} is resolved, so there is nothing to fix."
        # What did not work before for this trigger is not offered again.
        same = FixFilter(states=("undone",), **{kind: ref})
        since = seconds_after(self._now(), -TRIED_S)
        undone = self._store.list_fixes(same, limit=TRIED_FIXES).items
        tried = tried_changes(fix for fix in undone if fix["created_at"] >= since)
        if kind == "finding":
            finding = self._store.get_finding(ref)
            if finding is None or finding["status"] == "resolved":
                return _Case(Plan((), (), seed), solved=solved)
            entry, snapshot = self._kb().by_id().get(str(finding["kb_id"])), self._snapshot()
            plan = plan_finding(finding, entry, snapshot, policy, seed=seed, tried=tried)
            return _Case(plan, lambda config: prepare_finding(plan, finding, entry, snapshot, config))
        incident = self._store.get_incident(ref)
        if incident is None or incident["state"] == "resolved":
            return _Case(Plan((), (), seed), solved=solved)
        linked = [*incident["linked_changes"], incident["cause"].get("change_id")]
        changes = list(self._store.get_changes([c for c in linked if c]).values())
        snapshot, now = self._snapshot(), self._clock()  # taken while the incident is open
        plan = plan_incident(incident, changes, snapshot, policy, now=now, seed=seed, tried=tried)
        case = incident_case(incident, changes, snapshot, now)
        return _Case(plan, lambda config: prepare_incident(plan, case, config))

    async def _pick(self, fix_id: str, prepared: Prepared) -> Choice:
        """The model's pick, or the first by rule when there is none."""
        provider = self._provider()

        async def audit(question: Question, attempt: Attempt, number: int) -> None:
            # Written before anything else is sent (AGENTS.md rule 16), as in `remediation.jobs`.
            PROVIDER_REQUESTS.labels(provider=provider.name, outcome=attempt.outcome).inc()
            PROVIDER_SECONDS.labels(provider=provider.name).observe(attempt.latency_ms / 1000.0)
            call = provider_call(
                question, attempt, number, provider=provider, config=prepared.config, fix_id=fix_id
            )
            await asyncio.to_thread(self._store.add_provider_calls, [call])

        try:
            choice = await ask(prepared, provider, on_attempt=audit)
        except Exception as exc:  # noqa: BLE001 - the list is worth more than the pick
            log.warning("fix %s: the pick broke (%s)", fix_id, exc.__class__.__name__)
            return by_rules(prepared.plan, f"internal error ({exc.__class__.__name__})")
        if choice.latency_ms is not None:
            FIX_CHOICE_SECONDS.observe(choice.latency_ms / 1000.0)
        return choice

    def _create(self, record: Record, plan: Plan) -> None:
        body = manifest(record["id"], self._namespace, record["trigger"], plan, record["expires_at"])
        try:
            self._kube.request("POST", self._path(), body=body, timeout=REQUEST_S)
        except KubeApiError as exc:
            if exc.status != 409:  # 409: an earlier try arrived, and only its answer was lost
                raise

    async def _store_change(self, fix_id: str, decide: Decide) -> Changed | None:
        return await asyncio.to_thread(self._change, fix_id, decide)

    def _claim(self, facts: Facts) -> Change | None:
        fix = facts.fix
        if fix is None or fix.document["state"] != "planning" or fix.owner is not None:
            return None
        return Change(values={"owner": self._identity})

    def _mine(self, states: tuple[str, ...], change: Change, *, ttl: int | None = None) -> Decide:
        """The change, while the fix is still in one of these states and belongs to this process. A person
        or the pause may have ended it meanwhile. `ttl`: the plan expires so many seconds from now."""

        def decide(facts: Facts) -> Change | None:
            fix = facts.fix
            if fix is None or fix.document["state"] not in states or fix.owner != self._identity:
                return None
            if ttl is None:
                return change
            return Change(change.steps, {**change.values, "expires_at": seconds_after(facts.now, ttl)})

        return decide


def _signs(record: Record | None) -> list[Any]:
    """What a person who watches a fix wants to hear about, besides its state."""
    watched = (record or {}).get("verification") or {}
    return [watched.get("verdict"), *((s["name"], s["result"]) for s in watched.get("signals") or ())]


def _nothing(plan: Plan) -> str:
    if not plan.candidates:
        return "KubePulse knows no change that would repair this."
    return "There are possible changes, but none of them can be approved here. They are advice."


def _picked(choice: Choice) -> Change:
    if choice.by == "model":
        text = "The model picked " + (choice.candidate_id or "none of the changes")
    else:
        text = f"{choice.candidate_id} is first in the fixed order"
        if choice.error is not None and not choice.error.startswith("off"):
            text += f", because the model gave no answer ({choice.error.partition(':')[0]})"
    return Change(
        (Step("checking", f"{text}. The fixer tries the changes without keeping them."),),
        {"choice": choice.to_dict(), "choice_ms": choice.latency_ms if choice.by == "model" else None},
    )
