"""Pull-request mode end to end (api.md "Pull requests"): eligibility, the claim, mapping, the file
edit, the Git host calls, the stored PullRequest, SSE, the audit, redaction and the token.

A real store (SQLite in tmp_path) and the in-memory Git host (`githoststub`); no network, no cluster.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from kubepulse.remediation.credentials import git_token_file
from kubepulse.remediation.engine import suggestion_document
from kubepulse.remediation.gitops.text import FOOTER, VALID_SENTENCE
from kubepulse.remediation.jobs import JobRefused
from kubepulse.remediation.pullrequests import PullRequests, carries_credential, eligibility_problem
from kubepulse.service.settings import Settings, parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

from githoststub import GITHUB_REPO, GITLAB_REPO, TOKEN, FakeGitHost
from remediationfixtures import CONTROL_PLANE_SELECTOR, s1_answer, s1_finding, s1_objects, snapshot_of

RID = "s_00000000000000a1"
BRANCH = f"kubepulse/fix-{RID}"
S1_FINDING_ID = "f_6022f649b35e7ade"
S1_FILE = """\
# Calico peering for the route reflectors (network team)
apiVersion: crd.projectcalico.org/v1
kind: BGPPeer
metadata:
  name: peer-with-route-reflectors   # do not rename: runbooks use it
spec:
  # Route reflectors are the control-plane nodes
  peerSelector: has(node-role.kubernetes.io/master)
  nodeSelector: all()
---
# The v3 API view of the same peer (calicoctl); not the target's API group
apiVersion: projectcalico.org/v3
kind: BGPPeer
metadata:
  name: peer-with-route-reflectors
spec:
  peerSelector: has(node-role.kubernetes.io/master)
