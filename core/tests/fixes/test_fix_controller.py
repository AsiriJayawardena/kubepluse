"""Core's side of a fix when something goes wrong: restarts, two replicas, lost answers, a resource that is
gone, the pause and the switch, and the order of the refusals (api.md, "Fixes")."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fixcore import APPLIED, V1, V2, Bench, NotPossible, bench, image, made, new_pods, refused, web
from fixfixtures import s4, s14
from kubepulse.fixes.refusals import Approval
from kubepulse.remediation.jobs import JobRefused
from kubepulse.remediation.provider import ProviderError
from kubepulse.service.crds import REMEDIATION_FIXES
from kubepulse.service.kube import KubeApiError
from kubepulse.store.fixes import IN_HAND, Change, Step
from logfixtures import REASON, crash, crash_log

PAUSED = "remediation.fix.paused"


def pause(b: Bench, value: bool = True) -> None:
    b.store.save_settings_overrides(set_values={PAUSED: value}, reset=[], actor="Bea", request_id=None)


def waiting(tmp_path: Path, **options: Any) -> Bench:
    b = web(tmp_path, **options)
    b.plan()
    return b


def gone(b: Bench) -> None:
    b.server.update(b.resource(), event_type="DELETED")


# ---------------------------------------------------------------- planning


def test_nothing_to_offer(tmp_path: Path) -> None:
    world = s4()
    b = Bench(tmp_path, world.objects, namespaces=["shop"]).add_incident(world)
    b.ask()
    fix = b.run_until("no_action", at_most=10)
    assert (fix["candidates"], fix["plan_hash"], fix["choice"]) == ([], None, None)
    assert not b.leader.api.calls


def test_only_advice_when_the_namespace_is_not_listed(tmp_path: Path) -> None:
    b = web(tmp_path, namespaces=["elsewhere"])
    b.ask()
    fix = b.run_until("no_action", at_most=10)
    [advice] = fix["candidates"]
    assert (advice["action"], advice["approvable"]) == ("rollback_change", False)
    assert not b.leader.api.calls


def test_the_model_picks(tmp_path: Path) -> None:
    b = web(tmp_path, answers=[{"reason": "The image does not exist.", "choice": "A1", "citations": ["C1"]}])
    fix = b.plan()
    assert fix["choice"]["by"] == "model"
    assert fix["pack"]["items"]
    [call] = b.store.list_provider_calls(fix_id=b.fix_id)
    assert (call["kind"], call["fix_id"]) == ("fix_choice", b.fix_id)


@pytest.mark.parametrize("switch", [True, False])
def test_the_model_reads_the_last_log_only_with_the_switch(tmp_path: Path, switch: bool) -> None:
    answer = {"reason": "v2 cannot log in.", "choice": "A1", "citations": ["L1" if switch else "I1"]}
    b = bench(tmp_path, crash(crash_log()), "shop", answers=[answer])
    b.config["agent"] = {"logTemplates": {"enabled": True}}
    b.config["remediation"]["grounding"] = {"logPatterns": switch}
    b.restart_core()
    fix = b.plan()
    version = "choose.v2" if switch else "choose.v1"
    assert (fix["choice"]["by"], fix["choice"]["prompt_version"]) == ("model", version)
    assert ("L1" in [i["id"] for i in fix["pack"]["items"]]) is switch
    [call] = b.store.list_provider_calls(fix_id=b.fix_id)
    assert call["params"]["prompt_version"] == version
    assert (REASON in call["prompt_redacted"]) is switch


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (ProviderError("timeout", "no answer in 300 s"), "timeout"),
        (ProviderError("unreachable", "connection refused"), "unreachable"),
        ("I would restart it.", "bad answer"),
        ({"reason": "x", "choice": "A9", "citations": ["C1"]}, "bad answer"),
    ],
)
def test_without_an_answer_the_fixed_order_decides(tmp_path: Path, answer: Any, error: str) -> None:
    fix = waiting(tmp_path, answers=[answer, answer]).fix()
    assert (fix["choice"]["by"], fix["choice"]["candidate_id"]) == ("rules", "A1")
    assert fix["choice"]["error"].startswith(error)


def test_a_model_that_breaks_the_plan_is_a_failed_fix(tmp_path: Path) -> None:
    b = web(tmp_path)
    b.entries = None  # type: ignore[assignment]
    b.store.get_incident = lambda _: 1 / 0  # type: ignore[assignment, method-assign, return-value]
    b.ask()
    fix = b.run_until("failed", at_most=10)
    assert fix["error"] == "internal error (ZeroDivisionError)"


def test_the_fixer_does_not_run(tmp_path: Path) -> None:
    b = web(tmp_path)
    b.fixer_works = False
    b.ask()
    b.run(290, every=10)
    assert b.fix()["state"] == "checking"
    fix = b.run_until("failed", at_most=30)
    assert "did not check the plan within 5 minutes" in fix["error"]
    b.run(4)
    assert b.resource()["spec"]["withdrawn"] is True


def test_every_dry_run_failed(tmp_path: Path) -> None:
    from fixerfake import no

    b = web(tmp_path)

    def stopped(call: Any, when: str) -> None:
        if when == "before" and call.dry_run and call.method == "PATCH":
            raise no(422, "Invalid", 'admission webhook "policy" denied the request')

    b.server.hooks.append(stopped)
    b.ask()
    fix = b.run_until("refused", at_most=60)
    assert fix["candidates"][0]["dry_run"]["result"] == "fail"
    assert "denied the request" in fix["candidates"][0]["not_approvable_reason"]
    assert fix["error"]


# ---------------------------------------------------------------- lost requests


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_lost_answer_does_no_harm(tmp_path: Path, when: str) -> None:
    b = web(tmp_path)
    if when == "after":  # the client's own retry then finds the object
        b.leader.api.lose("POST", when)
        b.ask()
        b.run(10)
        assert b.fix()["state"] == "failed"  # nobody knows whether it was created...
        b.run(4)
        assert b.resource()["spec"]["withdrawn"] is True  # ... so what was created is withdrawn
        b.ask()
        b.run_until("awaiting_approval", at_most=60)
    else:
        b.plan()
    b.approve()
    b.leader.api.lose("PATCH", when)
    b.run_until("verifying", at_most=30)
    b.deploy("s14-web", pods=new_pods())
    b.run(100, every=5)
    b.leader.api.lose("PATCH", when)  # the verdict
    b.run_until("fixed", at_most=60)
    assert image(b) == V1


def test_the_api_server_is_away_for_less_than_two_minutes(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    b.leader.api.away = True
    b.approve()
    b.run(110, every=5)
    assert b.fix()["state"] == "applying"
    b.leader.api.away = False
    b.run_until("verifying", at_most=20)
    assert image(b) == V1


def test_the_api_server_is_away_for_too_long(tmp_path: Path) -> None:
    """The approval is only used within 2 minutes, so an old decision never surprises anybody."""
    b = waiting(tmp_path)
    b.leader.api.away = True
    b.approve()
    b.run(130, every=5)
    b.leader.api.away = False
    b.run_until("refused", at_most=300, every=5)
    assert image(b) == V2
    b.run(10)
    assert (b.resource()["spec"]["withdrawn"], image(b)) == (True, V2)


def test_an_approval_that_is_too_old_is_withdrawn(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    b.approve()
    b.run(130, core=False, fixer=False)
    fix = b.run_until("refused", at_most=30)
    assert "did not use the approval in time" in fix["error"]
    assert (image(b), b.resource()["spec"]["withdrawn"]) == (V2, True)
    assert "approval" not in b.resource()["spec"]


def test_nothing_is_sent_while_nobody_can_say_how_things_are_before(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    b.leader.behind = True
    b.approve()
    b.run(60)
    assert "approval" not in b.resource()["spec"]
    b.leader.behind = False
    b.run_until("verifying", at_most=30)


# ---------------------------------------------------------------- a new core, or another one


@pytest.mark.parametrize("state", ["choosing", "checking"])
def test_a_plan_does_not_survive_a_restart(tmp_path: Path, state: str) -> None:
    b = web(tmp_path)
    b.fixer_works = False
    b.ask()
    b.run(4)
    assert b.fix()["state"] == "checking"
    if state == "choosing":
        with b.store.engine.begin() as connection:
            connection.exec_driver_sql("UPDATE fixes SET state = 'choosing'")
    b.restart_core()
    fix = b.run_until("failed", at_most=10)
    assert fix["error"] == "interrupted"
    b.run(4)
    assert b.resource()["spec"]["withdrawn"] is True


def test_a_request_that_nobody_took_waits_for_the_next_leader(tmp_path: Path) -> None:
    b = web(tmp_path)
    b.ask()
    b.restart_core()
    b.run_until("awaiting_approval", at_most=30)


def test_a_restart_after_the_plan_changes_nothing(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    b.restart_core()
    b.run(20)
    assert b.fix()["state"] == "awaiting_approval"
    b.approve()
    b.restart_core()  # the approval is stored and was not sent yet
    b.run_until("verifying", at_most=30)
    b.restart_core()
    b.deploy("s14-web", pods=new_pods())
    b.run_until("fixed", at_most=160)
    assert b.audit().count(APPLIED) == 1


def test_another_replica_takes_the_requests(tmp_path: Path) -> None:
    b = web(tmp_path)
    follower = b.another_core()
    b.ask(follower)
    b.run_until("awaiting_approval", at_most=30)
    b.look(follower)
    b.approve(core=follower)
    assert not [c for c in follower.api.calls if c.method != "GET"], "only the leader writes the resource"
    b.run_until("verifying", at_most=30)
    b.do("undo", follower)
    b.run_until("undone", at_most=20)


def test_of_two_approvals_at_the_same_moment_one_counts(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    fix = b.fix()
    cores = [b.leader, b.another_core()]
    start, answers = threading.Barrier(2), []

    def approve(number: int) -> None:
        wanted = Approval(fix["plan_hash"], "A1", f"person {number}", "token")
        start.wait()
        try:
            asyncio.run(cores[number].controller.approve(b.fix_id, wanted))
            answers.append("stored")
        except JobRefused as exc:
            answers.append(exc.problem_type)

    threads = [threading.Thread(target=approve, args=(n,)) for n in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(answers) == ["stored", "wrong-state"]
    assert b.states().count("applying") == 1


def test_a_late_watch_never_loses_a_fix(tmp_path: Path) -> None:
    """A new leader's watch does not know the resource yet. The API server does."""
    b = made(tmp_path)
    late = b.restart_core()
    late.watch.replace("remediationfixes", [])
    late.late = True
    b.run(20)
    assert b.fix()["state"] == "verifying"


