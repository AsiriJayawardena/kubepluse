"""The approved fixes over HTTP (api.md, "Fixes"; data-formats §11).

First with the bench of tests/fixes (a clock that jumps, so every state can be reached): the answers have
every field of the stored document, a person's decisions, and each refusal as a problem document. Then with
the whole core service, its watches and the real fixer on a fake API server, on the real clock.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast, get_args

import pytest
from fastapi.testclient import TestClient

from fixcore import FIXES, LEASE, V1, V2, Bench, CoreApi
from fixerfake import NAMESPACE, FixerServer, no
from fixfixtures import s8, s14
from kubepulse.api.app import create_app, openapi_document
from kubepulse.api.auth import Authenticator
from kubepulse.api.fix_models import FixAction, FixState
from kubepulse.fixer.allow import AllowList
from kubepulse.fixer.api import FixerApi
from kubepulse.fixer.loop import Fixer
from kubepulse.fixer.metrics import FixerMetrics
from kubepulse.fixes.model import ACTIONS
from kubepulse.kb.loader import load_kb
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.serve import ServeArgs, ServeError, build
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.fixes import STATES
from kubepulse.store.repo import Store

from conftest import KEEP_ALL, SCHEMA_PATH, TEST_KB
from kubefake import FakeKubeClient

TOKEN = "s3cr3t-fix-token"  # noqa: S105 - test token
AUTH = {"Authorization": f"Bearer {TOKEN}"}
IMAGE = "/spec/template/spec/containers/0/image"


class Http:
    """The API over a bench's controller and store."""

    def __init__(self, tmp_path: Path, b: Bench, auth: str = "token") -> None:
        self.b = b
        token_file = tmp_path / "token"
        token_file.write_text(TOKEN, encoding="utf-8")
        controller = b.leader.controller
        core = SimpleNamespace(fixes=controller, store=b.store, settings=controller.settings)
        mode = "token" if auth == "token" else "none"
        app = create_app(cast(CoreService, core), Authenticator(mode, token_file), manage_lifecycle=False)
        self.client = TestClient(app, headers=AUTH if auth == "token" else {})

    def ask(self, **body: Any) -> str:
        kind, ident = self.b.trigger
        answer = self.client.post(f"/api/v1/{kind}s/{ident}/fixes", json=body)
        assert answer.status_code == 202, answer.text
        assert answer.headers["location"] == f"/api/v1/fixes/{answer.json()['id']}"
        self.b.fix_id = answer.json()["id"]
        return self.b.fix_id

    def fix(self) -> dict[str, Any]:
        """The fix as the API gives it. It is the stored document, with every field in its order."""
        found = self.client.get(f"/api/v1/fixes/{self.b.fix_id}")
        assert found.status_code == 200, found.text
        stored = self.b.fix()
        assert found.json() == stored
        [listed] = self.client.get("/api/v1/fixes", params={"limit": 1}).json()["items"]
        assert listed == {k: v for k, v in stored.items() if k not in ("pack", "timeline")}
        return stored

    def post(self, what: str, **body: Any) -> Any:
        return self.client.post(f"/api/v1/fixes/{self.b.fix_id}/{what}", json=body or None)

    def approve(self, **changes: Any) -> Any:
        fix = self.b.fix()
        wanted = {"plan_hash": fix["plan_hash"], "candidate_id": "A1", "stated_name": "Ada"}
        return self.post("approve", **{**wanted, **changes})


def web(tmp_path: Path, auth: str = "token", **options: Any) -> Http:
    world = s14()
    b = Bench(tmp_path, world.objects, **{"namespaces": ["s14"], **options})
    return Http(tmp_path, b.add_incident(world), auth)


def problem(answer: Any, status: int, kind: str) -> dict[str, Any]:
    assert answer.headers["content-type"] == "application/problem+json", answer.text
    body: dict[str, Any] = answer.json()
    assert (answer.status_code, body["type"].rsplit("/", 1)[-1].rsplit(":", 1)[-1]) == (status, kind), body
    return body