"""
REPO_FILES = {
    "network/calico/bgppeers.yaml": S1_FILE,
    "network/calico/ippools.yaml": (
        "apiVersion: crd.projectcalico.org/v1\nkind: IPPool\nmetadata:\n  name: default\n"
    ),
    "network/README.md": "not yaml\n",
}
STEPS = [
    {"name": "schema", "status": "pass", "detail": "the answer matches the schema"},
    {"name": "evidence", "status": "pass", "detail": "every name in the patch appears in F1, K1, G1, G2"},
    {
        "name": "kubeconform",
        "status": "skipped",
        "detail": "enabled, but core bundles no offline schemas yet: not run",
    },
    {"name": "dry_run", "status": "skipped", "detail": "disabled (remediation.validation.dryRun: false)"},
    {
        "name": "policy",
        "status": "skipped",
        "detail": "disabled (remediation.validation.policy.engine: none)",
    },
    {"name": "sandbox", "status": "skipped", "detail": "runs only in the E3/E4 harness"},
]
PACK = {
    "items": [
        {"id": "F1", "kind": "finding", "source": f"finding {S1_FINDING_ID}"},
        {"id": "K1", "kind": "kb", "source": "kb k8s-1.24-kubeadm-master-label-removed"},
        {"id": "G1", "kind": "yaml", "source": "crd.projectcalico.org/BGPPeer//peer-with-route-reflectors"},
        {"id": "G2", "kind": "node-labels", "source": "nodes"},
    ],
    "metadata": {},
}
CANARIES = ("10.20.30.40", "db01.prod.acme.internal", "ghp_" + "Zx9" * 12, "ops@acme.internal", "hunter2xyz")


def hydrated_answer(**overrides: Any) -> dict[str, Any]:
    text = json.dumps(s1_answer(**overrides)).replace("HOST_1", "cp-1")
    answer: dict[str, Any] = json.loads(text)
    return answer


class Env:
    def __init__(
        self,
        tmp_path: Path,
        *,
        provider: str = "github",
        gitops: Mapping[str, Any] | None = None,
        mode: str = "pull-request",
        files: Mapping[str, str] = REPO_FILES,
        token: str | None = TOKEN,
        objects: list[dict[str, Any]] | None = None,
    ) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        engine = sqlite_engine(tmp_path / "kubepulse.db")
        upgrade(engine)
        self.store = Store(engine)
        self.token_file = tmp_path / "gitops-token"
        if token is not None:
            self.token_file.write_text(token + "\n", encoding="utf-8")
        config = {
            "provider": provider,
            "repo": GITHUB_REPO if provider == "github" else GITLAB_REPO,
            "tokenSecret": "kubepulse-git",
            "pathMapping": [{"match": {"kind": "BGPPeer"}, "path": "network/calico/"}],
            **(gitops or {}),
        }
        self.settings: Settings = parse_settings({"remediation": {"mode": mode, "gitops": config}})
        self.fake = FakeGitHost(provider, files)
        self.events: list[tuple[str, dict[str, Any]]] = []
        snapshot = snapshot_of(objects if objects is not None else s1_objects())
        self.prs = PullRequests(
            settings=self.settings,
            store=self.store,
            snapshot=lambda: snapshot,
            publish=lambda kind, data: self.events.append((kind, dict(data))),
            token=git_token_file(self.token_file),
            transport=self.fake.transport,
        )
        self.store.record_run("ua-s1", [s1_finding()])

    def add_job(
        self,
        *,
        answer: dict[str, Any] | None = None,
        valid: bool = True,
        unsafe: list[dict[str, Any]] | None = None,
        state: str = "completed",
        rid: str = RID,
    ) -> str:
        self.store.start_remediation(
            remediation_id=rid,
            finding_id=S1_FINDING_ID,
            grounded=True,
            provider="openai-compatible",
            model="qwen2.5-1.5b-instruct",
            prompt_version="remediate.v1",
            requested_by="token",
            request_id=None,
            owner=None,
            per_finding=5,
            concurrent=5,
            stale_before="1970-01-01T00:00:00Z",
        )
        chosen = answer if answer is not None else hydrated_answer()
        suggestion = suggestion_document(
            suggestion_id=rid,
            finding_id=S1_FINDING_ID,
            provider="openai-compatible",
            model="qwen2.5-1.5b-instruct",
            grounded=True,
            prompt_version="remediate.v1",
            answer=chosen,
            created_at="2026-12-21T10:00:00Z",
        )
        report = {"suggestion_id": rid, "valid": valid, "unsafe": unsafe or [], "steps": STEPS}
        if state == "completed":
            self.store.update_remediation(
                rid, state="completed", suggestion=suggestion, validation=report, valid=valid, pack=PACK,
                completed_at="2026-12-21T10:00:01Z",
            )  # fmt: skip
        else:
            self.store.update_remediation(rid, state=state)
        return rid

    def create(self, rid: str = RID) -> tuple[dict[str, Any], int]:
        return asyncio.run(self.prs.create(rid, actor="token", request_id="req-1"))

    def refused(self, rid: str = RID) -> JobRefused:
        with pytest.raises(JobRefused) as info:
            self.create(rid)
        return info.value

    def stored(self, rid: str = RID) -> dict[str, Any] | None:
        job = self.store.get_remediation(rid)
        assert job is not None
        pull_request: dict[str, Any] | None = job["pull_request"]
        return pull_request

    def actions(self) -> list[dict[str, Any]]:
        return list(reversed(self.store.list_audit(limit=500)))

    def opened(self) -> dict[str, Any]:
        [pull] = self.fake.pulls
        return pull

    def commit_message(self) -> str:
        put = next(r for r in self.fake.requests if r.method == "PUT")
        body = json.loads(put.content)
        return str(body.get("message") or body.get("commit_message"))


# ---------------------------------------------------------------- the happy path


def test_s1_opens_a_pull_request_with_the_file_edited_in_place(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add_job()
    record, status = env.create()
    assert status == 201
    assert record["state"] == "open"
    assert record["url"] == "https://github.com/acme/gitops/pull/1"
    assert (record["path"], record["document"], record["formatting"]) == (
        "network/calico/bgppeers.yaml",
        0,
        "kept",
    )
    assert record["mapping"] == {"method": "pathMapping", "detail": "pathMapping[0]"}
    assert record["branch"] == BRANCH
    assert record["base_branch"] == "main"
    assert env.stored() == record

    after = env.fake.file(BRANCH, "network/calico/bgppeers.yaml")
    assert after == S1_FILE.replace(
        "  peerSelector: has(node-role.kubernetes.io/master)\n  nodeSelector",
        f"  peerSelector: {CONTROL_PLANE_SELECTOR}\n  nodeSelector",
        1,
    )
    assert env.fake.file("main", "network/calico/bgppeers.yaml") == S1_FILE  # never the base branch
    assert set(env.fake.branches) == {"main", BRANCH}

    pull = env.opened()
    assert pull["base"] == "main"
    assert pull["head"] == BRANCH
    assert (
        pull["title"]
        == "KubePulse: k8s-1.24-kubeadm-master-label-removed on BGPPeer peer-with-route-reflectors"
    )
    body = pull["body"]
    assert body.rstrip().endswith(FOOTER)
    assert VALID_SENTENCE in body
    assert "| `kubeconform` | `skipped` |" in body
    assert "| `sandbox` | `skipped` |" in body
    assert f"- `F1` (`finding`): `finding {S1_FINDING_ID}`" in body
    assert "- `G1` (`yaml`): `crd.projectcalico.org/BGPPeer//peer-with-route-reflectors`" in body
    assert "mapped by `pathMapping[0]`" in body
    assert "Unsafe flags (ADR-0005): none." in body
    assert "Reverting this pull request undoes the change in Git" in body
    assert "cp-1" not in body
    assert "HOST_" in body
    assert "```text" in body  # model text in inert blocks

    assert [e[1]["pull_request_state"] for e in env.events] == ["creating", "open"]
    assert all(e[0] == "remediation.updated" and e[1]["id"] == RID for e in env.events)

    actions = env.actions()
    git = [a for a in actions if a["action"].startswith("gitops.")]
    assert [a["action"] for a in git] == [f"gitops.{c}" for c in env.fake.calls]
    assert all(a["target"] == f"Remediation/{RID}" and a["detail"]["repo"] == GITHUB_REPO for a in git)
    assert (
        next(a for a in git if a["action"] == "gitops.open_pull_request")["detail"]["pr_url"] == record["url"]
    )
    final = actions[-1]
    assert final["action"] == "remediation.pull_request"
    assert final["detail"] == {
        "remediation_id": RID,
        "outcome": "created",
        "url": record["url"],
        "reason": None,
    }


def test_gitlab_merge_request_through_argocd_tracking(tmp_path: Path) -> None:
    objects = s1_objects()
    for obj in objects:
        if obj["kind"] == "BGPPeer" and obj["apiVersion"].startswith("crd."):
            tracking = "network:crd.projectcalico.org/BGPPeer:/peer-with-route-reflectors"
            obj["metadata"]["annotations"] = {"argocd.argoproj.io/tracking-id": tracking}
    objects.append(
        {
            "apiVersion": "argoproj.io/v1alpha1",
            "kind": "Application",
            "metadata": {"name": "network", "namespace": "argocd"},
            "spec": {
                "source": {
                    "repoURL": "git@gitlab.example.com:platform/clusters/gitops.git",
                    "path": "network",
                }
            },
        }
    )
    env = Env(tmp_path, provider="gitlab", gitops={"pathMapping": []}, objects=objects)
    env.add_job()
    record, status = env.create()
    assert status == 201
    assert record["url"] == "https://gitlab.example.com/platform/clusters/gitops/-/merge_requests/1"
    assert record["mapping"]["method"] == "argocd"
    assert CONTROL_PLANE_SELECTOR in (env.fake.file(BRANCH, "network/calico/bgppeers.yaml") or "")
    assert env.fake.requests[0].headers["private-token"] == TOKEN


# ---------------------------------------------------------------- redaction and the token


def test_the_pr_body_title_and_commit_message_are_redacted(tmp_path: Path) -> None:
    env = Env(tmp_path)
    leaky = (
        "Peers at 10.20.30.40 and db01.prod.acme.internal; mail ops@acme.internal; key "
        + CANARIES[2]
        + "; password=hunter2xyz (F1, G2)."
    )
    env.add_job(
        answer=hydrated_answer(
            summary=leaky, probable_cause=leaky, rollback=leaky, risk_of_applying=leaky, assumptions=[leaky]
        )
    )
    env.create()
    pull = env.opened()
    for text in (pull["title"], pull["body"], env.commit_message()):
        for canary in CANARIES:
            assert canary not in text
        assert TOKEN not in text
    assert "IP_1" in pull["body"]
    assert "TOKEN_" in pull["body"]


def test_the_token_never_reaches_logs_audit_store_or_errors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    env = Env(tmp_path)
    env.add_job()
    env.fake.fail["open_pull_request"] = 500  # its body echoes the token
    with caplog.at_level(logging.DEBUG):
        refusal = env.refused()
    assert (refusal.status, refusal.problem_type) == (502, "git-host-error")
    stored = env.stored()
    assert stored is not None
    assert stored["state"] == "failed"
    everything = json.dumps([env.actions(), stored, refusal.detail, refusal.extra, env.events])
    assert TOKEN not in everything
    assert TOKEN not in caplog.text
    assert "injected failure" not in everything
    # The token went to the Git host in a header only.
    assert all(
        TOKEN not in str(r.url) and r.headers["authorization"] == f"Bearer {TOKEN}" for r in env.fake.requests
    )


# ---------------------------------------------------------------- refusals before the claim


def test_an_invalid_suggestion_is_refused_and_nothing_is_sent(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add_job(valid=False)
    refusal = env.refused()
    assert (refusal.status, refusal.problem_type) == (422, "suggestion-not-eligible")
    assert "validation did not pass" in refusal.detail
    assert env.fake.requests == []
    assert env.stored() is None
    assert env.events == []
    assert env.actions()[-1]["detail"]["outcome"] == "refused"


UNSAFE_FLAG = {"category": "touches_kube_system", "detail": "x", "path": None, "borderline": True}
MANIFEST = {
    "format": "manifest",
    "target": s1_answer()["patch"]["target"],
    "body": {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "BGPPeer",
        "metadata": {"name": "peer-with-route-reflectors"},
    },
}
CREDENTIAL_PATCH = {
    **s1_answer()["patch"],
    "body": [{"op": "add", "path": "/metadata/annotations", "value": {"auth": "token=abcd1234efgh5678"}}],
}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"unsafe": [UNSAFE_FLAG]}, "flagged unsafe"),
        ({"answer": hydrated_answer(status="insufficient_context", patch=None)}, "insufficient_context"),
        ({"state": "failed"}, "not completed"),
        ({"answer": hydrated_answer(patch=MANIFEST)}, "manifest"),
        ({"answer": hydrated_answer(patch=CREDENTIAL_PATCH)}, "credential"),
    ],
)
def test_ineligible_suggestions(tmp_path: Path, change: dict[str, Any], reason: str) -> None:
    env = Env(tmp_path)
    env.add_job(**change)
    refusal = env.refused()
    assert (refusal.status, refusal.problem_type) == (422, "suggestion-not-eligible")
    assert reason in refusal.detail
    assert env.fake.requests == []


def test_image_digests_are_not_credentials() -> None:
    assert not carries_credential([{"op": "replace", "path": "/x", "value": "nginx@sha256:" + "a" * 64}])
    assert carries_credential([{"op": "replace", "path": "/x", "value": "Bearer abcdefghijklmnop"}])
    assert eligibility_problem({"state": "queued"}) == "the remediation job is queued, not completed"


def test_mode_configuration_and_unknown_ids(tmp_path: Path) -> None:
    env = Env(tmp_path, mode="advise")
    env.add_job()
    assert env.refused().problem_type == "pull-request-disabled"
    env = Env(tmp_path / "b", token=None)
    env.add_job()
    refusal = env.refused()
    assert (refusal.status, refusal.problem_type) == (422, "gitops-not-configured")
    assert "--gitops-token-file" in refusal.detail
    env = Env(tmp_path / "c", gitops={"repo": "http://github.com/acme/gitops"})
    env.add_job()
    assert env.refused().problem_type == "gitops-not-configured"
    env = Env(tmp_path / "d")
    assert env.refused("s_00000000000000ff").status == 404


# ---------------------------------------------------------------- one pull request per remediation


def test_a_second_request_is_409_and_a_failed_attempt_can_be_retried(tmp_path: Path) -> None:
    env = Env(tmp_path, gitops={"pathMapping": []})
    env.add_job()
    refusal = env.refused()
    assert (refusal.status, refusal.problem_type) == (422, "no-file-mapping")
    assert refusal.extra["notes"]
    stored = env.stored()
    assert stored is not None
    assert stored["state"] == "failed"
    assert "no repository location" in stored["error"]
    assert set(env.fake.branches) == {"main"}  # nothing was created
    # Fix the configuration (a new Env shares the store's file through tmp_path), then retry.
    fixed = Env.__new__(Env)
    fixed.__dict__.update(env.__dict__)
    fixed.prs.settings = parse_settings(
        {
            "remediation": {
                "mode": "pull-request",
                "gitops": {
                    "repo": GITHUB_REPO,
                    "tokenSecret": "g",
                    "pathMapping": [{"match": {"kind": "BGPPeer"}, "path": "network/calico/bgppeers.yaml"}],
                },
            }
        }
    )
    record, status = fixed.create()
    assert status == 201
    assert record["mapping"]["detail"] == "pathMapping[0]"
    again = fixed.refused()
    assert (again.status, again.problem_type) == (409, "pull-request-exists")
    assert again.extra["url"] == record["url"]


def test_an_attempt_in_progress_is_409_until_it_is_stale(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add_job()
    fresh = {"state": "creating", "updated_at": "2999-01-01T00:00:00Z"}
    env.store.set_pull_request(RID, fresh)
    assert env.refused().problem_type == "pull-request-in-progress"
    env.store.set_pull_request(RID, {"state": "creating", "updated_at": "2000-01-01T00:00:00Z"})
    _, status = env.create()
    assert status == 201


def test_a_pull_request_an_earlier_attempt_opened_is_adopted(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add_job()
    env.fake.add_pull(BRANCH)
    record, status = env.create()
    assert status == 200
    assert record["adopted"] is True
    assert record["number"] == 1
    assert "create_branch" not in env.fake.calls
    assert "commit_file" not in env.fake.calls
    assert env.actions()[-1]["detail"]["outcome"] == "adopted"


def test_an_existing_branch_without_a_pull_request_is_409(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add_job()
    env.fake.branches[BRANCH] = env.fake.branches["main"]
    refusal = env.refused()
    assert (refusal.status, refusal.problem_type) == (409, "branch-exists")
    assert "commit_file" not in env.fake.calls


# ---------------------------------------------------------------- files that do not fit


def test_ambiguous_documents_are_refused(tmp_path: Path) -> None:
    files = {**REPO_FILES, "network/calico/copy.yaml": S1_FILE}
    env = Env(tmp_path, files=files)
    env.add_job()
    refusal = env.refused()
    assert refusal.problem_type == "no-file-mapping"
    assert "ambiguous" in refusal.detail


def test_a_patch_the_file_cannot_take_is_refused(tmp_path: Path) -> None:
    file = (
        "apiVersion: crd.projectcalico.org/v1\nkind: BGPPeer\nmetadata:\n  name: peer-with-route-reflectors\n"
        "spec:\n  nodeSelector: all()\n"
    )
    env = Env(tmp_path, files={"network/calico/bgppeers.yaml": file})
    env.add_job()
    refusal = env.refused()
    assert refusal.problem_type == "patch-not-applicable"
    assert "/spec/peerSelector does not exist" in refusal.detail
    assert "create_branch" not in env.fake.calls


# ---------------------------------------------------------------- Git host failures


@pytest.mark.parametrize(
    ("failure", "status", "kind"),
    [(500, 502, "git-host-error"), (403, 502, "git-host-error"), ("timeout", 503, "git-host-unavailable"),
     ("transport", 503, "git-host-unavailable"), (429, 503, "git-host-unavailable")],
)  # fmt: skip
def test_git_host_failures(tmp_path: Path, failure: Any, status: int, kind: str) -> None:
    env = Env(tmp_path)
    env.add_job()
    env.fake.fail["commit_file"] = failure
    refusal = env.refused()
    assert (refusal.status, refusal.problem_type) == (status, kind)
    assert "commit_file" in refusal.detail
    stored = env.stored()
    assert stored is not None
    assert stored["state"] == "failed"
    assert env.events[-1][1]["pull_request_state"] == "failed"
    assert env.actions()[-1]["detail"]["outcome"] == "failed"


def test_a_wrong_token_is_reported_as_refused_credentials(tmp_path: Path) -> None:
    env = Env(tmp_path, token="ghp_wrongWRONGwrongWRONGwrong0123456789")  # noqa: S106 - a test token
    env.add_job()
    refusal = env.refused()
    assert (refusal.status, refusal.problem_type) == (502, "git-host-error")
    assert "refused the token" in refusal.detail
    assert "wrong" not in refusal.detail


# ---------------------------------------------------------------- state refresh


def test_status_refreshes_an_open_pull_request_at_most_once_a_minute(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add_job()
    record, _ = env.create()
    calls = len(env.fake.calls)
    assert asyncio.run(env.prs.status(RID, actor="anonymous", request_id=None))["state"] == "open"
    assert len(env.fake.calls) == calls  # checked just now
    env.store.set_pull_request(RID, {**record, "checked_at": "2000-01-01T00:00:00Z"})
    env.fake.pulls[0].update(state="closed", merged=True)
    refreshed = asyncio.run(env.prs.status(RID, actor="anonymous", request_id=None))
    assert refreshed["state"] == "merged"
    assert refreshed["check_error"] is None
    assert env.fake.calls[-1] == "get_pull_request"
    assert env.events[-1][1]["pull_request_state"] == "merged"
    assert env.stored() == refreshed
    final = len(env.fake.calls)
    asyncio.run(env.prs.status(RID, actor="anonymous", request_id=None))
    assert len(env.fake.calls) == final  # merged is final


def stale_open(env: Env, record: Mapping[str, Any]) -> None:
    env.store.set_pull_request(RID, {**record, "checked_at": "2000-01-01T00:00:00Z"})


def status_now(env: Env) -> dict[str, Any]:
    return asyncio.run(env.prs.status(RID, actor="anonymous", request_id=None))


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (429, {"Retry-After": "120"}),
        (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "{reset}"}),
        (429, {}),
    ],
    ids=["retry-after", "github-reset", "no-hint"],
)
def test_a_rate_limited_state_check_holds_the_next_ones(
    tmp_path: Path, status: int, headers: dict[str, str]
) -> None:
    """Review 2026-12-22 nit 5: the host's Retry-After (or rate-limit reset) holds every later check
    on this replica; the stored record is answered without a host call."""
    env = Env(tmp_path)
    env.add_job()
    record, _ = env.create()
    reset = str(int(time.time()) + 600)
    env.fake.fail["get_pull_request"] = status
    env.fake.fail_headers["get_pull_request"] = {k: v.replace("{reset}", reset) for k, v in headers.items()}
    stale_open(env, record)
    checked = status_now(env)
    assert "rate limiting" in checked["check_error"]
    calls = len(env.fake.calls)
    del env.fake.fail["get_pull_request"]
    stale_open(env, record)
    assert status_now(env)["state"] == "open"
    assert len(env.fake.calls) == calls  # held: no request
    env.prs._hold_until = 0.0  # the hold has run out
    status_now(env)
    assert env.fake.calls[-1] == "get_pull_request"


def test_state_checks_have_a_replica_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from kubepulse.remediation import pullrequests

    monkeypatch.setattr(pullrequests, "CHECK_BUDGET", 2)
    env = Env(tmp_path)
    env.add_job()
    record, _ = env.create()
    calls = len(env.fake.calls)
    for _ in range(4):
        stale_open(env, record)
        status_now(env)
    assert env.fake.calls[calls:] == ["get_pull_request", "get_pull_request"]


def test_the_check_lock_is_dropped_when_a_check_fails(tmp_path: Path) -> None:
    """Review 2026-12-22 nit 4: the per-remediation lock entry goes in `finally`."""
    env = Env(tmp_path)
    env.add_job()
    record, _ = env.create()
    stale_open(env, record)

    async def broken(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("store down")

    env.prs._check = broken  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        status_now(env)
    assert env.prs._checks == {}


def test_a_failed_state_check_keeps_the_record(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add_job()
    record, _ = env.create()
    env.store.set_pull_request(RID, {**record, "checked_at": "2000-01-01T00:00:00Z"})
    env.fake.fail["get_pull_request"] = 502
    checked = asyncio.run(env.prs.status(RID, actor="anonymous", request_id=None))
    assert checked["state"] == "open"
    assert "HTTP 502" in checked["check_error"]
    with pytest.raises(JobRefused) as info:
        asyncio.run(env.prs.status("s_00000000000000ff", actor="anonymous", request_id=None))
    assert info.value.status == 404


# ---------------------------------------------------------------- review: mapping and listing


def argocd_objects(path: str) -> list[dict[str, Any]]:
    """S1 with the BGPPeer tracked by the Argo CD Application `network` (source path `path`)."""
    objects = s1_objects()
    for obj in objects:
        if obj["kind"] == "BGPPeer" and obj["apiVersion"].startswith("crd."):
            tracking = "network:crd.projectcalico.org/BGPPeer:/peer-with-route-reflectors"
            obj["metadata"]["annotations"] = {"argocd.argoproj.io/tracking-id": tracking}
    objects.append(
        {
            "apiVersion": "argoproj.io/v1alpha1",
            "kind": "Application",
            "metadata": {"name": "network", "namespace": "argocd"},
            "spec": {"source": {"repoURL": GITHUB_REPO, "path": path}},
        }
    )
    return objects


def test_github_lists_the_mapped_directorys_own_tree(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add_job()
    env.create()
    head = env.fake.branches["main"]
    trees = [r.url.path for r in env.fake.requests if "/git/trees/" in r.url.path]
    assert trees == [f"/repos/acme/gitops/git/trees/{env.fake.tree_sha(head, 'network/calico')}"]
    assert f"/repos/acme/gitops/git/trees/{head}" not in trees  # never the whole repository
    listing = [r for r in env.fake.requests if r.url.path == "/repos/acme/gitops/contents/network"]
    assert len(listing) == 1
    assert listing[0].url.params["ref"] == head


@pytest.mark.parametrize("failure", [404, 422])
def test_a_location_the_host_refuses_is_skipped_for_the_next_one(tmp_path: Path, failure: int) -> None:
    """Review 2026-12-22 m2: the Argo CD location's tree answers 404 (or 422); the pathMapping rule
    after it is still tried, and the request opens."""
    files = {**REPO_FILES, "apps/other.yaml": "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: x\n"}
    env = Env(tmp_path, files=files, objects=argocd_objects("apps"))
    head = env.fake.branches["main"]
    env.fake.fail_paths[f"/repos/acme/gitops/git/trees/{env.fake.tree_sha(head, 'apps')}"] = failure
    env.add_job()
    record, status = env.create()
    assert status == 201
    assert record["mapping"]["method"] == "pathMapping"
    failed = [
        a for a in env.actions() if a["action"] == "gitops.list_tree" and a["detail"]["status"] == failure
    ]
    assert len(failed) == 1


@pytest.mark.parametrize(("failure", "status"), [(500, 502), (401, 502), (429, 503)])
def test_a_host_failure_while_mapping_still_ends_the_attempt(
    tmp_path: Path, failure: int, status: int
) -> None:
    files = {**REPO_FILES, "apps/other.yaml": "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: x\n"}
    env = Env(tmp_path, files=files, objects=argocd_objects("apps"))
    head = env.fake.branches["main"]
    env.fake.fail_paths[f"/repos/acme/gitops/git/trees/{env.fake.tree_sha(head, 'apps')}"] = failure
    env.add_job()
    refusal = env.refused()
    assert refusal.status == status
    assert "create_branch" not in env.fake.calls


def test_a_symbolic_link_is_not_followed_to_another_file(tmp_path: Path) -> None:
    """Review 2026-12-22 nit 2: GitHub's contents API answers a link with its target's file."""
    env = Env(
        tmp_path, gitops={"pathMapping": [{"match": {"kind": "BGPPeer"}, "path": "network/peer-link.yaml"}]}
    )
    env.fake.symlinks["network/peer-link.yaml"] = "network/calico/bgppeers.yaml"
    env.add_job()
    refusal = env.refused()
    assert refusal.problem_type == "no-file-mapping"
    assert any("symbolic link" in note for note in refusal.extra["notes"])
    assert "commit_file" not in env.fake.calls


# ---------------------------------------------------------------- review m4: the target stays the target

TARGET = dict(s1_answer()["patch"]["target"])


@pytest.mark.parametrize(
    "patch",
    [
        {"format": "json-patch", "body": [{"op": "replace", "path": "/metadata/name", "value": "other"}]},
        {
            "format": "json-patch",
            "body": [{"op": "add", "path": "/metadata/namespace", "value": "kube-system"}],
        },
        {"format": "json-patch", "body": [{"op": "remove", "path": "/kind"}]},
        {"format": "json-patch", "body": [{"op": "replace", "path": "/kind", "value": "IPPool"}]},
        {"format": "json-patch", "body": [{"op": "move", "from": "/metadata/name", "path": "/spec/x"}]},
        {"format": "json-patch", "body": [{"op": "copy", "from": "/spec/x", "path": "/metadata/name"}]},
        {
            "format": "json-patch",
            "body": [{"op": "replace", "path": "/metadata", "value": {"name": "other"}}],
        },
        {"format": "json-patch", "body": [{"op": "replace", "path": "", "value": {"kind": "IPPool"}}]},
        {"format": "strategic-merge", "body": {"metadata": {"name": "other"}}},
        {"format": "strategic-merge", "body": {"kind": "IPPool"}},
        {"format": "strategic-merge", "body": {"metadata": {"namespace": "kube-system"}}},
        {"format": "strategic-merge", "body": {"metadata": None}},
    ],
)
def test_a_patch_that_renames_or_moves_the_object_is_not_eligible(patch: dict[str, Any]) -> None:
    from kubepulse.remediation.pullrequests import identity_problem

    assert identity_problem({**patch, "target": TARGET}) is not None


@pytest.mark.parametrize(
    "patch",
    [
        {
            "format": "json-patch",
            "body": [{"op": "replace", "path": "/apiVersion", "value": "projectcalico.org/v3"}],
        },
        {"format": "json-patch", "body": [{"op": "test", "path": "/metadata/name", "value": "x"}]},
        {
            "format": "json-patch",
            "body": [{"op": "replace", "path": "/metadata/name", "value": TARGET["name"]}],
        },
        {"format": "json-patch", "body": [{"op": "add", "path": "/metadata/labels", "value": {"a": "b"}}]},
        {"format": "strategic-merge", "body": {"metadata": {"name": TARGET["name"], "labels": {"a": "b"}}}},
        {"format": "strategic-merge", "body": {"spec": {"peerSelector": "all()"}}},
    ],
)
def test_a_patch_that_keeps_the_identity_is_eligible(patch: dict[str, Any]) -> None:
    from kubepulse.remediation.pullrequests import identity_problem

    assert identity_problem({**patch, "target": TARGET}) is None


def test_a_rename_is_refused_before_anything_is_sent(tmp_path: Path) -> None:
    env = Env(tmp_path)
    rename = {**s1_answer()["patch"], "body": [{"op": "replace", "path": "/metadata/name", "value": "evil"}]}
    env.add_job(answer=hydrated_answer(patch=rename))
    refusal = env.refused()
    assert (refusal.status, refusal.problem_type) == (422, "suggestion-not-eligible")
    assert "kind, name or namespace" in refusal.detail
    assert env.fake.requests == []


def test_apply_patch_refuses_a_patched_document_with_another_identity() -> None:
    from kubepulse.remediation.gitops.yamledit import (
        YamlEditError,
        apply_patch,
        find_documents,
        load_documents,
    )

    (match,) = find_documents(load_documents(S1_FILE), TARGET)
    with pytest.raises(YamlEditError, match="kind, name or namespace"):
        apply_patch(S1_FILE, match, [{"op": "replace", "path": "/metadata/name", "value": "other"}])
    with pytest.raises(YamlEditError, match="kind, name or namespace"):
        apply_patch(S1_FILE, match, [{"op": "add", "path": "/metadata/namespace", "value": "x"}])
    kept = apply_patch(
        S1_FILE, match, [{"op": "replace", "path": "/apiVersion", "value": "crd.projectcalico.org/v2"}]
    )
    assert "crd.projectcalico.org/v2" in kept.text


# ---------------------------------------------------------------- review m3: no markup from the cluster

INJECTIONS = (
    "```\n</details>",
    "@platform-team",
    "<img src=x onerror=alert(1)>",
    "[click](https://evil.example)",
    "<b>raw</b>",
)


def outside_code(markdown: str) -> str:
    """The body with fenced blocks and inline code spans removed: what the host would render."""
    out: list[str] = []
    fence: str | None = None
    for line in markdown.split("\n"):
        stripped = line.strip()
        if fence is None and re.match(r"^`{3,}", stripped):
            fence = re.match(r"^`+", stripped).group(0)  # type: ignore[union-attr]
            continue
        if fence is not None:
            if stripped == fence:
                fence = None
            continue
        out.append(re.sub(r"`[^`\n]*`", "", line))
    return "\n".join(out)


def test_cluster_controlled_text_cannot_add_markup_to_the_pr_body() -> None:
    from kubepulse.remediation.gitops.text import pr_redactor, render

    evil = " ".join(INJECTIONS)
    job = {
        "id": RID,
        "finding_id": f"f_{evil}",
        "model": f"m {evil}",
        "prompt_version": evil,
        "grounded": True,
        "suggestion": {
            "summary": evil,
            "probable_cause": evil,
            "risk_of_applying": evil,
            "rollback": evil,
            "assumptions": [evil],
            "citations": ["G1", evil],
            "patch": {"format": "json-patch", "target": TARGET, "body": []},
        },
        "validation": {"steps": [{"name": evil, "status": evil, "detail": f"note: {evil}"}], "unsafe": []},
        "pack": {"items": [{"id": "G1", "kind": evil, "source": f"crd/BGPPeer//{evil}"}]},
    }
    texts = render(
        remediation=job,
        finding={"kb_id": evil, "severity": evil},
        target={**TARGET, "name": f"peer {evil}"},
        path=f"network/{evil}.yaml",
        mapping_detail=f"Argo CD Application argocd/network, path {evil}",
        formatting_kept=True,
        redactor=pr_redactor([], []),
    )
    rendered = outside_code(texts.body)
    for marker in ("@platform-team", "<img", "](https://", "<b>", "</details>"):
        assert marker not in rendered, marker
    assert "mapped by `Argo CD Application argocd/network, path" in texts.body
    assert "network/" in texts.body