# ---------------------------------------------------------------- the resource is gone


def test_a_deleted_plan_cannot_be_approved_any_more(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    gone(b)
    fix = b.run_until("refused", at_most=10)
    assert "is gone" in fix["error"]


def test_a_resource_deleted_after_the_write_leaves_the_command(tmp_path: Path) -> None:
    b = made(tmp_path)
    gone(b)
    b.look(b.leader)
    refusal = refused(lambda: b.do("undo"))
    assert (refusal.problem_type, "by hand" in refusal.detail) == ("wrong-state", True)
    fix = b.run_until("undo_failed", at_most=10)
    assert fix["undo"]["command"].startswith("kubectl patch deployment.apps/s14-web")
    assert fix["undo"]["error"].startswith("The RemediationFix is gone")
    assert set(fix["undo"]) == {
        *("reason", "requested_by", "result", "started_at", "completed_at", "remaining"),
        *("changed_by", "error", "command", "acknowledged"),
    }
    assert image(b) == V1  # nobody touched it
    b.do("acknowledge", stated_name="Ada")
    b.ask()  # a new fix may be asked for, but the old image is back already
    b.run_until("no_action", at_most=10)


def test_an_undo_asked_for_before_core_heard_that_the_resource_is_gone(tmp_path: Path) -> None:
    b = made(tmp_path)
    gone(b)
    b.do("undo")
    fix = b.run_until("undo_failed", at_most=10)
    assert fix["undo"]["command"].startswith("kubectl patch deployment.apps/s14-web")


def test_a_resource_deleted_after_the_verdict_was_good(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.deploy("s14-web", pods=new_pods())
    b.run(100)
    b.fixer_works = False
    while b.fix()["verification"]["verdict"] is None:
        b.run(2)
    assert b.fix()["state"] == "verifying"
    gone(b)
    b.run_until("fixed", at_most=10)


# ---------------------------------------------------------------- the pause


def test_the_pause_ends_what_waits(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    pause(b)
    assert refused(b.approve).problem_type == "fix-paused"
    fix = b.run_until("rejected", at_most=10)
    assert fix["timeline"][-1]["text"] == "Fixing was paused by Bea."
    assert b.audit()[-1] == ("Bea", "fix.reject")
    b.run(4)
    assert b.resource()["spec"]["withdrawn"] is True
    refusal = refused(b.ask)
    assert (refusal.problem_type, refusal.extra["reason"]) == ("fix-paused", "Fixing was paused by Bea.")
    pause(b, False)
    b.plan()


def test_the_pause_takes_back_an_approval_that_was_not_used(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    b.approve()
    pause(b)
    fix = b.run_until("refused", at_most=10)
    assert fix["error"] == "Fixing was paused by Bea. Nothing was changed."
    assert image(b) == V2


def test_the_pause_does_not_stop_the_watch(tmp_path: Path) -> None:
    b = made(tmp_path)
    pause(b)
    b.deploy("s14-web", new=1, ready=3, total=4)
    b.do("undo")
    b.run_until("undone", at_most=20)


def test_paused_in_the_chart(tmp_path: Path) -> None:
    b = web(tmp_path, paused=True)
    assert refused(b.ask).extra["reason"] == "Fixing is paused in the chart (remediation.fix.paused)."
    pause(b, False)  # the stored value wins
    b.plan()


# ---------------------------------------------------------------- the switch


def test_switched_off_before_the_approval(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    off = b.restart_core(enabled=False)
    b.fixer_works = False
    assert refused(b.approve).problem_type == "fix-disabled"
    fix = b.run_until("rejected", at_most=10)
    assert "switched off" in fix["timeline"][-1]["text"]
    assert not off.api.calls, "core may not read the resource any more"
    for ask in (b.ask, lambda: b.do("undo"), lambda: b.do("keep"), lambda: b.do("reject", reason="")):
        assert refused(ask).problem_type == "fix-disabled"


def test_switched_off_while_a_change_is_watched(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.fixer_works = False
    off = b.restart_core(enabled=False)
    fix = b.run_until("undo_failed", at_most=10)
    assert fix["undo"]["command"].startswith("kubectl patch")
    assert "switched off" in fix["undo"]["error"]
    assert off.controller.counts()["undo_failed"] == 1
    policy = off.controller.policy_document()
    assert (policy["enabled"], policy["unacknowledged_fix_id"]) == (False, b.fix_id)
    b.do("acknowledge", stated_name="Ada")  # the one thing that still works
    assert off.controller.counts()["undo_failed"] == 0
    assert not off.api.calls


# ---------------------------------------------------------------- a person


def test_a_person_declines(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    fix = b.do("reject", reason="Not now.")
    assert (fix["state"], fix["timeline"][-1]["text"]) == ("rejected", "Declined by token: Not now.")
    b.run(4)
    assert b.resource()["spec"]["withdrawn"] is True
    assert refused(lambda: b.do("reject", reason="")).problem_type == "wrong-state"


def test_nobody_decides(tmp_path: Path) -> None:
    b = waiting(tmp_path, approval_ttl_minutes=5)
    b.clock.seconds += 300
    assert refused(b.approve).status == 410
    fix = b.run_until("expired", at_most=10)
    assert refused(b.approve).problem_type == "expired"
    assert fix["approval"] is None


CASES: dict[str, tuple[Callable[[Bench], Any], int, str]] = {
    "another plan": (lambda b: b.approve(plan_hash="0" * 64), 409, "plan-changed"),
    "an unknown candidate": (lambda b: b.approve("A6"), 409, "not-approvable"),
    "no name": (lambda b: b.approve(stated_name=" "), 422, "validation"),
    "a long name": (lambda b: b.approve(stated_name="x" * 81), 422, "validation"),
}


@pytest.mark.parametrize("case", CASES)
def test_an_approval_that_is_refused(tmp_path: Path, case: str) -> None:
    ask, status, kind = CASES[case]
    b = waiting(tmp_path)
    refusal = refused(lambda: ask(b))
    assert (refusal.status, refusal.problem_type) == (status, kind)
    assert b.fix()["state"] == "awaiting_approval"
    assert b.fix()["approval"] is None


def test_the_order_of_the_refusals(tmp_path: Path) -> None:
    """Every reason at the same time. Each one that goes away shows the next."""
    b = waiting(tmp_path)
    first = b.fix_id
    path = "/spec/template/spec/containers/0/image"
    b.server.edit("deployments", "s14-web", {"op": "replace", "path": path, "value": "web:3"})
    b.look(b.leader)
    b.leader.late = True
    pause(b)
    b.leader.ready = False

    def why(**changes: Any) -> tuple[int, str]:
        refusal = refused(lambda: b.approve(**changes))
        return refusal.status, refusal.problem_type

    assert why(plan_hash="0" * 64) == (409, "fix-paused")
    pause(b, False)
    b.fix_id = "fx_" + "0" * 16
    unknown = Approval("0" * 64, "A1", "Ada", "token")
    refusal = refused(lambda: asyncio.run(b.leader.controller.approve(b.fix_id, unknown)))
    assert (refusal.status, refusal.problem_type) == (404, "not-found")
    b.fix_id = first
    assert why(plan_hash="0" * 64) == (503, "cache-not-synced")
    b.leader.ready = True
    assert why(plan_hash="0" * 64) == (409, "plan-changed")
    assert why() == (409, "plan-changed")  # the image is another one now


def test_one_change_at_a_time(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    with b.store.engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO fixes (id, state, trigger_type, trigger_id, ask_model, requested_by, candidates, "
            "dropped, timeline, created_at, updated_at, undo_requests) VALUES ('fx_other', 'verifying', "
            "'finding', 'f_2', 0, 'token', '[]', '[]', '[]', '2026-12-17T10:00:00Z', "
            "'2026-12-17T10:00:00Z', 0)"
        )
    refusal = refused(b.approve)
    assert (refusal.problem_type, refusal.extra) == ("fix-in-progress", {"fix_id": "fx_other"})


def test_not_more_than_the_limit_in_an_hour(tmp_path: Path) -> None:
    b = made(tmp_path, max_per_hour=1)
    b.do("undo")
    b.run_until("undone", at_most=20)
    b.plan()
    refusal = refused(b.approve)
    assert (refusal.status, refusal.problem_type) == (429, "too-many-fixes")
    assert 3400 < int((refusal.headers or {})["Retry-After"]) <= 3600


def test_the_same_incident_gets_one_fix_at_a_time(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    refusal = refused(b.ask)
    assert (refusal.problem_type, refusal.extra) == ("fix-in-progress", {"fix_id": b.fix_id})
    b.trigger = ("incident", "i_unknown")
    assert refused(b.ask).problem_type == "not-found"


def test_only_so_many_jobs(tmp_path: Path) -> None:
    b = web(tmp_path, config={})
    b.config["remediation"]["limits"] = {"concurrentJobs": 1}
    b.restart_core()
    b.ask()
    other = {**s14().incident, "id": "i_0000000000000002"}
    b.store.save_incidents([other])
    b.trigger = ("incident", other["id"])
    refusal = refused(b.ask)
    assert (refusal.status, refusal.problem_type) == (429, "too-many-jobs")


# ---------------------------------------------------------------- what stays in the cluster


def test_a_resource_without_a_record_is_withdrawn(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    with b.store.engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM fixes")
    b.run(4)
    assert b.resource()["spec"]["withdrawn"] is True
    assert "approval" not in b.resource()["spec"]


def test_old_resources_are_deleted_and_the_record_stays(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.do("undo")
    b.run_until("undone", at_most=20)
    b.clock.seconds += 6 * 86400
    b.run(4)
    b.resource()
    b.clock.seconds += 86400 + 3600
    b.run(4)
    with pytest.raises(AssertionError, match="there is no remediationfixes"):
        b.resource()
    assert b.fix()["state"] == "undone"


def test_a_failed_undo_stays_until_a_person_has_seen_it(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.fixer_works = False
    fix = b.resource()
    fix["status"] |= {
        "phase": "UndoFailed",
        "message": "refused",
        "undo": {"requestCount": 0, "result": "failed"},
    }
    b.server.update(fix)
    b.run_until("undo_failed", at_most=10)
    b.clock.seconds += 30 * 86400
    b.run(4)
    b.resource()
    b.do("acknowledge", stated_name="Ada")
    b.clock.seconds += 700
    b.run(4)
    with pytest.raises(AssertionError, match="there is no remediationfixes"):
        b.resource()


# ---------------------------------------------------------------- the ways to a change


def test_nothing_but_an_approval_leads_to_a_change(tmp_path: Path) -> None:
    """The fixer waits, whatever core's rounds do."""
    b = waiting(tmp_path)
    b.run(600, every=10)
    assert (b.fix()["state"], image(b), b.phase()) == ("awaiting_approval", V2, "Checked")
    assert not [c for c in b.server.calls if c.write]


def test_only_the_approve_route_may_approve() -> None:
    """Every call of `approve` in core, and everything that builds an approval for the resource."""
    core = Path(__file__).parents[2] / "kubepulse"
    found = {
        path.relative_to(core).as_posix()
        for path in core.rglob("*.py")
        if any(word in path.read_text("utf-8") for word in (".approve(", "approving(", "approval_patch("))
    }
    assert found <= {
        "api/routes/fixes.py",
        "fixes/controller.py",
        "fixes/follow.py",
        "fixes/refusals.py",
        "fixes/resource.py",
    }


def test_the_bench_would_notice_a_forbidden_request(tmp_path: Path) -> None:
    b = waiting(tmp_path)
    path = REMEDIATION_FIXES.path(namespace="kubepulse-system", name=b.resource()["metadata"]["name"])
    merge = {"content_type": "application/merge-patch+json", "timeout": 5, "retry": False}
    with pytest.raises(NotPossible, match="planHash"):
        b.leader.api.request("PATCH", path, body={"spec": {"planHash": "0" * 64}}, **merge)
    with pytest.raises(NotPossible, match="status"):
        b.leader.api.request("PATCH", path + "/status", body={"spec": {}}, **merge)
    with pytest.raises(NotPossible, match="no permission"):
        b.leader.api.request(
            "GET", "/apis/apps/v1/namespaces/s14/deployments/s14-web", timeout=5, retry=False
        )


def test_a_change_of_state_needs_a_step() -> None:
    assert IN_HAND == ("applying", "verifying", "undoing")
    assert Change((Step("fixed", "x"),)).values == {}


# ---------------------------------------------------------------- the policy


def test_what_the_dashboard_hears(tmp_path: Path) -> None:
    b = web(tmp_path)
    policy = b.leader.controller.policy_document()
    assert (policy["enabled"], policy["paused"], policy["fixer"]["ready"]) == (True, False, False)
    b.heartbeat()
    b.clock.seconds += 6
    assert b.leader.controller.policy_document()["fixer"]["ready"] is True
    b.clock.seconds += 40
    assert b.leader.controller.policy_document()["fixer"]["ready"] is False
    pause(b)
    policy = b.leader.controller.policy_document()
    assert (policy["paused"], policy["pause_reason"]) == (True, "Fixing was paused by Bea.")


# ---------------------------------------------------------------- the loop


def test_the_loop_goes_on_after_a_round_that_broke(tmp_path: Path) -> None:
    b = web(tmp_path)
    b.look(b.leader)
    controller, rounds = b.leader.controller, []
    whole = controller.turn

    async def turn() -> None:
        rounds.append(1)
        if len(rounds) == 1:
            raise RuntimeError("broken")
        await whole()

    controller.turn = turn  # type: ignore[method-assign]

    async def go() -> None:
        task = asyncio.create_task(controller.run())
        while len(rounds) < 1:
            await asyncio.sleep(0.01)
        assert controller.failures == 1
        await controller.submit(b.trigger, model=False, actor="token")  # it wakes the loop
        while not controller._jobs:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(asyncio.wait_for(go(), 20))
    assert controller.failures == 0


# ---------------------------------------------------------------- the fixer does not come back


def without_fixer(b: Bench, seconds: float) -> dict[str, Any]:
    b.fixer_works = False
    b.run(seconds, every=10)
    return b.fix()


def test_a_bad_change_is_reported_when_the_fixer_does_not_come_back(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.deploy("s14-web", new=3, ready=0, pods=new_pods(ready=False, waiting=("CrashLoopBackOff", "back-off")))
    assert without_fixer(b, 60)["verification"]["verdict"] == "does_not_work"
    assert refused(lambda: b.do("undo")).problem_type == "wrong-state"
    fix = without_fixer(b, 300)
    assert (fix["state"], image(b)) == ("undo_failed", V1)
    assert "fixer does not answer" in fix["undo"]["error"]
    assert fix["undo"]["command"].startswith("kubectl patch deployment.apps/s14-web")
    assert b.leader.controller.policy_document()["unacknowledged_fix_id"] == b.fix_id
    b.fixer = b.another_fixer()  # it comes back, and finishes what was decided
    b.fixer_works = True
    fix = b.run_until("undone", at_most=300)
    assert (image(b), fix["undo"]["reason"]) == (V2, "does_not_work")


def test_a_change_without_a_verdict_is_reported_when_its_time_is_over(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.leader.ready = False  # nobody can say anything about it...
    without_fixer(b, 640)
    b.leader.ready = True
    assert without_fixer(b, 290)["state"] == "verifying"
    assert without_fixer(b, 60)["state"] == "undo_failed"


def test_a_good_change_stays_when_the_fixer_does_not_come_back(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.deploy("s14-web", pods=new_pods())
    fix = without_fixer(b, 480)
    assert (fix["state"], fix["verification"]["verdict"], image(b)) == ("fixed", "works", V1)
    b.fixer = b.another_fixer()  # hours later, the fixer hears the verdict and does not undo anything
    b.fixer_works = True
    b.clock.seconds += 7200
    b.run(900, every=10)
    assert (image(b), b.phase()) == (V1, "Done")


@pytest.mark.parametrize("phase", ["Applying", "Undoing"])
def test_a_fixer_that_stops_in_the_middle(tmp_path: Path, phase: str) -> None:
    b = made(tmp_path) if phase == "Undoing" else waiting(tmp_path)
    if phase == "Undoing":
        b.do("undo")
    else:
        b.approve()
    ours = lambda call: call.write  # noqa: E731
    b.server.lose(ours, "before", times=1000)
    b.run(10)
    assert b.phase() == phase
    fix = without_fixer(b, 330)
    assert fix["state"] == "undo_failed"
    assert fix["undo"]["error"]


def test_a_fixer_that_is_alive_gets_more_time(tmp_path: Path) -> None:
    """After an outage it waits for fresh signals, and it tries a refused undo again: 10 minutes each."""
    b = made(tmp_path)
    b.do("undo")
    b.fixer_works = False

    for _ in range(140):
        b.heartbeat()
        b.run(10, every=10)
    assert b.fix()["state"] == "verifying"
    for _ in range(20):
        b.heartbeat()
        b.run(10, every=10)
    assert b.fix()["state"] == "undo_failed"


def test_an_outage_of_the_api_server_is_not_the_silence_of_the_fixer(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.do("undo")
    b.fixer_works = False
    b.leader.behind = True
    b.run(3600, every=30)
    b.leader.behind = False
    b.run(60, every=10)
    assert b.fix()["state"] == "verifying"
    b.fixer_works = True
    b.run_until("undone", at_most=60)


# ---------------------------------------------------------------- off, and on again


def off_and_on(b: Bench, seconds: float = 3600) -> None:
    """The operator switches the feature off and on again. The fixer is a new process then."""
    b.fixer_works = False
    b.restart_core(enabled=False)
    b.run(10)
    b.clock.seconds += seconds


def on_again(b: Bench) -> None:
    b.restart_core()
    b.fixer = b.another_fixer()
    b.fixer_works = True


def test_what_a_person_has_taken_over_is_not_undone_after_the_feature_is_back(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.deploy("s14-web", pods=new_pods())
    off_and_on(b)
    b.do("acknowledge", stated_name="Ada")
    on_again(b)
    b.run(900, every=5)
    assert (image(b), b.phase()) == (V1, "Done")
    assert (b.fix()["state"], b.fix()["undo"]["acknowledged"]["stated_name"]) == ("undo_failed", "Ada")
    assert b.leader.controller.policy_document()["unacknowledged_fix_id"] is None


def test_what_nobody_has_seen_is_undone_after_the_feature_is_back(tmp_path: Path) -> None:
    b = made(tmp_path)
    off_and_on(b)
    assert b.fix()["state"] == "undo_failed"
    on_again(b)
    fix = b.run_until("undone", at_most=900, every=5)
    assert (image(b), fix["undo"]["reason"]) == (V2, "no_verdict")
    assert ("kubepulse-fixer", "fix.undo") in b.audit()


def test_a_good_verdict_that_was_not_delivered_reaches_the_new_fixer(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.deploy("s14-web", pods=new_pods())
    b.fixer_works = False

    def cut(call: Any, when: str) -> None:
        if when == "before" and call.method == "PATCH":
            raise KubeApiError(0, "unreachable (ProtocolError)")

    b.leader.api.hooks.append(cut)
    while b.fix()["verification"]["verdict"] is None:
        b.run(2)
    off_and_on(b)
    assert b.fix()["state"] == "fixed"
    on_again(b)
    b.run(900, every=5)
    assert (image(b), b.phase()) == (V1, "Done")


def test_an_old_change_without_a_record_is_left_alone(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.fixer_works = False
    with b.store.engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM fixes")
    b.clock.seconds += 2 * 86400
    on_again(b)
    b.run(900, every=5)
    assert (image(b), b.phase()) == (V1, "Done")