# ---------------------------------------------------------------- the shapes


def test_from_the_request_to_the_undo(tmp_path: Path) -> None:
    http = web(
        tmp_path, answers=[{"reason": "The image does not exist.", "choice": "A1", "citations": ["C1"]}]
    )
    b = http.b
    http.ask()
    assert http.fix()["state"] == "planning"
    b.run(2, fixer=False)
    assert http.fix()["state"] == "checking"
    b.run_until("awaiting_approval", at_most=30)
    waiting = http.fix()
    assert (waiting["choice"]["by"], waiting["pack"]["items"][0]["id"]) == ("model", "I1")
    answer = http.approve()
    assert (answer.status_code, answer.json()["state"]) == (200, "applying")
    assert answer.json() == http.fix()
    b.run_until("verifying", at_most=30)
    b.run(4)
    assert http.fix()["verification"]["signals"]
    asked = http.post("undo")
    assert (asked.status_code, asked.json()["undo"]["requested_by"]) == (202, "token")
    b.run_until("undone", at_most=30)
    assert http.fix()["undo"]["result"] == "restored"
    [entry] = [i for i in audit(http, "action") if i["action"]["action"] == "fix.approve"]
    assert entry["action"]["actor"] == "token"
    assert entry["action"]["request_id"] == answer.headers["x-request-id"]
    [call] = audit(http, "provider_call")
    assert (call["provider_call"]["kind"], call["provider_call"]["fix_id"]) == ("fix_choice", b.fix_id)


