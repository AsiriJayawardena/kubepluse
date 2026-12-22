"""Pull-request mode: the GitHub (REST v3) and GitLab (REST v4) clients (api.md "Pull requests").

Recorded, documented-shape responses through an httpx MockTransport (`githoststub.FakeGitHost`);
no network. Checks the request shapes, the token header (never the URL), one audit record per
request (failures and cancellations included), the error mapping, and that no error, record or log
line carries the token or a response body.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
import pytest

from kubepulse.remediation.gitops.hosts import GitHostError, HostCall, RepoFile, make_host
from kubepulse.remediation.gitops.repo import parse_repo

from githoststub import GITHUB_REPO, GITLAB_REPO, TOKEN, FakeGitHost

FILES = {
    "apps/shop/web.yaml": "kind: Deployment\n",
    "apps/shop/svc.yml": "kind: Service\n",
    "README.md": "hi\n",
}


class Recorder:
    def __init__(self) -> None:
        self.calls: list[HostCall] = []

    async def __call__(self, call: HostCall) -> None:
        self.calls.append(call)


def host_for(fake: FakeGitHost, recorder: Recorder, token: str | None = TOKEN) -> Any:
    repo = parse_repo(fake.provider, GITHUB_REPO if fake.provider == "github" else GITLAB_REPO)
    return make_host(repo, lambda: token, recorder, transport=fake.transport, timeout_seconds=5)


async def full_flow(fake: FakeGitHost, recorder: Recorder) -> dict[str, Any]:
    async with host_for(fake, recorder) as host:
        head = await host.branch_head("main")
        assert head is not None
        assert await host.branch_head("kubepulse/fix-s_0000000000000001") is None
        listing = await host.list_files(head, "apps/shop")
        file = await host.get_file(head, "apps/shop/web.yaml")
        assert isinstance(file, RepoFile)
        missing = await host.get_file(head, "apps/shop/nope.yaml")
        created = await host.create_branch("kubepulse/fix-s_0000000000000001", head)
        again = await host.create_branch("kubepulse/fix-s_0000000000000001", head)
        await host.commit_file("kubepulse/fix-s_0000000000000001", file, "kind: Deployment\nx: 1\n", "msg")
        none = await host.find_pull_request("kubepulse/fix-s_0000000000000001")
        opened = await host.open_pull_request("kubepulse/fix-s_0000000000000001", "main", "title", "body")
        found = await host.find_pull_request("kubepulse/fix-s_0000000000000001")
        fake.pulls[0]["merged"] = True
        fake.pulls[0]["state"] = "closed"
        merged = await host.get_pull_request(opened.number)
    return {
        "listing": listing, "file": file, "missing": missing, "created": created, "again": again,
        "none": none, "opened": opened, "found": found, "merged": merged,
    }  # fmt: skip


@pytest.mark.parametrize("provider", ["github", "gitlab"])
def test_full_flow_against_documented_responses(provider: str) -> None:
    fake, recorder = FakeGitHost(provider, FILES), Recorder()
    out = asyncio.run(full_flow(fake, recorder))
    assert sorted(out["listing"].paths) == ["apps/shop/svc.yml", "apps/shop/web.yaml"]
    assert out["file"].text == "kind: Deployment\n"
    assert out["missing"] is None
    assert (out["created"], out["again"]) == (True, False)
    assert out["none"] is None
    assert out["opened"].state == "open"
    assert out["opened"].number == 1
    assert out["found"] == out["opened"]
    assert out["merged"].state == "merged"
    assert fake.file("kubepulse/fix-s_0000000000000001", "apps/shop/web.yaml") == "kind: Deployment\nx: 1\n"
    assert fake.file("main", "apps/shop/web.yaml") == "kind: Deployment\n"  # the base branch never changes
    expected_url = (
        "https://github.com/acme/gitops/pull/1"
        if provider == "github"
        else "https://gitlab.example.com/platform/clusters/gitops/-/merge_requests/1"
    )
    assert out["opened"].url == expected_url
    # One audit record per request, in order, with the request's call name.
    assert [c.call for c in recorder.calls] == fake.calls
    assert [c.outcome for c in recorder.calls if c.call == "create_branch"] == [
        "ok",
        "http_422" if provider == "github" else "http_400",
    ]
    assert [c.pr_url for c in recorder.calls if c.call == "open_pull_request"] == [expected_url]
    for request in fake.requests:
        assert TOKEN not in str(request.url)
        assert request.url.scheme == "https"
        assert request.method in ("GET", "POST", "PUT")
        assert "merge" not in request.url.path.rsplit("/", 1)[-1] or request.url.path.endswith(
            "merge_requests"
        )


def test_github_request_shapes() -> None:
    fake, recorder = FakeGitHost("github", FILES), Recorder()
    asyncio.run(full_flow(fake, recorder))
    first = fake.requests[0]
    assert first.headers["authorization"] == f"Bearer {TOKEN}"
    assert first.headers["x-github-api-version"] == "2022-11-28"
    assert first.headers["accept"] == "application/vnd.github+json"
    assert first.url.host == "api.github.com"
    opened = next(r for r in fake.requests if r.method == "POST" and r.url.path.endswith("/pulls"))
    import json

    body = json.loads(opened.content)
    assert body == {
        "title": "title",
        "head": "kubepulse/fix-s_0000000000000001",
        "base": "main",
        "body": "body",
        "draft": False,
    }
    put = next(r for r in fake.requests if r.method == "PUT")
    assert json.loads(put.content)["branch"] == "kubepulse/fix-s_0000000000000001"
    assert json.loads(put.content)["sha"] == fake.blob_sha("kind: Deployment\n")  # no lost update


def test_gitlab_request_shapes_and_pagination() -> None:
    files = {f"apps/shop/f{i:03}.yaml": "a: 1\n" for i in range(250)}
    fake, recorder = FakeGitHost("gitlab", files), Recorder()

    async def run() -> Any:
        async with host_for(fake, recorder) as host:
            head = await host.branch_head("main")
            return await host.list_files(head, "apps/shop")

    listing = asyncio.run(run())
    assert len(listing.paths) == 250
    assert fake.calls.count("list_tree") == 3  # 100 per page, X-Next-Page followed
    first = fake.requests[0]
    assert first.headers["private-token"] == TOKEN
    assert "authorization" not in first.headers
    assert "/api/v4/projects/platform%2Fclusters%2Fgitops/" in first.url.raw_path.decode()


@pytest.mark.parametrize(
    ("status", "kind", "unavailable"),
    [(401, "auth", False), (403, "auth", False), (404, "not_found", False), (409, "conflict", False),
     (429, "rate_limited", True), (500, "server", False), (418, "client", False)],
)  # fmt: skip
def test_error_mapping_never_echoes_the_body(status: int, kind: str, unavailable: bool) -> None:
    fake, recorder = FakeGitHost("github", FILES), Recorder()
    fake.fail["open_pull_request"] = status

    async def run() -> None:
        async with host_for(fake, recorder) as host:
            await host.open_pull_request("b", "main", "t", "x")

    with pytest.raises(GitHostError) as info:
        asyncio.run(run())
    assert info.value.kind == kind
    assert info.value.status == status
    assert info.value.unavailable is unavailable
    assert TOKEN not in str(info.value)
    assert "injected" not in str(info.value)
    assert recorder.calls[-1].outcome == f"http_{status}"


@pytest.mark.parametrize(
    ("failure", "kind", "outcome"),
    [("timeout", "timeout", "timeout"), ("transport", "transport", "transport_error")],
)
def test_timeouts_and_transport_errors_are_unavailable_and_audited(
    failure: str, kind: str, outcome: str
) -> None:
    fake, recorder = FakeGitHost("gitlab", FILES), Recorder()
    fake.fail["get_branch"] = failure

    async def run() -> None:
        async with host_for(fake, recorder) as host:
            await host.branch_head("main")

    with pytest.raises(GitHostError) as info:
        asyncio.run(run())
    assert info.value.kind == kind
    assert info.value.unavailable
    assert [c.outcome for c in recorder.calls] == [outcome]


def test_no_token_sends_nothing() -> None:
    fake, recorder = FakeGitHost("github", FILES), Recorder()

    async def run() -> None:
        async with host_for(fake, recorder, token=None) as host:
            await host.branch_head("main")

    with pytest.raises(GitHostError) as info:
        asyncio.run(run())
    assert info.value.kind == "no_token"
    assert fake.requests == []
    assert recorder.calls == []


def test_redirects_are_not_followed() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"location": "https://evil.example/steal"})

    recorder = Recorder()
    repo = parse_repo("github", GITHUB_REPO)

    async def run() -> None:
        async with make_host(repo, lambda: TOKEN, recorder, transport=httpx.MockTransport(handler)) as host:
            await host.branch_head("main")

    with pytest.raises(GitHostError) as info:
        asyncio.run(run())
    assert info.value.status == 302
    assert [r.url.host for r in seen] == ["api.github.com"]


def test_a_failing_audit_sink_stops_the_host() -> None:
    fake = FakeGitHost("github", FILES)

    async def broken(call: HostCall) -> None:
        raise RuntimeError("store down")

    repo = parse_repo("github", GITHUB_REPO)

    async def run() -> None:
        async with make_host(repo, lambda: TOKEN, broken, transport=fake.transport) as host:
            await host.branch_head("main")
            await host.branch_head("main")

    with pytest.raises(RuntimeError, match="store down"):
        asyncio.run(run())
    assert len(fake.requests) == 1  # nothing unaudited follows


def test_a_cancelled_request_is_recorded(caplog: pytest.LogCaptureFixture) -> None:
    started = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.sleep(30)
        return httpx.Response(200, json={})

    recorder = Recorder()
    repo = parse_repo("github", GITHUB_REPO)

    async def run() -> None:
        async with make_host(repo, lambda: TOKEN, recorder, transport=httpx.MockTransport(handler)) as host:
            task = asyncio.create_task(host.branch_head("main"))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    with caplog.at_level(logging.DEBUG):
        asyncio.run(run())
    assert [c.outcome for c in recorder.calls] == ["cancelled"]
    assert TOKEN not in caplog.text


# ---------------------------------------------------------------- review 2026-12-22 (m2, nits 2, 3, 5)


@pytest.mark.parametrize("under", ["apps/shop", "apps", "", "nowhere", "README.md"])
def test_github_lists_only_the_directorys_own_tree(under: str) -> None:
    files = {**FILES, "other/deep/x.yaml": "a: 1\n"}
    fake, recorder = FakeGitHost("github", files), Recorder()
    head = fake.branches["main"]

    async def run() -> Any:
        async with host_for(fake, recorder) as host:
            return await host.list_files(head, under)

    listing = asyncio.run(run())
    assert sorted(listing.paths) == sorted(p for p in files if not under or p.startswith(under + "/"))
    trees = [r.url.path for r in fake.requests if "/git/trees/" in r.url.path]
    if under in ("apps/shop", "apps"):
        assert trees == [f"/repos/acme/gitops/git/trees/{fake.tree_sha(head, under)}"]
    elif under == "":
        assert trees == [f"/repos/acme/gitops/git/trees/{head}"]  # the root is the whole repository
    else:
        assert trees == []  # no such directory: nothing listed
    assert all(c.call == "list_tree" for c in recorder.calls)


def test_github_refuses_a_symbolic_link_followed_to_its_target() -> None:
    from kubepulse.remediation.gitops.hosts import FileProblem

    fake, recorder = FakeGitHost("github", FILES), Recorder()
    fake.symlinks["apps/link.yaml"] = "apps/shop/web.yaml"

    async def run() -> Any:
        async with host_for(fake, recorder) as host:
            return await host.get_file("main", "apps/link.yaml")

    with pytest.raises(FileProblem, match="symbolic link"):
        asyncio.run(run())


def test_a_rate_limit_reset_becomes_retry_after() -> None:
    fake, recorder = FakeGitHost("github", FILES), Recorder()
    fake.fail["get_pull_request"] = 403
    fake.fail_headers["get_pull_request"] = {
        "x-ratelimit-remaining": "0",
        "x-ratelimit-reset": str(int(time.time()) + 300),
    }

    async def run() -> None:
        async with host_for(fake, recorder) as host:
            await host.get_pull_request(1)

    with pytest.raises(GitHostError) as info:
        asyncio.run(run())
    assert info.value.kind == "rate_limited"
    assert info.value.retry_after is not None
    assert 290 <= info.value.retry_after <= 300
    fake.fail_headers["get_pull_request"] = {"Retry-After": "999999"}
    fake.fail["get_pull_request"] = 429
    with pytest.raises(GitHostError) as info:
        asyncio.run(run())
    assert info.value.retry_after == 3600  # bounded


def test_the_token_file_is_read_once_per_context_off_the_event_loop() -> None:
    fake, recorder = FakeGitHost("github", FILES), Recorder()
    reads: list[bool] = []

    def token() -> str:
        try:
            asyncio.get_running_loop()
            reads.append(True)  # on the event loop thread
        except RuntimeError:
            reads.append(False)
        return TOKEN

    repo = parse_repo("github", GITHUB_REPO)

    async def run() -> None:
        async with make_host(repo, token, recorder, transport=fake.transport) as host:
            await host.branch_head("main")
            await host.branch_head("main")
            await host.get_file("main", "README.md")

    asyncio.run(run())
    assert reads == [False]
    assert len(fake.requests) == 3
