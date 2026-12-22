"""A kubepulse-core replica for the incident controller and API tests (no cluster, no network).

`Replica` is a real `CoreService` over the fake API server and a real SQLite store. Its cluster
cache is fed recorded-style objects directly (`incidentfixtures`), its agent heartbeats from
Leases, and its incident controller runs one evaluation per `round(t)` at T0 + t on a fake clock.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from incidentfixtures import at, ts
from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.discovery import ApiResource
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import FakeKubeClient

LW = frozenset({"list", "watch"})
RESOURCES = (
    ApiResource("", "v1", "pods", "Pod", True, LW),
    ApiResource("", "v1", "nodes", "Node", False, LW),
    ApiResource("", "v1", "configmaps", "ConfigMap", True, LW),
    ApiResource("", "v1", "services", "Service", True, LW),
    ApiResource("apps", "v1", "deployments", "Deployment", True, LW),
    ApiResource("apps", "v1", "replicasets", "ReplicaSet", True, LW),
    ApiResource("apps", "v1", "daemonsets", "DaemonSet", True, LW),
)
NAMES = {(r.group, r.kind): r.name for r in RESOURCES}


def sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def lease(node: str, renew_s: float, *, duration: int = 30) -> dict[str, Any]:
    """The agent's heartbeat Lease, last renewed at T0 + renew_s. `leaseDurationSeconds` is the node's
    silence threshold (service/heartbeats.py), whatever `agent.heartbeatSeconds` says; the agent
    writes 3 x its effective interval, so 30 at the default 10 s."""
    return {
        "metadata": {"name": f"kubepulse-agent-{node}", "namespace": "kubepulse-agent"},
        "spec": {"holderIdentity": node, "leaseDurationSeconds": duration, "renewTime": ts(renew_s)},
    }


def make_store(path: Path) -> Store:
    path.mkdir(parents=True, exist_ok=True)
    engine = sqlite_engine(path / "kubepulse.db")
    upgrade(engine)
    return Store(engine, clock=lambda: ts(0))


class Clock:
    def __init__(self) -> None:
        self.now = at(0).timestamp()

    def __call__(self) -> float:
        return self.now


class Replica:
    """One core replica; `store` may be shared with another replica (a leader change)."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        store: Store | None = None,
        incidents: Mapping[str, Any] | None = None,
        record: bool = True,
        agent: bool = False,
    ) -> None:
        """`agent`: `agent.enabled`, so the loop waits for the first Lease list (`leases`); the
        Lease informer itself is never started (no cluster)."""
        tmp_path.mkdir(parents=True, exist_ok=True)
        settings = parse_settings(
            {
                "agent": {"enabled": agent},
                "collection": {"prometheusUrl": ""},
                "incidents": dict(incidents or {}),
                "intelligence": {"runtime": {"windowSeconds": 60, "detectors": [{"name": "rules"}]}},
            }
        )
        options = RuntimeOptions(data_dir=tmp_path / "data", namespace=None, identity="t", leader_elect=False)
        kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
        self.store = store or make_store(tmp_path / "store")
        self.core = CoreService(settings, options, FakeKubeClient(), self.store, kb)
        self.clock = Clock()
        self.controller = self.core.incidents
        self.controller.clock = self.clock
        self.events: list[tuple[str, dict[str, Any]]] = []
        if record:
            self.controller.publish = lambda event, data: self.events.append((event, dict(data)))
        cache = self.core.cache
        for resource in RESOURCES:
            cache.register(resource)
        cache.discovered = True
        for resource in RESOURCES:
            cache.replace(resource.name, [])

    # ------------------------------------------------------------ the cluster

    def objects(self, *raw: Mapping[str, Any]) -> None:
        """Replace every listed resource's objects with these (the informers' view now)."""
        grouped: dict[str, list[Mapping[str, Any]]] = {r.name: [] for r in RESOURCES}
        for obj in raw:
            group = str(obj.get("apiVersion") or "").rpartition("/")[0]
            grouped[NAMES[(group, str(obj["kind"]))]].append(obj)
        for name, objects in grouped.items():
            self.core.cache.replace(name, objects)

    def leases(self, renewals: Mapping[str, float], *, durations: Mapping[str, int] | None = None) -> None:
        """Agent Leases: node -> renew time (seconds after T0); `durations`: node -> leaseDurationSeconds
        (default 30)."""
        durations = durations or {}
        self.core.heartbeats.replace(
            "leases", [lease(n, s, duration=durations.get(n, 30)) for n, s in renewals.items()]
        )

    def changes(self, records: Sequence[Any]) -> None:
        self.store.add_changes([r.document() if hasattr(r, "document") else dict(r) for r in records])

    # ------------------------------------------------------------ the controller

    def start_term(self) -> None:
        self.controller.start_term()

    def round(self, t: float) -> str:
        self.clock.now = at(t).timestamp()
        return asyncio.run(self.controller.run_round())

    def of(self, event: str) -> list[dict[str, Any]]:
        return [data for name, data in self.events if name == event]

    def client(self) -> TestClient:
        return TestClient(create_app(self.core, Authenticator("none"), manage_lifecycle=False))

    def close(self) -> None:
        self.controller.close()
        self.core.detections.close()