def audit(http: Http, kind: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = http.client.get("/api/v1/audit", params={"type": kind}).json()["items"]
    return items


def test_a_failed_undo_and_who_has_seen_it(tmp_path: Path) -> None:
    http = web(tmp_path)
    b = http.b
    http.ask(model=False)
    b.run_until("awaiting_approval", at_most=30)
    http.approve()
    b.run_until("verifying", at_most=30)

    def stopped(call: Any, when: str) -> None:
        if when == "before" and call.write:
            raise no(422, "Invalid", 'admission webhook "policy" denied the request')

    b.server.hooks.append(stopped)
    http.post("undo")
    b.run_until("undo_failed", at_most=1300, every=10)
    failed = http.fix()
    assert failed["undo"]["remaining"]
    assert failed["undo"]["command"].startswith("kubectl patch")
    assert http.client.get("/api/v1/fix-policy").json()["unacknowledged_fix_id"] == b.fix_id
    blocked = problem(http.client.post(f"/api/v1/incidents/{b.trigger[1]}/fixes"), 409, "fix-paused")
    assert blocked["unacknowledged_fix_id"] == b.fix_id
    problem(http.post("acknowledge", stated_name=" "), 422, "validation")
    seen = http.post("acknowledge", stated_name="Ada")
    assert (seen.status_code, seen.json()["undo"]["acknowledged"]["stated_name"]) == (200, "Ada")
    http.fix()


def test_a_change_that_somebody_else_made(tmp_path: Path) -> None:
    http = web(tmp_path)
    b = http.b
    http.ask()
    b.run_until("awaiting_approval", at_most=30)
    http.approve()
    b.run_until("verifying", at_most=30)
    b.server.edit("deployments", "s14-web", {"op": "replace", "path": IMAGE, "value": "web:3"})
    b.run_until("superseded", at_most=30)
    http.fix()


def test_going_back_to_an_earlier_version(tmp_path: Path) -> None:
    world = s8()
    namespace = str(world.incident["entity"]["key"]).split("/")[2]
    b = Bench(tmp_path, world.objects, namespaces=[namespace]).add_incident(world)
    http = Http(tmp_path, b)
    http.ask()
    b.run_until("awaiting_approval", at_most=60)
    actions = {c["action"]: c for c in http.fix()["candidates"]}
    assert actions["previous_revision"]["operations"] is None
    assert set(actions["previous_revision"]["previous_revision"]) == {"replica_set", "uid", "replaces"}


def test_nothing_to_offer(tmp_path: Path) -> None:
    http = web(tmp_path, namespaces=["elsewhere"])
    http.ask()
    http.b.run_until("no_action", at_most=10)
    fix = http.fix()
    assert (fix["plan_hash"], fix["candidates"][0]["approvable"]) == (None, False)


def test_the_lists_of_the_models_are_the_ones_of_the_code() -> None:
    assert get_args(FixState) == STATES
    assert get_args(FixAction) == ACTIONS


# ---------------------------------------------------------------- lists


def test_the_list_can_be_filtered_and_read_in_pages(tmp_path: Path) -> None:
    http = web(tmp_path)
    ids = []
    for _ in range(3):
        ids.append(http.ask())
        assert http.post("reject", reason="Not now.").json()["state"] == "rejected"
        http.b.clock.seconds += 10
    ids.reverse()

    def read(**params: Any) -> dict[str, Any]:
        found: dict[str, Any] = http.client.get("/api/v1/fixes", params=params).json()
        return found

    page = read(limit=2)
    assert [f["id"] for f in page["items"]] == ids[:2]
    rest = read(limit=2, cursor=page["next_cursor"])
    assert ([f["id"] for f in rest["items"]], rest["next_cursor"]) == (ids[2:], None)
    assert len(read(state="rejected,failed")["items"]) == 3
    assert read(state="fixed")["items"] == []
    assert len(read(incident=http.b.trigger[1])["items"]) == 3
    assert read(finding=http.b.trigger[1])["items"] == []
    problem(http.client.get("/api/v1/fixes", params={"state": "broken"}), 400, "invalid-parameter")
    problem(http.client.get("/api/v1/fixes", params={"cursor": "broken"}), 400, "invalid-cursor")


def test_the_timeline_shows_a_fix_when_it_was_written(tmp_path: Path) -> None:
    http = web(tmp_path)
    b = http.b
    http.ask()
    b.run_until("awaiting_approval", at_most=30)

    def items() -> list[dict[str, Any]]:
        window = {"from": "2026-12-17T00:00:00Z", "to": "2026-12-18T00:00:00Z", "types": "remediation"}
        found: list[dict[str, Any]] = http.client.get("/api/v1/timeline", params=window).json()["items"]
        return found

    assert items() == []  # nothing was changed yet
    http.approve()
    b.run_until("verifying", at_most=30)
    [item] = items()
    assert (item["ref"], item["object"]) == (b.fix_id, "apps/Deployment/s14/s14-web")
    assert item["title"] == "fix on Deployment s14/s14-web: verifying"
    assert item["ts"] == b.fix()["verification"]["started_at"]
    http.post("undo")
    b.run_until("undone", at_most=30)
    assert items()[0]["title"].endswith(": undone")


# ---------------------------------------------------------------- refusals


def test_who_may_read_and_who_may_decide(tmp_path: Path) -> None:
    http = web(tmp_path)
    fix_id = http.ask()
    stranger = {"Authorization": "Bearer wrong"}
    decisions = ("approve", "reject", "undo", "keep", "acknowledge")
    for path in ("fixes", f"fixes/{fix_id}", "fix-policy"):
        assert http.client.get(f"/api/v1/{path}", headers=stranger).status_code == 401
    for what in decisions:
        assert http.client.post(f"/api/v1/fixes/{fix_id}/{what}", headers=stranger).status_code == 401
    reader = Http(tmp_path, http.b, auth="none")
    assert reader.client.get(f"/api/v1/fixes/{fix_id}").status_code == 200
    problem(reader.client.post(f"/api/v1/incidents/{http.b.trigger[1]}/fixes"), 403, "writes-disabled")
    problem(reader.client.post("/api/v1/findings/f_1/fixes"), 403, "writes-disabled")
    for what in decisions:
        problem(reader.post(what), 403, "writes-disabled")  # also before a look at the body
    assert http.b.fix()["state"] == "planning"


def test_switched_off(tmp_path: Path) -> None:
    http = web(tmp_path, enabled=False)
    policy = http.client.get("/api/v1/fix-policy").json()
    assert (policy["enabled"], policy["namespaces"], policy["model"]) == (False, [], None)
    assert http.client.get("/api/v1/fixes").json() == {"items": [], "next_cursor": None}
    problem(http.client.post(f"/api/v1/incidents/{http.b.trigger[1]}/fixes"), 403, "fix-disabled")
    http.b.fix_id = "fx_" + "0" * 16
    problem(http.client.get(f"/api/v1/fixes/{http.b.fix_id}"), 404, "not-found")
    for what in ("reject", "undo", "keep"):
        problem(http.post(what), 403, "fix-disabled")
    body = {"plan_hash": "0" * 64, "candidate_id": "A1", "stated_name": "Ada"}
    problem(http.post("approve", **body), 403, "fix-disabled")
    problem(http.post("acknowledge", stated_name="Ada"), 404, "not-found")


def test_refusals_carry_what_a_person_needs(tmp_path: Path) -> None:
    http = web(tmp_path, max_per_hour=1, approval_ttl_minutes=5)
    b = http.b
    problem(http.client.post("/api/v1/findings/f_unknown/fixes"), 404, "not-found")
    b.leader.ready = False
    assert http.client.post(f"/api/v1/incidents/{b.trigger[1]}/fixes").headers["retry-after"] == "10"
    b.leader.ready = True
    http.ask()
    running = problem(http.client.post(f"/api/v1/incidents/{b.trigger[1]}/fixes"), 409, "fix-in-progress")
    assert running["fix_id"] == b.fix_id
    wrong = problem(http.approve(plan_hash="0" * 64), 409, "wrong-state")
    assert wrong["state"] == "planning"
    b.run_until("awaiting_approval", at_most=30)
    problem(http.approve(plan_hash="0" * 64), 409, "plan-changed")
    problem(http.approve(candidate_id="A6"), 409, "not-approvable")
    problem(http.approve(stated_name="x" * 81), 422, "validation")
    problem(http.approve(stated_name="x" * 1001), 422, "validation")
    problem(http.approve(undo=False), 422, "validation")  # no unknown words in a decision
    problem(http.post("reject", reason="x" * 501), 422, "validation")
    b.clock.seconds += 400
    problem(http.approve(), 410, "expired")


# ---------------------------------------------------------------- the whole service


class RealClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def wall(self) -> datetime:
        return datetime.now(UTC)


class ServiceApi(CoreApi):
    """What core's service asks: everything it reads, and for fixes only what `CoreApi` allows."""

    def request(self, method: str, path: str, **options: Any) -> Any:
        if path == LEASE or path.startswith(FIXES):
            if (options.get("query") or {}).get("limit") or (method == "GET" and path == FIXES):
                return FakeKubeClient.request(self.server, method, path, **options)  # the informer's list
            return super().request(method, path, **options)
        assert method == "GET", f"core changes nothing else in this test: {method} {path}"
        return FakeKubeClient.request(self.server, method, path, **options)

    def watch(self, *args: Any, **options: Any) -> Any:
        return self.server.watch(*args, **options)


class Live:
    def __init__(self, tmp_path: Path, **fix: Any) -> None:
        world = s14()
        self.server = FixerServer(cast(Any, RealClock()), world.objects)
        self.api = ServiceApi(self.server)
        self.incident_id = str(world.incident["id"])
        engine = sqlite_engine(tmp_path / "kubepulse.db")
        upgrade(engine)
        self.store = Store(engine)
        self.store.add_changes(world.changes)
        self.store.save_incidents([world.incident])
        switch = {"enabled": True, "namespaces": ["s14"], "model": False, **fix}
        self.settings = parse_settings(
            {
                **KEEP_ALL,
                "agent": {"enabled": False},
                "incidents": {"enabled": False},
                "intelligence": {"runtime": {"enabled": False}},
                "remediation": {"fix": switch},
            }
        )
        options = RuntimeOptions(
            data_dir=tmp_path / "data",
            namespace=NAMESPACE,
            identity="test",
            leader_elect=False,
            informer_kwargs={"retry_failed_seconds": 0.05},
        )
        kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
        self.core = CoreService(self.settings, options, cast(Any, self.api), self.store, kb)
        token_file = tmp_path / "token"
        token_file.write_text(TOKEN, encoding="utf-8")
        self.app = create_app(self.core, Authenticator("token", token_file))
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._fix, daemon=True)

    def _fix(self) -> None:
        """The fixer's program, with its own client."""
        allowed = AllowList.from_flags(["s14"], [], own_namespace=NAMESPACE)
        api, clock = FixerApi(self.server, NAMESPACE, may_write=lambda: True), RealClock()
        fixer = Fixer(api, allowed, FixerMetrics(), wall=clock.wall, monotonic=clock.monotonic)
        while not self.stop.wait(0.05):
            fixer.round()

    def __enter__(self) -> TestClient:
        self.client = TestClient(self.app, headers=AUTH)
        self.client.__enter__()
        poll(lambda: self.client.get("/readyz").status_code == 200)
        self.thread.start()
        return self.client

    def __exit__(self, *args: object) -> None:
        self.stop.set()
        self.thread.join(5)
        self.client.__exit__(None, None, None)
        self.store.close()

    def image(self) -> str:
        found = self.server.get_object("apps", "deployments", "s14-web", "s14")
        assert found is not None
        return str(found["spec"]["template"]["spec"]["containers"][0]["image"])


