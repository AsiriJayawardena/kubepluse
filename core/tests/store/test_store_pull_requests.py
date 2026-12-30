"""Store revision 0011: `remediations.pull_request` and the one-pull-request-per-remediation claim
(api.md "Pull requests"; data-formats §6 PullRequest)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import inspect, text

from kubepulse.store.db import current_revision, downgrade, sqlite_engine, upgrade
from kubepulse.store.repo import Store

RID = "s_00000000000000b1"
PREVIOUS = "0010"


def columns(engine: Any) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns("remediations")}


def started(store: Store, rid: str = RID) -> None:
    store.start_remediation(
        remediation_id=rid,
        finding_id="f_0000000000000001",
        grounded=True,
        provider="openai-compatible",
        model="m",
        prompt_version="remediate.v1",
        requested_by="token",
        request_id=None,
        owner=None,
        per_finding=5,
        concurrent=5,
        stale_before="1970-01-01T00:00:00Z",
    )


def test_revision_0011_upgrades_a_populated_store_and_downgrades_cleanly(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, PREVIOUS)
    assert "pull_request" not in columns(engine)
    with engine.begin() as connection:  # a job stored before pull-request mode existed
        connection.execute(
            text(
                "INSERT INTO remediations (id, finding_id, state, grounded, provider, model, prompt_version, "
                "requested_by, provider_calls, created_at, updated_at) VALUES (:id, 'f_0000000000000001', "
                "'completed', 1, 'openai-compatible', 'm', 'remediate.v1', 'token', 0, :ts, :ts)"
            ),
            {"id": RID, "ts": "2026-12-20T10:00:00Z"},
        )
    upgrade(engine, "0011")
    assert current_revision(engine) == "0011"
    assert "pull_request" in columns(engine)
    upgrade(engine)  # today's models read the columns later revisions add (0015: remediations.tries)
    store = Store(engine)
    job = store.get_remediation(RID)
    assert job is not None
    assert job["pull_request"] is None
    store.set_pull_request(RID, {"state": "open", "url": "https://github.com/acme/gitops/pull/1"})
    downgrade(engine, PREVIOUS)
    assert current_revision(engine) == PREVIOUS
    assert "pull_request" not in columns(engine)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT id FROM remediations")).scalars().all() == [RID]
    upgrade(engine)
    assert Store(engine).get_remediation(RID)["pull_request"] is None  # type: ignore[index]


def test_the_claim_allows_one_pull_request_per_remediation(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "c.db")
    upgrade(engine)
    store = Store(engine)
    started(store)
    creating = {"state": "creating", "updated_at": "2026-12-21T10:00:00Z"}
    assert store.claim_pull_request("s_00000000000000ff", creating, stale_before="2026-12-21T09:55:00Z") == (
        "missing",
        None,
    )
    assert store.claim_pull_request(RID, creating, stale_before="2026-12-21T09:55:00Z") == (
        "claimed",
        creating,
    )
    # A second claim while the first is fresh: in progress.
    outcome, current = store.claim_pull_request(
        RID, {"state": "creating", "updated_at": "x"}, stale_before="2026-12-21T09:55:00Z"
    )
    assert (outcome, current) == ("in_progress", creating)
    # The same claim once it is older than the stale mark: replaced (its replica stopped).
    retry = {"state": "creating", "updated_at": "2026-12-21T10:30:00Z"}
    assert store.claim_pull_request(RID, retry, stale_before="2026-12-21T10:05:00Z")[0] == "claimed"
    # A failed attempt can be retried; an open, merged or closed one cannot.
    store.set_pull_request(RID, {"state": "failed", "error": "no-file-mapping"})
    assert store.claim_pull_request(RID, retry, stale_before="2026-12-21T10:05:00Z")[0] == "claimed"
    for state in ("open", "merged", "closed"):
        store.set_pull_request(RID, {"state": state, "url": "u"})
        assert store.claim_pull_request(RID, retry, stale_before="2999-01-01T00:00:00Z") == (
            "exists",
            {"state": state, "url": "u"},
        )
    doc = store.set_pull_request(RID, {"state": "merged", "url": "u"})
    assert doc is not None
    assert doc["pull_request"] == {"state": "merged", "url": "u"}
    assert store.list_remediations("f_0000000000000001")[0]["pull_request"]["state"] == "merged"
    assert store.set_pull_request("s_00000000000000ff", {"state": "open"}) is None
