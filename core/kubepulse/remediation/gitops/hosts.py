"""Git hosts for pull-request mode: GitHub (REST v3) and GitLab (REST v4) behind one interface.

Each host can read a branch head, list and read files, create a branch, commit one file, find, open
and read a pull (merge) request. Nothing here merges, deletes, force-pushes or writes to the base
branch: the orchestrator only ever commits to its own `kubepulse/` branch.

- **Transport:** httpx over https to the repository's API base only (`repo.RepoRef.api_base`),
  `follow_redirects=False` and `trust_env=False` (no environment proxy, `.netrc` or
  `SSL_CERT_FILE`), so the token can reach no other host. TLS uses certifi's bundle, loaded off the
  event loop. Each request is bounded by its own timeout; bodies over 8 MiB are refused.
- **Token:** read from the mounted file once per host context (one pull request or one state check;
  rotation applies from the next), on a worker thread, and sent in a header only
  (`Authorization: Bearer` for GitHub, `PRIVATE-TOKEN` for GitLab), never in a URL, a log, an error
  or the audit.
- **Listing:** GitHub lists a directory through its own tree (its tree sha from the contents
  listing of its parent, then that tree recursively), never the whole repository; GitLab lists the
  path recursively, 100 entries a page.
- **Files:** GitHub's contents API follows a symbolic link to a file and answers with the target's
  path; such an answer is refused (`FileProblem`), so core never edits a file it did not map.
- **Audit:** every request becomes a `HostCall` handed to `on_call` as soon as it finishes, and
  awaited before anything else is sent; a request cancelled in flight is recorded as `cancelled`.
  A sink that raises stops the host: no unaudited request follows.
- **Errors:** `GitHostError(kind, message, status)`. Messages name the call and the HTTP status,
  never a response body (which could echo the request) or the token.

The request and response shapes follow the public API references (GitHub REST
https://docs.github.com/en/rest, GitLab REST https://docs.gitlab.com/ee/api/rest/). Tests use
recorded, documented-shape responses through an httpx MockTransport; no test calls a real host.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Final, Protocol, Self
from urllib.parse import quote

import httpx

from kubepulse import __version__
from kubepulse.remediation.gitops.repo import RepoRef
from kubepulse.remediation.openai_compatible import _tls_context
from kubepulse.snapshot.formats import utc_now

MAX_RESPONSE_BYTES: Final = 8 * 1024 * 1024
MAX_FILE_BYTES: Final = 1024 * 1024
MAX_TREE_PAGES: Final = 20  # GitLab lists a tree 100 entries per page
TIMEOUT_SECONDS: Final = 30.0
CALLS: Final = (
    "get_branch",
    "list_tree",
    "get_file",
    "create_branch",
    "commit_file",
    "find_pull_request",
    "open_pull_request",
    "get_pull_request",
)


@dataclass(frozen=True)
class HostCall:
    """One HTTP request to the Git host, for the audit (api.md "Pull requests")."""

    ts: str
    call: str
    method: str
    status: int | None
    outcome: str  # ok, http_<status>, timeout, transport_error, too_large, malformed, cancelled
    latency_ms: int
    branch: str | None = None
    path: str | None = None
    pr_url: str | None = None


CallSink = Callable[[HostCall], Awaitable[None]]


class GitHostError(Exception):
    """A request the Git host refused, or that did not complete. Kinds: auth, not_found, conflict,
    rate_limited, server, client, timeout, transport, malformed, no_token."""

    def __init__(
        self, kind: str, message: str, *, status: int | None = None, retry_after: int | None = None
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status = status
        self.retry_after = retry_after

    @property
    def unavailable(self) -> bool:
        """503 rather than 502: the host could not be reached in time, or asked us to slow down."""
        return self.kind in ("timeout", "transport", "rate_limited")


class FileProblem(ValueError):
    """A repository file that cannot be edited: too large, binary, not UTF-8, or not a file."""


@dataclass(frozen=True)
class RepoFile:
    path: str
    text: str
    version: str  # GitHub: the blob sha; GitLab: the last commit id. Guards the commit (no lost update).


@dataclass(frozen=True)
class FileList:
    paths: tuple[str, ...]
    sizes: Mapping[str, int] = field(default_factory=dict)
    truncated: bool = False


@dataclass(frozen=True)
class PullInfo:
    number: int
    url: str
    state: str  # open | merged | closed


class GitHost(Protocol):
    provider: str
    repo: RepoRef

    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None: ...
    async def branch_head(self, branch: str) -> str | None: ...
    async def list_files(self, ref: str, under: str) -> FileList: ...
    async def get_file(self, ref: str, path: str) -> RepoFile | None: ...
    async def create_branch(self, branch: str, sha: str) -> bool: ...
    async def commit_file(self, branch: str, file: RepoFile, text: str, message: str) -> None: ...
    async def find_pull_request(self, branch: str) -> PullInfo | None: ...
    async def open_pull_request(self, branch: str, base: str, title: str, body: str) -> PullInfo: ...
    async def get_pull_request(self, number: int) -> PullInfo: ...


@dataclass(frozen=True)
class _Answer:
    status: int
    data: Any
    headers: httpx.Headers


MAX_RETRY_AFTER_SECONDS: Final = 3600


def _retry_after(headers: httpx.Headers) -> int | None:
    value = headers.get("retry-after", "").strip()
    return min(int(value), MAX_RETRY_AFTER_SECONDS) if value.isdigit() else None


def _reset_after(headers: httpx.Headers) -> int | None:
    """Seconds until a primary rate limit resets: GitHub's `x-ratelimit-reset` or GitLab's
    `ratelimit-reset` (epoch seconds), at most an hour; None without one."""
    for name in ("x-ratelimit-reset", "ratelimit-reset"):
        value = headers.get(name, "").strip()
        if value.isdigit():
            return min(max(0, int(value) - int(time.time())), MAX_RETRY_AFTER_SECONDS)
    return None


def _decode(content: Any, path: str) -> str:
    if not isinstance(content, str):
        raise FileProblem(f"{path} has no content in the answer (too large for the API, or not a file)")
    try:
        raw = base64.b64decode(content, validate=False)
    except (binascii.Error, ValueError):
        raise FileProblem(f"{path}: the content is not base64") from None
    if len(raw) > MAX_FILE_BYTES:
        raise FileProblem(f"{path} is larger than {MAX_FILE_BYTES // 1024} KiB")
    if b"\x00" in raw:
        raise FileProblem(f"{path} is a binary file")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise FileProblem(f"{path} is not UTF-8 text") from None


def _encode(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _str(data: Any, *keys: str) -> str:
    value: Any = data
    for key in keys:
        value = value.get(key) if isinstance(value, Mapping) else None
    if not isinstance(value, str) or not value:
        raise ValueError(f"{'.'.join(keys)} is missing")
    return value


class _HttpHost:
    provider = ""

    def __init__(
        self,
        repo: RepoRef,
        token: Callable[[], str | None],
        on_call: CallSink,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = TIMEOUT_SECONDS,
    ) -> None:
        self.repo = repo
        self._token = token
        self._token_value: str | None = None
        self._on_call = on_call
        self._transport = transport
        self.timeout_seconds = timeout_seconds
        self._client: httpx.AsyncClient | None = None

    def __repr__(self) -> str:
        return f"{type(self).__name__}(repo={self.repo.web_url!r})"

    async def __aenter__(self) -> Self:
        verify: Any = True if self._transport is not None else await asyncio.to_thread(_tls_context)
        # The mounted file is read once per context (one pull request, or one state check), on a
        # worker thread: a stat and a read must not block the event loop. Rotation applies from the
        # next context.
        self._token_value = await asyncio.to_thread(self._token)
        self._client = httpx.AsyncClient(
            base_url=self.repo.api_base,
            follow_redirects=False,
            trust_env=False,
            verify=verify,
            timeout=httpx.Timeout(self.timeout_seconds),
            transport=self._transport,
        )
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self._token_value = None
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _auth(self, token: str) -> dict[str, str]:
        raise NotImplementedError

    async def _request(
        self,
        call: str,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        body: Any = None,
        ok: Sequence[int] = (200,),
        quiet: Sequence[int] = (),
        branch: str | None = None,
        path: str | None = None,
        pr_url: Callable[[Any], str | None] | None = None,
    ) -> _Answer:
        """One audited request. `ok` statuses are parsed as JSON; `quiet` ones (404 for "missing",
        a conflict meaning "exists") return with no data; anything else raises GitHostError."""
        client = self._client
        if client is None:
            raise RuntimeError("use the host as an async context manager")
        token = self._token_value
        if not token:
            raise GitHostError("no_token", "no Git token is mounted (see --gitops-token-file)")
        headers = {"User-Agent": f"kubepulse-core/{__version__}", **self._auth(token)}
        ts, started = utc_now(), time.monotonic()

        async def record(outcome: str, status: int | None, data: Any = None) -> None:
            url_of = pr_url(data) if pr_url is not None and data is not None else None
            await self._on_call(
                HostCall(
                    ts=ts,
                    call=call,
                    method=method,
                    status=status,
                    outcome=outcome,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    branch=branch,
                    path=path,
                    pr_url=url_of,
                )
            )

        oversized = False
        try:
            async with asyncio.timeout(self.timeout_seconds):
                async with client.stream(method, url, params=params, json=body, headers=headers) as response:
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_RESPONSE_BYTES:
                            oversized = True
                            break
                        chunks.append(chunk)
                    status, raw, answer_headers = response.status_code, b"".join(chunks), response.headers
        except (TimeoutError, httpx.TimeoutException):
            await record("timeout", None)
            raise GitHostError(
                "timeout", f"{call}: the Git host did not answer within {self.timeout_seconds:g}s"
            ) from None
        except httpx.HTTPError as exc:
            await record("transport_error", None)
            raise GitHostError(
                "transport", f"{call}: cannot reach the Git host ({exc.__class__.__name__})"
            ) from None
        except asyncio.CancelledError:
            await record("cancelled", None)
            raise
        if oversized:
            await record("too_large", status)
            raise GitHostError("malformed", f"{call}: the answer is larger than 8 MiB", status=status)
        if status in ok:
            try:
                data = json.loads(raw) if raw else None
            except (ValueError, UnicodeDecodeError):
                await record("malformed", status)
                raise GitHostError("malformed", f"{call}: the answer is not JSON", status=status) from None
            await record("ok", status, data)
            return _Answer(status, data, answer_headers)
        await record(f"http_{status}", status)
        if status in quiet:
            return _Answer(status, None, answer_headers)
        raise self._error(call, status, answer_headers)

    @staticmethod
    def _error(call: str, status: int, headers: httpx.Headers) -> GitHostError:
        retry = _retry_after(headers)
        if status == 429 or (status == 403 and (headers.get("x-ratelimit-remaining") == "0" or retry)):
            return GitHostError(
                "rate_limited",
                f"{call}: the Git host is rate limiting (HTTP {status})",
                status=status,
                retry_after=retry if retry is not None else _reset_after(headers),
            )
        if status in (401, 403):
            return GitHostError(
                "auth",
                f"{call}: the Git host refused the token (HTTP {status}); check "
                "remediation.gitops.tokenSecret and the token's permissions on the repository",
                status=status,
            )
        if status == 404:
            return GitHostError(
                "not_found",
                f"{call}: not found (HTTP 404); the repository, branch or file is missing, "
                "or the token cannot see it",
                status=status,
            )
        if status in (409, 422):
            return GitHostError(
                "conflict", f"{call}: the Git host reported a conflict (HTTP {status})", status=status
            )
        if status >= 500:
            return GitHostError("server", f"{call}: the Git host failed (HTTP {status})", status=status)
        return GitHostError(
            "client", f"{call}: the Git host refused the request (HTTP {status})", status=status
        )

    @staticmethod
    def _malformed(call: str, exc: Exception) -> GitHostError:
        return GitHostError("malformed", f"{call}: unexpected answer ({exc})")


class GitHubHost(_HttpHost):
    provider = "github"

    def _auth(self, token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    @property
    def _prefix(self) -> str:
        return f"/repos/{quote(self.repo.owner, safe='')}/{quote(self.repo.name, safe='')}"

    @staticmethod
    def _pull(data: Any) -> PullInfo:
        number = data.get("number") if isinstance(data, Mapping) else None
        if not isinstance(number, int) or isinstance(number, bool):
            raise ValueError("number is missing")
        merged = bool(data.get("merged") or data.get("merged_at"))
        state = "merged" if merged else ("open" if data.get("state") == "open" else "closed")
        return PullInfo(number=number, url=_str(data, "html_url"), state=state)

    @staticmethod
    def _url(data: Any) -> str | None:
        if isinstance(data, list):
            data = data[0] if data else None
        value = data.get("html_url") if isinstance(data, Mapping) else None
        return value if isinstance(value, str) else None

    async def branch_head(self, branch: str) -> str | None:
        answer = await self._request(
            "get_branch",
            "GET",
            f"{self._prefix}/git/ref/heads/{quote(branch, safe='/')}",
            quiet=(404,),
            branch=branch,
        )
        if answer.data is None:
            return None
        try:
            return _str(answer.data, "object", "sha")
        except ValueError as exc:
            raise self._malformed("get_branch", exc) from None

    async def _tree_sha(self, ref: str, folder: str) -> str | None:
        """The tree sha of `folder` at `ref`, from the contents listing of its parent; None when the
        folder does not exist there (or is not a directory)."""
        parent, _, name = folder.rpartition("/")
        url = f"{self._prefix}/contents/{quote(parent, safe='/')}" if parent else f"{self._prefix}/contents"
        answer = await self._request(
            "list_tree", "GET", url, params={"ref": ref}, quiet=(404,), path=parent or None
        )
        if answer.data is None:
            return None
        if not isinstance(answer.data, list):  # the parent is a file
            return None
        for entry in answer.data:
            if (
                isinstance(entry, Mapping)
                and entry.get("name") == name
                and entry.get("type") == "dir"
                and isinstance(entry.get("sha"), str)
                and entry["sha"]
            ):
                return str(entry["sha"])
        return None

    async def list_files(self, ref: str, under: str) -> FileList:
        """The files under `under` at `ref`: that directory's own tree, recursively (the whole
        repository only for the root)."""
        folder = under.strip("/")
        tree_ref = ref
        if folder:
            sha = await self._tree_sha(ref, folder)
            if sha is None:
                return FileList(())
            tree_ref = sha
        answer = await self._request(
            "list_tree",
            "GET",
            f"{self._prefix}/git/trees/{quote(tree_ref, safe='')}",
            params={"recursive": "1"},
            path=under or None,
        )
        data = answer.data if isinstance(answer.data, Mapping) else {}
        tree = data.get("tree")
        if not isinstance(tree, list):
            raise self._malformed("list_tree", ValueError("tree is missing"))
        prefix = folder + "/" if folder else ""
        paths: list[str] = []
        sizes: dict[str, int] = {}
        for entry in tree:
            if (
                isinstance(entry, Mapping)
                and entry.get("type") == "blob"
                and isinstance(entry.get("path"), str)
            ):
                item = prefix + str(entry["path"])
                paths.append(item)
                if isinstance(entry.get("size"), int):
                    sizes[item] = int(entry["size"])
        return FileList(tuple(paths), sizes, bool(data.get("truncated")))

    async def get_file(self, ref: str, path: str) -> RepoFile | None:
        answer = await self._request(
            "get_file",
            "GET",
            f"{self._prefix}/contents/{quote(path, safe='/')}",
            params={"ref": ref},
            quiet=(404,),
            path=path,
        )
        if answer.data is None:
            return None
        data = answer.data
        if not isinstance(data, Mapping) or data.get("type") != "file":
            raise FileProblem(f"{path} is not a file")
        if data.get("path") != path:
            # The contents API follows a symbolic link to a file and answers with the target.
            raise FileProblem(f"{path} is a symbolic link; map its target instead")
        if data.get("encoding") not in ("base64", None):
            raise FileProblem(f"{path} is too large for the contents API")
        try:
            version = _str(data, "sha")
        except ValueError as exc:
            raise self._malformed("get_file", exc) from None
        return RepoFile(path=path, text=_decode(data.get("content"), path), version=version)

    async def create_branch(self, branch: str, sha: str) -> bool:
        answer = await self._request(
            "create_branch",
            "POST",
            f"{self._prefix}/git/refs",
            body={"ref": f"refs/heads/{branch}", "sha": sha},
            ok=(201,),
            quiet=(422,),  # "Reference already exists"
            branch=branch,
        )
        return answer.status == 201

    async def commit_file(self, branch: str, file: RepoFile, text: str, message: str) -> None:
        await self._request(
            "commit_file",
            "PUT",
            f"{self._prefix}/contents/{quote(file.path, safe='/')}",
            body={"message": message, "content": _encode(text), "sha": file.version, "branch": branch},
            ok=(200, 201),
            branch=branch,
            path=file.path,
        )

    async def find_pull_request(self, branch: str) -> PullInfo | None:
        answer = await self._request(
            "find_pull_request",
            "GET",
            f"{self._prefix}/pulls",
            params={"head": f"{self.repo.owner}:{branch}", "state": "all", "per_page": "5"},
            branch=branch,
            pr_url=self._url,
        )
        if not isinstance(answer.data, list):
            raise self._malformed("find_pull_request", ValueError("not a list"))
        if not answer.data:
            return None
        try:
            return self._pull(answer.data[0])
        except ValueError as exc:
            raise self._malformed("find_pull_request", exc) from None

    async def open_pull_request(self, branch: str, base: str, title: str, body: str) -> PullInfo:
        answer = await self._request(
            "open_pull_request",
            "POST",
            f"{self._prefix}/pulls",
            body={"title": title, "head": branch, "base": base, "body": body, "draft": False},
            ok=(201,),
            branch=branch,
            pr_url=self._url,
        )
        try:
            return self._pull(answer.data)
        except ValueError as exc:
            raise self._malformed("open_pull_request", exc) from None

    async def get_pull_request(self, number: int) -> PullInfo:
        answer = await self._request(
            "get_pull_request", "GET", f"{self._prefix}/pulls/{number}", pr_url=self._url
        )
        try:
            return self._pull(answer.data)
        except ValueError as exc:
            raise self._malformed("get_pull_request", exc) from None


class GitLabHost(_HttpHost):
    provider = "gitlab"

    def _auth(self, token: str) -> dict[str, str]:
        return {"PRIVATE-TOKEN": token, "Accept": "application/json"}

    @property
    def _prefix(self) -> str:
        return f"/projects/{self.repo.project_id}"

    _STATES: Final = {"opened": "open", "merged": "merged", "closed": "closed", "locked": "closed"}

    def _pull(self, data: Any) -> PullInfo:
        number = data.get("iid") if isinstance(data, Mapping) else None
        if not isinstance(number, int) or isinstance(number, bool):
            raise ValueError("iid is missing")
        state = self._STATES.get(str(data.get("state")), "closed")
        return PullInfo(number=number, url=_str(data, "web_url"), state=state)

    @staticmethod
    def _url(data: Any) -> str | None:
        if isinstance(data, list):
            data = data[0] if data else None
        value = data.get("web_url") if isinstance(data, Mapping) else None
        return value if isinstance(value, str) else None

    async def branch_head(self, branch: str) -> str | None:
        answer = await self._request(
            "get_branch",
            "GET",
            f"{self._prefix}/repository/branches/{quote(branch, safe='')}",
            quiet=(404,),
            branch=branch,
        )
        if answer.data is None:
            return None
        try:
            return _str(answer.data, "commit", "id")
        except ValueError as exc:
            raise self._malformed("get_branch", exc) from None

    async def list_files(self, ref: str, under: str) -> FileList:
        paths: list[str] = []
        page = "1"
        for _ in range(MAX_TREE_PAGES):
            params = {"ref": ref, "recursive": "true", "per_page": "100", "page": page}
            if under.strip("/"):
                params["path"] = under.strip("/")
            answer = await self._request(
                "list_tree",
                "GET",
                f"{self._prefix}/repository/tree",
                params=params,
                quiet=(404,),
                path=under or None,
            )
            if answer.data is None:
                return FileList(())
            if not isinstance(answer.data, list):
                raise self._malformed("list_tree", ValueError("not a list"))
            for entry in answer.data:
                if (
                    isinstance(entry, Mapping)
                    and entry.get("type") == "blob"
                    and isinstance(entry.get("path"), str)
                ):
                    paths.append(str(entry["path"]))
            page = answer.headers.get("x-next-page", "").strip()
            if not page:
                return FileList(tuple(paths))
        return FileList(tuple(paths), truncated=True)

    async def get_file(self, ref: str, path: str) -> RepoFile | None:
        answer = await self._request(
            "get_file",
            "GET",
            f"{self._prefix}/repository/files/{quote(path, safe='')}",
            params={"ref": ref},
            quiet=(404,),
            path=path,
        )
        if answer.data is None:
            return None
        data = answer.data
        if not isinstance(data, Mapping) or data.get("encoding") not in ("base64", None):
            raise FileProblem(f"{path} is not a file the API returns as base64")
        try:
            version = _str(data, "last_commit_id")
        except ValueError as exc:
            raise self._malformed("get_file", exc) from None
        return RepoFile(path=path, text=_decode(data.get("content"), path), version=version)

    async def create_branch(self, branch: str, sha: str) -> bool:
        answer = await self._request(
            "create_branch",
            "POST",
            f"{self._prefix}/repository/branches",
            params={"branch": branch, "ref": sha},
            ok=(201,),
            quiet=(400, 409),  # "Branch already exists"
            branch=branch,
        )
        return answer.status == 201

    async def commit_file(self, branch: str, file: RepoFile, text: str, message: str) -> None:
        await self._request(
            "commit_file",
            "PUT",
            f"{self._prefix}/repository/files/{quote(file.path, safe='')}",
            body={
                "branch": branch,
                "content": _encode(text),
                "encoding": "base64",
                "commit_message": message,
                "last_commit_id": file.version,
            },
            ok=(200, 201),
            branch=branch,
            path=file.path,
        )

    async def find_pull_request(self, branch: str) -> PullInfo | None:
        answer = await self._request(
            "find_pull_request",
            "GET",
            f"{self._prefix}/merge_requests",
            params={"source_branch": branch, "state": "all"},
            branch=branch,
            pr_url=self._url,
        )
        if not isinstance(answer.data, list):
            raise self._malformed("find_pull_request", ValueError("not a list"))
        if not answer.data:
            return None
        try:
            return self._pull(answer.data[0])
        except ValueError as exc:
            raise self._malformed("find_pull_request", exc) from None

    async def open_pull_request(self, branch: str, base: str, title: str, body: str) -> PullInfo:
        answer = await self._request(
            "open_pull_request",
            "POST",
            f"{self._prefix}/merge_requests",
            body={
                "source_branch": branch,
                "target_branch": base,
                "title": title,
                "description": body,
                "remove_source_branch": False,
            },
            ok=(201,),
            branch=branch,
            pr_url=self._url,
        )
        try:
            return self._pull(answer.data)
        except ValueError as exc:
            raise self._malformed("open_pull_request", exc) from None

    async def get_pull_request(self, number: int) -> PullInfo:
        answer = await self._request(
            "get_pull_request", "GET", f"{self._prefix}/merge_requests/{number}", pr_url=self._url
        )
        try:
            return self._pull(answer.data)
        except ValueError as exc:
            raise self._malformed("get_pull_request", exc) from None


HostFactory = Callable[[RepoRef, Callable[[], str | None], CallSink], GitHost]


def make_host(
    repo: RepoRef,
    token: Callable[[], str | None],
    on_call: CallSink,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_seconds: float = TIMEOUT_SECONDS,
) -> GitHost:
    cls = GitHubHost if repo.provider == "github" else GitLabHost
    return cls(repo, token, on_call, transport=transport, timeout_seconds=timeout_seconds)