def poll(done: Callable[[], bool], timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.05)


@pytest.fixture
def live(tmp_path: Path) -> Live:
    return Live(tmp_path)


def test_the_whole_service_with_the_fixer(live: Live) -> None:
    with live as client:

        def fix() -> dict[str, Any]:
            found: dict[str, Any] = client.get(f"/api/v1/fixes/{fix_id}").json()
            return found

        assert client.get("/api/v1/fix-policy").json()["namespaces"] == ["s14"]
        assert client.get("/api/v1/overview").json()["fixes"] == dict.fromkeys(
            ("waiting", "watching", "undo_failed"), 0
        )
        fix_id = client.post(f"/api/v1/incidents/{live.incident_id}/fixes").json()["id"]
        poll(lambda: fix()["state"] == "awaiting_approval")
        assert client.get("/api/v1/overview").json()["fixes"]["waiting"] == 1
        assert live.image() == V2
        body = {"plan_hash": fix()["plan_hash"], "candidate_id": "A1", "stated_name": "Ada"}
        assert client.post(f"/api/v1/fixes/{fix_id}/approve", json=body).status_code == 200
        poll(lambda: fix()["state"] == "verifying")
        assert live.image() == V1
        assert client.get("/api/v1/overview").json()["fixes"]["watching"] == 1
        poll(lambda: bool(fix()["verification"]["signals"]))
        assert client.post(f"/api/v1/fixes/{fix_id}/undo").status_code == 202
        poll(lambda: fix()["state"] == "undone")
        assert live.image() == V2
        told = [
            e.data["state"] for e in live.core.broadcaster.replay("elsewhere-0") if e.type == "fix.updated"
        ]
        assert list(dict.fromkeys(told)) == [step["state"] for step in fix()["timeline"]]
        loops = client.get("/readyz").json()["checks"]["loops"]
        assert (loops["stopped"], "fixes" in loops["failing"]) == ([], False)


