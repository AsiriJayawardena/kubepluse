"""Core's own informer for RemediationFix objects (docs/specs/crds.md, "RemediationFix").

Core may read the kind only in its own namespace, and only while `remediation.fix.enabled` is true. So
nothing else may ever ask for it: not discovery's informers, a snapshot, the change journal or the map.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kubepulse.kb.loader import load_kb
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.fixwatch import FixWatch
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import KUBEPULSE_CRDS, FakeKubeClient
from remediationfixtures import s1_objects

NAMESPACE = "kubepulse-system"
RESOURCE = "remediationfixes.kubepulse.example.io"
OWN_PATH = f"/apis/kubepulse.example.io/v1alpha1/namespaces/{NAMESPACE}/remediationfixes"
ON = {"enabled": True, "namespaces": ["shop"]}


def fix(name: str = "fx-0123456789abcdef", phase: str = "Pending") -> dict[str, Any]:
    return {
        "apiVersion": "kubepulse.example.io/v1alpha1",
        "kind": "RemediationFix",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {"trigger": {"type": "finding", "id": "f_1"}, "withdrawn": False},
        "status": {"phase": phase},
    }


def make_core(
    tmp_path: Path, fake: FakeKubeClient, switch: dict[str, Any] | None, namespace: str | None = NAMESPACE
) -> CoreService:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    settings = parse_settings(
        {
            "agent": {"enabled": False},
            "intelligence": {"runtime": {"enabled": False}},
            "remediation": {"fix": switch or {}},
        }
    )
    options = RuntimeOptions(
        data_dir=tmp_path / "data",
        namespace=namespace,
        identity="test",
        leader_elect=False,
        informer_kwargs={"retry_failed_seconds": 0.05},
    )
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    return CoreService(settings, options, fake, Store(engine), kb)


def run(core: CoreService, look: Callable[[], None]) -> None:
    """Start core, wait until it is ready, look, and stop it."""

    async def scenario() -> None:
        await core.start()
        try:
            for _ in range(1000):
                if (await core.readiness()).ready:
                    break
                await asyncio.sleep(0.02)
            else:
                raise AssertionError("core never became ready")
            look()
        finally:
            await core.stop()

    asyncio.run(scenario())
    core.store.close()


def asked(fake: FakeKubeClient) -> set[str]:
    return {path for path in fake.paths() if "remediationfixes" in path}


def nobody_else_knows(core: CoreService) -> None:
    """The kind is in no list a person or the analyzer sees."""
    assert RESOURCE not in {r.name for r in core.cache.resources()}
    assert RESOURCE not in {r.name for r in core.factory.requested}
    assert core.behind() is None
    snapshot = core.cache.build_snapshot(context=None, excluded_resources=())
    assert RESOURCE not in snapshot.meta.resource_counts
    assert RESOURCE in snapshot.meta.excluded_resources
    assert not [w for w in snapshot.meta.warnings if "remediationfixes" in w]
    assert not snapshot.objects_of("RemediationFix")


def test_with_the_switch_off_nobody_asks_for_the_kind(tmp_path: Path) -> None:
    fake = FakeKubeClient([*s1_objects(), fix()], extra_resources=KUBEPULSE_CRDS)
    core = make_core(tmp_path, fake, None)
    assert core.fix_informer is None
    run(core, lambda: nobody_else_knows(core))
    assert asked(fake) == set()


def test_with_the_switch_on_only_core_s_own_namespace_is_read(tmp_path: Path) -> None:
    fake = FakeKubeClient([*s1_objects(), fix()], extra_resources=KUBEPULSE_CRDS)
    core = make_core(tmp_path, fake, ON)

    def look() -> None:
        nobody_else_knows(core)
        held = core.fix_watch.get("fx-0123456789abcdef")
        assert held is not None
        assert held["status"]["phase"] == "Pending"

    run(core, look)
    assert asked(fake) == {OWN_PATH}


def test_core_is_not_ready_before_it_has_read_them(tmp_path: Path) -> None:
    fake = FakeKubeClient(s1_objects(), extra_resources=KUBEPULSE_CRDS)
    core = make_core(tmp_path, fake, ON)
    assert core.fix_informer is not None

    async def scenario() -> list[str]:
        checks = (await core.readiness()).checks
        return list(checks["informers"]["pending"])

    assert asyncio.run(scenario()) == [f"{RESOURCE}@{NAMESPACE}"]
    core.store.close()


def test_without_the_permission_core_runs_on_and_says_so(tmp_path: Path) -> None:
    """The chart gives the permission together with the switch. Without it, nothing else may suffer."""
    fake = FakeKubeClient(s1_objects(), extra_resources=KUBEPULSE_CRDS, forbidden=[RESOURCE])
    core = make_core(tmp_path, fake, ON)

    def look() -> None:
        assert core.fix_watch.failure == "forbidden"
        assert core.behind() is None

    run(core, look)


def test_the_switch_needs_core_s_own_namespace(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="POD_NAMESPACE"):
        make_core(tmp_path, FakeKubeClient(), ON, namespace=None)


# ---------------------------------------------------------------- the sink


def test_a_list_replaces_what_was_known_and_events_change_it() -> None:
    watch = FixWatch()
    assert (watch.get("fx-a"), watch.names(), watch.listed) == (None, [], False)
    stage = watch.begin_replace(RESOURCE)
    stage.add_page([fix("fx-a")])
    assert watch.names() == []  # a list counts when all its pages are in
    stage.add_page([fix("fx-b"), {"metadata": {}}])
    stage.commit()
    assert (watch.names(), watch.listed) == (["fx-a", "fx-b"], True)

    watch.apply(RESOURCE, "MODIFIED", fix("fx-a", "Checked"))
    watch.apply(RESOURCE, "ADDED", fix("fx-c"))
    watch.apply(RESOURCE, "DELETED", fix("fx-b"))
    assert watch.names() == ["fx-a", "fx-c"]
    held = watch.get("fx-a")
    assert held is not None
    assert held["status"]["phase"] == "Checked"

    watch.replace(RESOURCE, [fix("fx-d")])
    assert watch.names() == ["fx-d"]


def test_a_failed_list_keeps_what_is_known_until_one_works() -> None:
    watch = FixWatch()
    watch.replace(RESOURCE, [fix("fx-a")])
    watch.mark_failed(RESOURCE, "forbidden")
    assert (watch.failure, watch.names()) == ("forbidden", ["fx-a"])
    watch.replace(RESOURCE, [])
    assert (watch.failure, watch.names()) == (None, [])


def test_what_is_read_cannot_be_changed_by_accident() -> None:
    """The controller builds new documents from these; the stored ones stay as the API server sent them."""
    watch = FixWatch()
    original = fix("fx-a")
    watch.replace(RESOURCE, [copy.deepcopy(original)])
    held = watch.get("fx-a")
    assert held is not None
    held["status"]["phase"] = "Done"  # type: ignore[index]
    assert watch.get("fx-a") == original
