"""`POST /api/v1/assessments` creates or reruns (docs/specs/api.md; review findings 2 and 7).

A request that matches an existing UpgradeAssessment (same targetVersion, scope, sorted namespaces
and includeReadiness) reruns it under the same id, so findings that disappeared are resolved. Only a
request that matches nothing creates an object.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.service import core as core_module
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.crds import RERUN_ANNOTATION, UPGRADE_ASSESSMENTS
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

from conftest import S1_POSITIVE, SCHEMA_PATH, TEST_KB
from kubefake import KUBEPULSE_CRDS, FakeKubeClient

TOKEN = "s3cr3t-test-token"  # noqa: S105 - test token
AUTH = {"Authorization": f"Bearer {TOKEN}"}
UA = ("kubepulse.example.io", "upgradeassessments")


def s1_objects() -> list[dict[str, Any]]:
    text = (S1_POSITIVE / "objects.yaml").read_text(encoding="utf-8")
    return [doc for doc in yaml.safe_load_all(text) if doc]


def poll(predicate: Callable[[], bool], timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.fake = FakeKubeClient(s1_objects(), extra_resources=KUBEPULSE_CRDS)
        engine = sqlite_engine(tmp_path / "kubepulse.db")
        upgrade(engine)
        self.store = Store(engine)
        token_file = tmp_path / "token"
        token_file.write_text(TOKEN + "\n", encoding="utf-8")
        options = RuntimeOptions(
            data_dir=tmp_path / "data",
            namespace=None,
            identity="test",
            leader_elect=False,
            informer_kwargs={"retry_failed_seconds": 0.05},
        )
        kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
        self.core = CoreService(
            parse_settings({"agent": {"enabled": False}}), options, self.fake, self.store, kb
        )
        self.app = create_app(self.core, Authenticator("token", token_file))

    def uas(self) -> list[dict[str, Any]]:
        coll = self.fake.collections[UA]
        return [o for _, o in sorted(coll.objects.items())]

    def post(self, client: TestClient, **body: Any) -> str:
        response = client.post("/api/v1/assessments", json={"target_version": "1.24", **body}, headers=AUTH)
        assert response.status_code == 202, response.text
        return str(response.json()["id"])

    def row(self, name: str) -> dict[str, Any]:
        row = self.store.get_assessment_row(name)
        assert row is not None
        return row

    def fix_the_cluster(self) -> None:
        for group in ("crd.projectcalico.org", "projectcalico.org"):
            peer = self.fake.get_object(group, "bgppeers", "peer-with-route-reflectors")
            assert peer is not None
            peer["spec"]["peerSelector"] = "has(node-role.kubernetes.io/control-plane)"
            self.fake.update(peer)
        cp = self.fake.get_object("", "nodes", "cp-1")
        assert cp is not None
        self.fake.update(cp)


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    e = Env(tmp_path)
    yield e
    e.store.close()


def test_a_second_post_reruns_the_same_assessment_and_resolves_the_fixed_finding(env: Env) -> None:
    with TestClient(env.app) as client:
        poll(lambda: client.get("/readyz").status_code == 200)
        first = env.post(client)
        poll(lambda: env.row(first)["phase"] == "Completed")
        assert env.row(first)["runs"] == 1
        bgp_id = env.row(first)["finding_ids"][0]

        env.fix_the_cluster()
        # The cache has the fix once the informers have processed it.
        poll(
            lambda: all(
                (env.core.cache.get(res, f"{grp}/BGPPeer//peer-with-route-reflectors") or {})
                .get("spec", {})
                .get("peerSelector")
                == "has(node-role.kubernetes.io/control-plane)"
                for res, grp in (
                    ("bgppeers.crd.projectcalico.org", "crd.projectcalico.org"),
                    ("bgppeers.projectcalico.org", "projectcalico.org"),
                )
            )
        )

        second = env.post(client)
        assert second == first
        assert len(env.uas()) == 1  # no second object
        poll(lambda: env.row(first)["runs"] == 2 and env.row(first)["phase"] == "Completed")

        finding = env.store.get_finding(bgp_id)
        assert finding is not None
        assert finding["status"] == "resolved"
        # The controller writes the store row first, then patches the CR status, then publishes the
        # events, so wait for the event itself rather than checking it right after the row.
        poll(
            lambda: (
                ("finding.resolved", bgp_id)
                in [(e.type, e.data.get("id")) for e in env.core.broadcaster.replay("elsewhere-0")]
            )
        )
        actions = [a["action"] for a in env.store.list_audit()]
        assert actions.count("assessment.create") == 1
        assert actions.count("assessment.rerun") == 1


def test_a_different_request_creates_a_new_object(env: Env) -> None:
    with TestClient(env.app) as client:
        poll(lambda: client.get("/readyz").status_code == 200)
        base = env.post(client)
        other_scope = env.post(client, scope="namespaces", namespaces=["shop", "api"])
        other_version = env.post(client, target_version="1.25")
        no_readiness = env.post(client, include_readiness=False)
        assert len({base, other_scope, other_version, no_readiness}) == 4
        poll(lambda: len(env.core.cache.list_objects(UPGRADE_ASSESSMENTS.name)) == 4)
        # Namespaces match as a set, in any order; the same request again reuses its object.
        assert env.post(client, scope="namespaces", namespaces=["api", "shop"]) == other_scope
        assert env.post(client, include_readiness=False) == no_readiness
        assert len(env.uas()) == 4


def test_an_object_created_with_kubectl_is_reused(env: Env) -> None:
    mine = {
        "apiVersion": "kubepulse.example.io/v1alpha1",
        "kind": "UpgradeAssessment",
        "metadata": {"name": "mine"},
        "spec": {"targetVersion": "1.24"},
    }
    env.fake.request("POST", "/apis/kubepulse.example.io/v1alpha1/upgradeassessments", body=mine)
    with TestClient(env.app) as client:
        poll(lambda: client.get("/readyz").status_code == 200)
        poll(lambda: (env.store.get_assessment_row("mine") or {}).get("phase") == "Completed")
        assert env.post(client) == "mine"
        poll(lambda: env.row("mine")["runs"] == 2 and env.row("mine")["phase"] == "Completed")
        annotated = env.fake.get_object(*UA, "mine")
        assert annotated is not None
        assert annotated["metadata"]["annotations"][RERUN_ANNOTATION]
        assert len(env.uas()) == 1


def test_a_rerun_of_an_object_deleted_meanwhile_creates_a_new_one(env: Env) -> None:
    with TestClient(env.app) as client:
        poll(lambda: client.get("/readyz").status_code == 200)
        first = env.post(client)
        poll(lambda: env.row(first)["phase"] == "Completed")
        # The cache still lists it, the API server no longer does.
        gone = env.fake.get_object(*UA, first)
        assert gone is not None
        env.fake.collections[UA].objects.pop(("", first))
        second = env.post(client)
        assert second != first


def test_creating_an_object_never_overwrites_the_controllers_row(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The controller may write the row between the CR POST and the API's own insert (finding 7)."""
    monkeypatch.setattr(core_module.secrets, "token_hex", lambda n=4: "cafecafe")
    name = "ua-1-24-cafecafe"
    env.core.cache.register(UPGRADE_ASSESSMENTS)
    env.store.upsert_assessment(name, target_version="1.24", phase="Running", runs=3, generation=1)

    created = asyncio.run(
        env.core.create_assessment(
            target_version="1.24", scope="cluster", namespaces=[], include_readiness=True
        )
    )
    assert created.id == name
    row = env.row(name)
    assert (row["phase"], row["runs"]) == ("Running", 3)


def test_ensure_assessment_inserts_only_when_absent(env: Env) -> None:
    assert env.store.ensure_assessment("ua-x", target_version="1.24", scope="cluster") is True
    assert env.row("ua-x")["phase"] == "Pending"
    env.store.upsert_assessment("ua-x", phase="Completed", runs=1)
    assert env.store.ensure_assessment("ua-x", target_version="1.99") is False
    row = env.row("ua-x")
    assert (row["phase"], row["target_version"], row["runs"]) == ("Completed", "1.24", 1)
    with pytest.raises(TypeError):
        env.store.ensure_assessment("ua-y", phase="Completed")
