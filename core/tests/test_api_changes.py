"""`/api/v1/changes`, `/api/v1/timeline` and SSE `change.recorded` (docs/specs/api.md).

- filters, the `user,unknown` actor default, keyset pagination and problem+json errors;
- hidden diff ops keep no value members in responses;
- the timeline merges changes and findings in (ts desc, type, ref) order, phased types return
  nothing, and the cursor walks every item once;
- token auth applies as on every read route;
- end to end against the fake API server (informers -> cache -> journal -> store -> API): a
  Deployment env value, a ConfigMap outside the allowlist, an annotation carrying a token and a
  sensitive container flag never appear in any API response, SSE payload, log line or store file.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.settings import Settings, parse_settings
from kubepulse.snapshot.diff import diff_snapshots
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

from changefixtures import (
    ARG_CANARY,
    CM_CANARY,
    CM_CANARY_2,
    ENV_CANARY_2,
    JOURNAL_CANARIES,
    T0,
    T1,
    TOKEN_CANARY,
    TOKEN_CANARY_2,
    configmap,
    deployment,
    mf,
)
from conftest import SCHEMA_PATH, TEST_KB
from kubefake import FakeKubeClient

PROBLEM_JSON = "application/problem+json"
DB_FILE = "kubepulse.db"


def cid(n: int) -> str:
    return f"c_{n:016x}"


def change(
    n: int,
    *,
    ts: str = "2026-12-13T10:00:00Z",
    key: str = "apps/Deployment/shop/web",
    actor: str = "user",
    category: str = "workload",
    op: str = "update",
    ops: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": cid(n),
        "ts": ts,
        "object": key,
        "op": op,
        "generation": {"before": 1, "after": 2},
        "manager": None if actor == "unknown" else "kubectl-edit",
        "manager_operation": None if actor == "unknown" else "Update",
        "actor": actor,
        "category": category,
        "summary": ["image web: a → b"],
        "fields": ["spec.template.spec.containers[web].image"],
        "diff": {"format": "json-patch", "ops": ops or [], "redacted": False},
        "uid": "uid-1",
    }


def finding(fid: str, severity: str = "high", name: str = "obj") -> dict[str, Any]:
    return {
        "id": fid,
        "kb_id": "kb-a",
        "phase": "pre-change",
        "category": "label_removed",
        "severity": severity,
        "confidence": 0.9,
        "object": {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": name},
        "field": "spec.template",
        "evidence": {"detail": "x"},
        "message": f"{name} breaks",
        "remediation_hint": None,
        "sources": ["https://example.invalid/a"],
        "snapshot_id": "0123456789abcdef",
        "current_version": "1.23",
        "target_version": "1.24",
        "kb_version": "kb-test",
    }


def make_store(tmp_path: Path, clock: Callable[[], str] | None = None) -> Store:
    engine = sqlite_engine(tmp_path / DB_FILE)
    upgrade(engine)
    return Store(engine, clock=clock) if clock is not None else Store(engine)


def make_core(
    tmp_path: Path, store: Store, fake: FakeKubeClient | None = None, settings: Settings | None = None
) -> CoreService:
    options = RuntimeOptions(
        data_dir=tmp_path / "data",
        namespace=None,
        identity="test",
        leader_elect=False,
        informer_kwargs={"retry_failed_seconds": 0.05},
    )
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    return CoreService(
        settings or parse_settings({"agent": {"enabled": False}}),
        options,
        fake or FakeKubeClient(),
        store,
        kb,
    )


@pytest.fixture
def seeded(tmp_path: Path) -> Iterator[tuple[TestClient, Store]]:
    """An API over a seeded store; the service itself is not started (reads only)."""
    now = ["2026-12-13T10:30:00Z"]
    store = make_store(tmp_path, clock=lambda: now[0])
    store.add_changes(
        [
            change(1, ts="2026-12-13T10:00:00Z"),
            change(2, ts="2026-12-13T10:00:00Z", actor="controller"),
            change(3, ts="2026-12-13T10:05:00Z", key="/ConfigMap/shop/cfg", category="config"),
            change(
                4, ts="2026-12-13T10:06:00Z", key="/Node//cp-1", category="node", actor="unknown", op="delete"
            ),
            change(
                5, ts="2026-12-13T10:07:00Z", key="crd.projectcalico.org/BGPPeer//peer", category="network"
            ),
        ]
    )
    now[0] = "2026-12-13T10:01:00Z"
    store.record_run("ua-1", [finding("f_a"), finding("f_b", severity="critical", name="api")])
    now[0] = "2026-12-13T10:06:00Z"
    store.record_run("ua-1", [finding("f_a")])  # f_b resolves
    now[0] = "2026-12-13T10:30:00Z"
    core = make_core(tmp_path, store)
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        yield client, store
    store.close()


def ids(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def walk(client: TestClient, url: str, key: str = "id", **params: Any) -> list[Any]:
    seen: list[Any] = []
    cursor: str | None = None
    for _ in range(50):
        query = {**params, **({"cursor": cursor} if cursor else {})}
        body = client.get(url, params=query).json()
        seen.extend(item[key] if key else item for item in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            return seen
    raise AssertionError("pagination did not end")


# ---------------------------------------------------------------- /changes


def test_changes_filters_and_actor_default(seeded: tuple[TestClient, Store]) -> None:
    client, _ = seeded
    url = "/api/v1/changes"
    assert ids(client.get(url)) == [cid(5), cid(4), cid(3), cid(1)]  # user and unknown
    assert ids(client.get(url, params={"actor": "controller"})) == [cid(2)]
    assert ids(client.get(url, params={"actor": "all"})) == [cid(n) for n in (5, 4, 3, 2, 1)]
    assert ids(client.get(url, params={"actor": "user"})) == [cid(5), cid(3), cid(1)]
    assert ids(client.get(url, params={"category": "config,node"})) == [cid(4), cid(3)]
    assert ids(client.get(url, params={"namespace": ""})) == [cid(5), cid(4)]  # cluster-scoped
    assert ids(client.get(url, params={"namespace": "shop", "kind": "ConfigMap"})) == [cid(3)]
    assert ids(client.get(url, params={"kind": "Node", "name": "cp-1"})) == [cid(4)]
    window = {"from": "2026-12-13T11:05:00+01:00", "to": "2026-12-13T10:06:00Z"}  # offsets normalise
    assert ids(client.get(url, params=window)) == [cid(4), cid(3)]


def test_changes_pagination_walks_every_record_once(seeded: tuple[TestClient, Store]) -> None:
    client, _ = seeded
    walked = walk(client, "/api/v1/changes", limit=2, actor="all")
    assert walked == [cid(n) for n in (5, 4, 3, 2, 1)]


def test_change_documents_match_the_spec_shape(seeded: tuple[TestClient, Store]) -> None:
    client, store = seeded
    hidden = {"op": "replace", "path": "/spec/x/env/0/value", "key": "PLAIN", "value_changed": True}
    nulled = {"op": "replace", "path": "/spec/replicas", "value": 2, "before": None}
    store.add_changes([change(9, ts="2026-12-13T09:00:00Z", ops=[hidden, nulled])])
    response = client.get(f"/api/v1/changes/{cid(9)}")
    assert response.status_code == 200
    body = response.json()
    assert body == {
        k: v for k, v in change(9, ts="2026-12-13T09:00:00Z", ops=[hidden, nulled]).items() if k != "uid"
    }
    assert body["diff"]["ops"][0] == hidden  # no value or before member on a hidden value
    assert "before" in body["diff"]["ops"][1]  # an explicit null stays
    listed = client.get("/api/v1/changes", params={"to": "2026-12-13T09:00:00Z"}).json()["items"]
    assert listed == [body]


def test_change_errors_are_problems_and_do_not_echo_input(seeded: tuple[TestClient, Store]) -> None:
    client, _ = seeded
    missing = client.get(f"/api/v1/changes/{cid(999)}")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith(PROBLEM_JSON)
    assert missing.json()["type"].endswith("/not-found")
    assert client.get("/api/v1/changes/not-an-id").status_code == 422
    marker = "zz-marker-ab12"
    for params in (
        {"actor": f"user,{marker}"},
        {"category": marker},
        {"from": marker},
        {"from": "2026-12-13T10:00:00"},  # no offset
        {"from": "2026-12-13T10:10:00Z", "to": "2026-12-13T10:00:00Z"},
        {"cursor": marker},
    ):
        response = client.get("/api/v1/changes", params=params)
        assert response.status_code == 400, params
        assert response.headers["content-type"].startswith(PROBLEM_JSON)
        assert marker not in response.text
    assert client.get("/api/v1/changes", params={"limit": 0}).status_code == 422
    assert client.get("/api/v1/changes", params={"limit": 501}).status_code == 422


# ---------------------------------------------------------------- /timeline

WINDOW = {"from": "2026-12-13T09:00:00Z", "to": "2026-12-13T11:00:00Z"}


def test_timeline_merges_changes_and_findings(seeded: tuple[TestClient, Store]) -> None:
    client, _ = seeded
    response = client.get("/api/v1/timeline", params=WINDOW)
    assert response.status_code == 200
    items = response.json()["items"]
    assert [(i["ts"], i["type"], i["ref"]) for i in items] == [
        ("2026-12-13T10:07:00Z", "change", cid(5)),
        ("2026-12-13T10:06:00Z", "change", cid(4)),
        ("2026-12-13T10:06:00Z", "finding", "f_b"),  # resolved
        ("2026-12-13T10:05:00Z", "change", cid(3)),
        ("2026-12-13T10:01:00Z", "finding", "f_a"),  # opened
        ("2026-12-13T10:01:00Z", "finding", "f_b"),  # opened
        ("2026-12-13T10:00:00Z", "change", cid(1)),
    ]
    by_key = {(i["ts"], i["ref"]): i for i in items}
    assert by_key[("2026-12-13T10:06:00Z", "f_b")]["title"] == "resolved: kb-a on Deployment shop/api"
    assert by_key[("2026-12-13T10:01:00Z", "f_b")] == {
        "ts": "2026-12-13T10:01:00Z",
        "type": "finding",
        "title": "critical finding kb-a on Deployment shop/api",
        "ref": "f_b",
        "object": "apps/Deployment/shop/api",
        "actor": None,
        "severity": "critical",
        "rollout_id": None,
    }
    assert by_key[("2026-12-13T10:06:00Z", cid(4))]["title"] == "Node cp-1 deleted"
    assert by_key[("2026-12-13T10:05:00Z", cid(3))]["title"] == "ConfigMap shop/cfg: image web: a → b"
    assert by_key[("2026-12-13T10:06:00Z", cid(4))]["actor"] == "unknown"


def test_timeline_types_actor_and_phasing(seeded: tuple[TestClient, Store]) -> None:
    client, _ = seeded
    url = "/api/v1/timeline"

    def refs(**params: Any) -> list[str]:
        response = client.get(url, params={**WINDOW, **params})
        assert response.status_code == 200, response.text
        return [i["ref"] for i in response.json()["items"]]

    assert refs(types="finding") == ["f_b", "f_a", "f_b"]
    assert refs(types="change") == [cid(5), cid(4), cid(3), cid(1)]
    # Same second: ref ascending (the timeline order), unlike /changes (newest insert first).
    assert refs(types="change", actor="all") == [cid(5), cid(4), cid(3), cid(1), cid(2)]
    assert refs(types="change", actor="controller") == [cid(2)]
    # Types without a store yet are accepted and contribute nothing (api.md, phasing).
    assert refs(types="event,detection,step,remediation,incident") == []
    assert refs(types="event,change") == refs(types="change")
    assert refs(**{"from": "2026-12-13T10:06:00Z", "to": "2026-12-13T10:06:00Z"}) == [cid(4), "f_b"]
    for params in ({"types": "bogus"}, {"from": "2026-12-13T12:00:00Z"}, {"cursor": "bm90LWpzb24"}):
        response = client.get(url, params={**WINDOW, **params})
        assert response.status_code == 400, params
        assert response.headers["content-type"].startswith(PROBLEM_JSON)


def test_timeline_cursor_walks_every_item_once(seeded: tuple[TestClient, Store]) -> None:
    client, _ = seeded
    full = client.get("/api/v1/timeline", params={**WINDOW, "actor": "all"}).json()["items"]
    assert len(full) == 8
    for limit in (1, 2, 3):
        walked = walk(client, "/api/v1/timeline", key="", limit=limit, actor="all", **WINDOW)
        assert walked == full


def stamp(delta: timedelta) -> str:
    return (datetime.now(UTC) + delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_timeline_default_window_is_the_last_24_hours(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.add_changes([change(1, ts=stamp(-timedelta(hours=1))), change(2, ts=stamp(-timedelta(hours=30)))])
    core = make_core(tmp_path, store)
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        items = client.get("/api/v1/timeline").json()["items"]
    store.close()
    assert [i["ref"] for i in items] == [cid(1)]


# ---------------------------------------------------------------- auth


def test_token_mode_guards_changes_and_timeline(tmp_path: Path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("s3cr3t-test-token\n", encoding="utf-8")
    store = make_store(tmp_path)
    store.add_changes([change(1)])
    core = make_core(tmp_path, store)
    with TestClient(create_app(core, Authenticator("token", token_file), manage_lifecycle=False)) as client:
        for url in ("/api/v1/changes", f"/api/v1/changes/{cid(1)}", "/api/v1/timeline"):
            denied = client.get(url)
            assert denied.status_code == 401
            assert denied.headers["content-type"].startswith(PROBLEM_JSON)
            assert client.get(url, headers={"Authorization": "Bearer wrong"}).status_code == 401
            assert client.get(url, headers={"Authorization": "Bearer s3cr3t-test-token"}).status_code == 200
    store.close()


def test_openapi_documents_the_new_routes(seeded: tuple[TestClient, Store]) -> None:
    client, _ = seeded
    paths = client.get("/api/openapi.json").json()["paths"]
    assert {"/api/v1/changes", "/api/v1/changes/{change_id}", "/api/v1/timeline"} <= set(paths)


# ---------------------------------------------------------------- leadership


def test_only_leader_tasks_write_the_journal(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    core = make_core(tmp_path, store)

    async def scenario() -> None:
        assert not core.journal.leading  # every replica builds records; none writes yet
        await core._start_leading()
        for _ in range(200):
            if core.journal.leading:
                break
            await asyncio.sleep(0.01)
        assert core.journal.leading
        await core._stop_leading()
        assert not core.journal.leading

    asyncio.run(scenario())
    store.close()


# ---------------------------------------------------------------- end to end: nothing leaks


def poll(predicate: Callable[[], bool], timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not reached in time")


def sensitive_deployment() -> dict[str, Any]:
    dep = deployment(annotations={"example.com/api-token": TOKEN_CANARY, "team": "shop"})
    dep["spec"]["template"]["spec"]["containers"][0]["args"] = ["--port=8080"]
    return dep


def test_no_sensitive_value_reaches_the_api_sse_logs_or_store(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeKubeClient([sensitive_deployment(), configmap("app-settings", {"mode": CM_CANARY})])
    store = make_store(tmp_path)
    core = make_core(tmp_path, store, fake)
    texts: list[str] = []

    with TestClient(create_app(core, Authenticator("none"))) as client:
        poll(lambda: client.get("/readyz").status_code == 200)  # the first lists are the baseline
        poll(lambda: core.journal.leading)
        before = core.snapshotter.take("on-demand")

        dep = fake.get_object("apps", "deployments", "web", "shop")
        assert dep is not None
        container = dep["spec"]["template"]["spec"]["containers"][0]
        container["env"] = [{"name": "PLAIN", "value": ENV_CANARY_2}]
        container["args"] = ["--port=8080", f"--db-password={ARG_CANARY}"]
        container["image"] = "registry.example/web:v2"
        dep["metadata"]["annotations"]["example.com/api-token"] = TOKEN_CANARY_2
        dep["metadata"]["generation"] = 42
        dep["metadata"]["managedFields"] = [
            mf("kubectl-client-side-apply", T1),
            mf("kube-controller-manager", T0),
        ]
        fake.update(dep)

        cm = fake.get_object("", "configmaps", "app-settings", "shop")
        assert cm is not None
        cm["data"] = {"mode": CM_CANARY_2, "extra": CM_CANARY}
        cm["metadata"]["managedFields"] = [mf("helm", T1, api_version="v1")]
        fake.update(cm)

        fresh = configmap(
            "fresh",
            {"k": CM_CANARY_2},
            managed=[mf("helm", T1, api_version="v1")],
            annotations={"example.com/api-token": TOKEN_CANARY},
        )
        fake.add(fresh, event=True)
        gone = fake.get_object("", "configmaps", "app-settings", "shop")
        assert gone is not None
        fake.update(gone, event_type="DELETED")

        def listed() -> list[dict[str, Any]]:
            response = client.get("/api/v1/changes", params={"actor": "all"})
            texts.append(response.text)
            return list(response.json()["items"])

        poll(lambda: len(listed()) == 4)
        # Wait for the broadcaster to hold every announcement instead of sleeping a fixed time.
        poll(
            lambda: sum(1 for e in core.broadcaster.replay("elsewhere-0") if e.type == "change.recorded") == 4
        )
        items = listed()
        assert sorted((c["object"], c["op"], c["actor"]) for c in items) == [
            ("/ConfigMap/shop/app-settings", "delete", "unknown"),
            ("/ConfigMap/shop/app-settings", "update", "user"),
            ("/ConfigMap/shop/fresh", "create", "user"),
            ("apps/Deployment/shop/web", "update", "user"),
        ]
        web = next(c for c in items if c["object"] == "apps/Deployment/shop/web")
        hidden = {op["key"]: op for op in web["diff"]["ops"] if "key" in op}
        assert {"PLAIN", "example.com/api-token"} <= set(hidden)
        assert all("value" not in op and "before" not in op for op in hidden.values())
        assert web["diff"]["redacted"] is True
        args = next(op for op in web["diff"]["ops"] if op["path"].endswith("/args"))
        assert args["value"] == ["--port=8080", "<redacted>"]
        assert "image web: registry.example/web:v1 → registry.example/web:v2" in web["summary"]
        settings = next(
            c for c in items if c["object"] == "/ConfigMap/shop/app-settings" and c["op"] == "update"
        )
        assert settings["summary"] == ["configmap keys: +extra, ~mode"]

        for c in items:
            texts.append(client.get(f"/api/v1/changes/{c['id']}").text)

        # The snapshot diff hides what the journal hides: annotation values and sensitive flags.
        after = core.snapshotter.take("on-demand")
        unhidden = str(diff_snapshots(before, after))
        assert TOKEN_CANARY_2 in unhidden
        assert ARG_CANARY in unhidden  # the raw diff would leak
        diff = client.get("/api/v1/snapshots/diff", params={"a": before.id, "b": after.id})
        assert diff.status_code == 200
        texts.append(diff.text)
        patch = next(c for c in diff.json()["changed"] if c["key"] == "apps/Deployment/shop/web")["patch"]
        annotation = next(op for op in patch if op["path"].endswith("example.com~1api-token"))
        assert annotation == {
            "op": "replace",
            "path": annotation["path"],
            "key": "example.com/api-token",
            "value_changed": True,
        }
        containers = next(op for op in patch if op["path"] == "/spec/template/spec/containers")
        assert containers["value"][0]["args"] == ["--port=8080", "<redacted>"]
        assert containers["value"][0]["image"] == "registry.example/web:v2"  # benign changes still show
        window = {"from": "2026-12-13T00:00:00Z", "to": stamp(timedelta(hours=1)), "actor": "all"}
        timeline = client.get("/api/v1/timeline", params=window)
        assert len(timeline.json()["items"]) == 4
        texts.append(timeline.text)

        announced = [e for e in core.broadcaster.replay("elsewhere-0") if e.type == "change.recorded"]
        assert {e.data["id"] for e in announced} == {c["id"] for c in items}  # user and unknown only
        texts.extend(repr(e.data) for e in announced)

        core.broadcaster.close()  # the stream below replays, then ends
        stream = client.get("/api/v1/stream", headers={"Last-Event-ID": f"{core.broadcaster.boot}-0"})
        assert stream.status_code == 200
        assert stream.text.count("event: change.recorded") == 4
        texts.append(stream.text)

    def store_files() -> None:  # the main file, and the WAL while it exists
        texts.extend(p.read_bytes().decode("latin-1") for p in sorted(tmp_path.glob(f"{DB_FILE}*")))

    store_files()
    store.close()
    store_files()
    texts.append(caplog.text)
    assert not [p for p in fake.paths() if "/secrets" in p]
    leaked = sorted({canary for canary in JOURNAL_CANARIES for text in texts if canary in text})
    assert leaked == []