def test_the_pause_in_the_settings_ends_what_waits(live: Live) -> None:
    with live as client:
        fix_id = client.post(f"/api/v1/incidents/{live.incident_id}/fixes").json()["id"]

        def state() -> str:
            return str(client.get(f"/api/v1/fixes/{fix_id}").json()["state"])

        poll(lambda: state() == "awaiting_approval")
        paused = client.put("/api/v1/settings", json={"set": {"remediation.fix.paused": True}})
        assert paused.status_code == 200, paused.text
        poll(lambda: state() == "rejected")
        assert client.get("/api/v1/fix-policy").json()["pause_reason"] == "Fixing was paused by token."
        again = client.post(f"/api/v1/incidents/{live.incident_id}/fixes")
        assert problem(again, 409, "fix-paused")["reason"] == "Fixing was paused by token."
        assert live.image() == V2


def test_the_loop_runs_while_the_feature_is_off(tmp_path: Path) -> None:
    """It ends what an earlier run left open, and asks the API server for nothing."""
    live = Live(tmp_path, enabled=False)
    with live.store.engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO fixes (id, state, trigger_type, trigger_id, ask_model, requested_by, candidates, "
            "dropped, timeline, created_at, updated_at, undo_requests) VALUES ('fx_0000000000000001', "
            "'awaiting_approval', 'finding', 'f_2', 0, 'token', '[]', '[]', "
            '\'[{"at": "2026-12-17T10:00:00Z", "state": "awaiting_approval", "text": "x"}]\', '
            "'2026-12-17T10:00:00Z', '2026-12-17T10:00:00Z', 0)"
        )
    with live as client:
        poll(lambda: client.get("/api/v1/fixes/fx_0000000000000001").json()["state"] == "rejected")
        assert client.get("/readyz").json()["checks"]["loops"]["stopped"] == []
    assert not live.api.calls


def test_ended_fixes_go_with_the_audit_log(live: Live) -> None:
    fix_id = live.store.start_fix(
        "fx_" + "1" * 16,
        trigger=("incident", live.incident_id),
        ask_model=False,
        requested_by="token",
        request_id=None,
        text="x",
        check=lambda _: None,
    )["id"]
    with live.store.engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE fixes SET state = 'rejected', completed_at = '1900-01-01T00:00:00Z'"
        )
    with live as client:  # the retention job runs at the start
        poll(lambda: client.get(f"/api/v1/fixes/{fix_id}").status_code == 404)


def test_core_does_not_start_with_a_list_that_no_fixer_would_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("remediation: {fix: {enabled: true, namespaces: [kube-system]}}\n", encoding="utf-8")
    token = tmp_path / "token"
    token.write_text(TOKEN, encoding="utf-8")

    def nobody(_: Any) -> Any:
        return FakeKubeClient([]), False

    monkeypatch.setattr("kubepulse.service.serve.kube_client", nobody)
    args = ServeArgs(
        config=config, namespace=NAMESPACE, data_dir=tmp_path / "data", kb_dir=TEST_KB, kb_schema=SCHEMA_PATH,
        token_file=token,
    )  # fmt: skip
    with pytest.raises(
        ServeError, match=r"remediation\.fix\.namespaces and objects: kube-system is a system"
    ):
        build(args)


# ---------------------------------------------------------------- the OpenAPI document


def test_the_openapi_document_has_the_endpoints() -> None:
    document = openapi_document()
    paths = {p: set(v) for p, v in document["paths"].items() if "fix" in p}
    decisions = ("approve", "reject", "undo", "keep", "acknowledge")
    assert paths == {
        "/api/v1/fix-policy": {"get"},
        "/api/v1/findings/{finding_id}/fixes": {"post"},
        "/api/v1/incidents/{incident_id}/fixes": {"post"},
        "/api/v1/fixes": {"get"},
        "/api/v1/fixes/{fix_id}": {"get"},
        **{f"/api/v1/fixes/{{fix_id}}/{what}": {"post"} for what in decisions},
    }
    fix = document["components"]["schemas"]["Fix"]
    assert set(fix["required"]) == set(fix["properties"])  # null is written, never left out


def test_rounds_that_keep_failing_are_reported(live: Live) -> None:
    live.core.fixes.failures = 5
    assert "fixes" in live.core.loop_health()["failing"]
    live.store.close()
