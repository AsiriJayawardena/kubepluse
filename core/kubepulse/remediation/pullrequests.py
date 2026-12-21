"""Pull-request mode: a validated suggestion becomes a pull (merge) request (api.md "Pull requests").

`PullRequests.create` checks the mode, the configuration and the suggestion, claims the remediation
in the store (one pull request per remediation), maps the patch target to a file in the configured
repository, applies the patch to that file's document (`gitops.yamledit`), and through the Git
host creates the branch `kubepulse/fix-<remediation id>`, commits the one file and opens the
request. It never applies anything to a cluster (this module holds no cluster client), never
writes to the base branch and never merges.

- **Eligibility:** completed, `status: ok` with a patch, `validation.valid`, no unsafe flag (borderline
  included), a json-patch or strategic-merge patch, and no credential-looking value in the patch.
- **Audit:** every Git host request is written as the action `gitops.<call>` as soon as it
  finishes, before the next one; the request itself as `remediation.pull_request`. No token.
- **Redaction:** title, body and commit message pass the redaction layer (`gitops.text`).
- **Logs:** remediation ids, outcomes and exception classes only; never the token, file contents
  or response bodies.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx

from kubepulse.redaction import Redactor
from kubepulse.remediation.credentials import ApiKeyFile
from kubepulse.remediation.gitops.hosts import (
    MAX_FILE_BYTES,
    CallSink,
    FileProblem,
    GitHost,
    GitHostError,
    HostCall,
    RepoFile,
    make_host,
)
from kubepulse.remediation.gitops.jsonpatch import PatchError, resolve, strategic_ops
from kubepulse.remediation.gitops.mapping import Located, Location, describe, locate, target_key
from kubepulse.remediation.gitops.repo import GitopsConfigError, RepoRef, parse_repo
from kubepulse.remediation.gitops.text import pr_redactor, render
from kubepulse.remediation.gitops.yamledit import (
    Match,
    YamlEditError,
    apply_patch,
    find_documents,
    load_documents,
)
from kubepulse.remediation.jobs import JobRefused
from kubepulse.remediation.metrics import GIT_REQUESTS, PULL_REQUESTS
from kubepulse.service.settings import Settings
from kubepulse.snapshot.formats import utc_now
from kubepulse.snapshot.model import Snapshot
from kubepulse.store.repo import Store

log = logging.getLogger(__name__)

DEADLINE_SECONDS: Final = 120.0
CLAIM_STALE_SECONDS: Final = 300
CHECK_INTERVAL_SECONDS: Final = 60
MAX_SEARCH_FILES: Final = 100
BRANCH_PREFIX: Final = "kubepulse/fix-"
YAML_SUFFIXES: Final = (".yaml", ".yml")
FORMATS: Final = ("json-patch", "strategic-merge")
_DIGEST = re.compile(r"\bsha(?:256|512):[0-9a-f]{64,128}\b")


def _ts(seconds_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _undigest(value: Any) -> Any:
    """Image digests (`sha256:<hex>`) are content addresses, not credentials."""
    if isinstance(value, str):
        return _DIGEST.sub("sha256:digest", value)
    if isinstance(value, Mapping):
        return {k: _undigest(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_undigest(v) for v in value]
    return value


def carries_credential(body: Any) -> bool:
    """Whether a patch writes a value the `tokens` mask or the credentials-by-position rules would
    hide (data-formats §6): PR mode never commits one."""
    probe = _undigest(body)
    return bool(Redactor(["tokens"], enabled=True).value(probe) != probe)


def eligibility_problem(job: Mapping[str, Any]) -> str | None:
    """Why a remediation cannot become a pull request, or None (api.md "Pull requests")."""
    if job.get("state") != "completed":
        return f"the remediation job is {job.get('state')}, not completed"
    suggestion = job.get("suggestion")
    if not isinstance(suggestion, Mapping):
        return "the answer failed the schema step, so there is no suggestion"
    patch = suggestion.get("patch")
    if suggestion.get("status") != "ok" or not isinstance(patch, Mapping):
        return "the model answered insufficient_context, so there is no patch"
    validation = job.get("validation") or {}
    if not validation.get("valid"):
        failed = [str(s.get("name")) for s in validation.get("steps") or [] if s.get("status") == "fail"]
        return "validation did not pass" + (f" ({', '.join(failed)} failed)" if failed else "")
    unsafe = validation.get("unsafe") or []
    if unsafe:
        categories = sorted({str(f.get("category")) for f in unsafe if isinstance(f, Mapping)})
        return (
            f"the suggestion is flagged unsafe ({', '.join(categories)}); "
            "PR mode never opens a pull request for it"
        )
    if patch.get("format") not in FORMATS:
        return (
            "a manifest suggestion would replace the file's document with the cluster's view of the object; "
            "PR mode applies json-patch and strategic-merge patches"
        )
    if carries_credential(patch.get("body")):
        return "the patch writes a value that looks like a credential; PR mode never commits one"
    return None


class _Refusal(Exception):
    """A refusal after the claim: stored as a failed attempt, answered as a problem."""

    def __init__(self, status: int, kind: str, reason: str, notes: list[str] | None = None) -> None:
        super().__init__(reason)
        self.status, self.kind, self.reason, self.notes = status, kind, reason, list(notes or [])


class PullRequests:
    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        snapshot: Callable[[], Snapshot],
        publish: Callable[[str, Mapping[str, Any]], None],
        token: ApiKeyFile,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.settings = settings
        self.store = store
        self._snapshot = snapshot
        self._publish = publish
        self.token = token
        self._transport = transport  # tests: recorded Git host responses
        self._clock = clock
        self._checks: dict[str, asyncio.Lock] = {}

    def reconfigure(self, settings: Settings) -> None:
        """Runtime overrides (`remediation.mode`); `remediation.gitops.*` is never writable at run time."""
        self.settings = settings

    # ------------------------------------------------------------ helpers

    def _announce(self, job: Mapping[str, Any], pull_request: Mapping[str, Any] | None) -> None:
        validation = job.get("validation") or {}
        self._publish(
            "remediation.updated",
            {
                "id": job["id"],
                "finding_id": job["finding_id"],
                "state": job["state"],
                "valid": validation.get("valid") if job.get("state") == "completed" else None,
                "pull_request_state": (pull_request or {}).get("state"),
            },
        )

    def _repo(self) -> RepoRef:
        gitops = self.settings.remediation.gitops
        try:
            repo = parse_repo(gitops.provider, gitops.repo)
        except GitopsConfigError as exc:
            raise JobRefused(422, "gitops-not-configured", str(exc)) from None
        if not gitops.token_secret:
            raise JobRefused(422, "gitops-not-configured", "remediation.gitops.tokenSecret is empty")
        return repo

    async def _require_token(self) -> None:
        if not await asyncio.to_thread(self.token.present):
            raise JobRefused(
                422, "gitops-not-configured", "the Git token file is not mounted (see --gitops-token-file)"
            )

    def _sink(self, remediation_id: str, repo: RepoRef, actor: str, request_id: str | None) -> CallSink:
        async def on_call(call: HostCall) -> None:
            # Written before the host sends anything else (as provider calls are): a failure raises
            # and stops the host, so no unaudited request follows.
            GIT_REQUESTS.labels(provider=repo.provider, call=call.call, outcome=call.outcome).inc()
            await asyncio.to_thread(
                self.store.add_audit,
                actor=actor,
                action=f"gitops.{call.call}",
                target=f"Remediation/{remediation_id}",
                request_id=request_id,
                detail={
                    "remediation_id": remediation_id,
                    "provider": repo.provider,
                    "repo": repo.web_url,
                    "method": call.method,
                    "status": call.status,
                    "outcome": call.outcome,
                    "latency_ms": call.latency_ms,
                    "branch": call.branch,
                    "path": call.path,
                    "pr_url": call.pr_url,
                },
            )

        return on_call

    def _host(self, repo: RepoRef, sink: CallSink) -> GitHost:
        return make_host(repo, self.token.get, sink, transport=self._transport)

    async def _audit_request(
        self,
        remediation_id: str,
        actor: str,
        request_id: str | None,
        outcome: str,
        url: str | None,
        reason: str | None,
    ) -> None:
        PULL_REQUESTS.labels(result=outcome).inc()
        try:
            await asyncio.to_thread(
                self.store.add_audit,
                actor=actor,
                action="remediation.pull_request",
                target=f"Remediation/{remediation_id}",
                request_id=request_id,
                detail={"remediation_id": remediation_id, "outcome": outcome, "url": url, "reason": reason},
            )
        except Exception as exc:  # noqa: BLE001 - the Git host calls are already audited one by one
            log.error(
                "pull request %s: cannot write the audit action (%s)", remediation_id, exc.__class__.__name__
            )

    # ------------------------------------------------------------ POST

    async def _precheck(self, remediation_id: str) -> tuple[dict[str, Any], RepoRef]:
        """The refusals before the claim, in api.md order (after auth and the id format)."""
        cfg = self.settings.remediation
        if cfg.mode != "pull-request":
            raise JobRefused(
                422, "pull-request-disabled", "pull requests need remediation.mode: pull-request"
            )
        job = await asyncio.to_thread(self.store.get_remediation, remediation_id)
        if job is None:
            raise JobRefused(404, "not-found", "remediation not found")
        repo = self._repo()
        await self._require_token()
        problem = eligibility_problem(job)
        if problem is not None:
            raise JobRefused(422, "suggestion-not-eligible", problem, extra={"reason": problem})
        return job, repo

    async def create(
        self, remediation_id: str, *, actor: str, request_id: str | None
    ) -> tuple[dict[str, Any], int]:
        """Open the pull request: (the PullRequest, 201 created or 200 adopted). Raises JobRefused."""
        try:
            job, repo = await self._precheck(remediation_id)
        except JobRefused as exc:
            await self._audit_request(remediation_id, actor, request_id, "refused", None, exc.detail)
            raise
        return await self._claim_and_open(job, repo, actor=actor, request_id=request_id)

    async def _claim_and_open(
        self, job: dict[str, Any], repo: RepoRef, *, actor: str, request_id: str | None
    ) -> tuple[dict[str, Any], int]:
        cfg = self.settings.remediation
        remediation_id = str(job["id"])
        now = self._clock()
        record: dict[str, Any] = {
            "state": "creating",
            "provider": repo.provider,
            "repo": repo.web_url,
            "base_branch": cfg.gitops.base_branch,
            "branch": BRANCH_PREFIX + remediation_id,
            "path": None,
            "document": None,
            "mapping": None,
            "formatting": None,
            "number": None,
            "url": None,
            "title": None,
            "requested_by": actor,
            "created_at": now,
            "updated_at": now,
            "checked_at": None,
            "error": None,
            "check_error": None,
            "notes": [],
            "adopted": False,
        }
        outcome, current = await asyncio.to_thread(
            self.store.claim_pull_request, remediation_id, record, stale_before=_ts(CLAIM_STALE_SECONDS)
        )
        refusal: JobRefused | None = None
        if outcome == "missing":
            refusal = JobRefused(404, "not-found", "remediation not found")
        elif outcome == "exists":
            url = (current or {}).get("url")
            refusal = JobRefused(
                409, "pull-request-exists", "this remediation already has a pull request", extra={"url": url}
            )
        elif outcome == "in_progress":
            refusal = JobRefused(
                409, "pull-request-in-progress", "a pull request for this remediation is being opened"
            )
        if refusal is not None:
            await self._audit_request(remediation_id, actor, request_id, "refused", None, refusal.detail)
            raise refusal
        self._announce(job, record)
        log.info("pull request %s: opening", remediation_id)

        try:
            async with asyncio.timeout(DEADLINE_SECONDS):
                status = await self._open(job, record, repo, actor, request_id)
        except _Refusal as exc:
            await self._fail(job, record, exc.reason, exc.notes, actor, request_id, refused=True)
            raise JobRefused(
                exc.status, exc.kind, exc.reason, extra={"reason": exc.reason, "notes": exc.notes}
            ) from None
        except GitHostError as exc:
            await self._fail(job, record, exc.message, record.get("notes") or [], actor, request_id)
            headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
            if exc.unavailable or exc.kind == "no_token":
                raise JobRefused(503, "git-host-unavailable", exc.message, headers=headers) from None
            raise JobRefused(502, "git-host-error", exc.message) from None
        except TimeoutError:
            reason = f"the Git host did not finish within {DEADLINE_SECONDS:g}s"
            await self._fail(job, record, reason, record.get("notes") or [], actor, request_id)
            raise JobRefused(503, "git-host-unavailable", reason) from None
        except Exception as exc:  # noqa: BLE001 - stored and answered, never lost
            reason = f"internal error ({exc.__class__.__name__})"
            log.warning("pull request %s failed (%s)", remediation_id, exc.__class__.__name__)
            await self._fail(job, record, reason, record.get("notes") or [], actor, request_id)
            raise JobRefused(500, "internal-error", reason) from None
        result = "adopted" if record.get("adopted") else "created"
        await self._audit_request(remediation_id, actor, request_id, result, record.get("url"), None)
        log.info("pull request %s: %s", remediation_id, result)
        return record, status

    async def _fail(
        self,
        job: Mapping[str, Any],
        record: dict[str, Any],
        reason: str,
        notes: list[str],
        actor: str,
        request_id: str | None,
        *,
        refused: bool = False,
    ) -> None:
        record.update(state="failed", error=reason, notes=notes[:20], updated_at=self._clock())
        try:
            await asyncio.to_thread(self.store.set_pull_request, str(job["id"]), record)
        except Exception as exc:  # noqa: BLE001 - the stale claim expires on its own
            log.error("pull request %s: cannot store the failure (%s)", job["id"], exc.__class__.__name__)
        self._announce(job, record)
        log.warning("pull request %s: %s", job["id"], "refused" if refused else "failed")
        await self._audit_request(
            str(job["id"]), actor, request_id, "refused" if refused else "failed", None, reason
        )

    async def _open(
        self,
        job: Mapping[str, Any],
        record: dict[str, Any],
        repo: RepoRef,
        actor: str,
        request_id: str | None,
    ) -> int:
        cfg = self.settings.remediation
        suggestion = job["suggestion"]
        patch = suggestion["patch"]
        target = dict(patch.get("target") or {})
        finding = await asyncio.to_thread(self.store.get_finding, str(job["finding_id"]))
        snapshot = await asyncio.to_thread(self._snapshot)
        located = await asyncio.to_thread(locate, target, snapshot, cfg.gitops, repo)
        record["notes"] = list(located.notes)
        if not located.locations:
            raise _Refusal(
                422, "no-file-mapping", f"no repository location maps {describe(target)}", located.notes
            )

        branch = str(record["branch"])
        base = cfg.gitops.base_branch
        if branch == base:  # never the base branch; cannot happen with the fixed prefix
            raise _Refusal(422, "gitops-not-configured", "the base branch has the pull request's branch name")
        async with self._host(repo, self._sink(str(job["id"]), repo, actor, request_id)) as host:
            base_sha = await host.branch_head(base)
            if base_sha is None:
                raise GitHostError(
                    "not_found", f"get_branch: the base branch {base!r} does not exist", status=404
                )
            # An earlier attempt may have opened the request and stopped before storing it.
            existing = await host.find_pull_request(branch)
            if existing is not None:
                record.update(
                    state=existing.state,
                    number=existing.number,
                    url=existing.url,
                    adopted=True,
                    checked_at=self._clock(),
                    updated_at=self._clock(),
                )
                await self._store(job, record)
                return 200
            location, file, match, docs = await self._find(host, base_sha, located, target)
            record.update(
                path=file.path,
                document=match.document,
                mapping={"method": location.method, "detail": location.detail},
            )
            ops = self._operations(patch, docs, match)
            try:
                edited = await asyncio.to_thread(apply_patch, file.text, match, ops)
            except PatchError as exc:
                raise _Refusal(
                    422,
                    "patch-not-applicable",
                    f"the patch does not apply to {file.path}: {exc}",
                    located.notes,
                ) from None
            except YamlEditError as exc:
                raise _Refusal(422, "patch-not-applicable", f"{file.path}: {exc}", located.notes) from None
            nodes = snapshot.objects_of("Node")
            live = snapshot.get(target_key(target))
            redactor = pr_redactor(
                cfg.redaction.mask,
                [*nodes, *([live] if live else []), {"metadata": {"namespace": target.get("namespace")}}],
            )
            texts = render(
                remediation=job,
                finding=finding,
                target=target,
                path=file.path,
                mapping_detail=location.detail,
                formatting_kept=edited.kept_formatting,
                redactor=redactor,
            )
            record.update(formatting="kept" if edited.kept_formatting else "rewritten", title=texts.title)
            if await host.branch_head(branch) is not None or not await host.create_branch(branch, base_sha):
                raise _Refusal(
                    409,
                    "branch-exists",
                    f"the branch {branch} already exists without a pull request; delete it to retry",
                    located.notes,
                )
            await host.commit_file(branch, file, edited.text, texts.commit_message)
            opened = await host.open_pull_request(branch, base, texts.title, texts.body)
        now = self._clock()
        record.update(
            state=opened.state, number=opened.number, url=opened.url, checked_at=now, updated_at=now
        )
        await self._store(job, record)
        return 201

    async def _store(self, job: Mapping[str, Any], record: Mapping[str, Any]) -> None:
        await asyncio.to_thread(self.store.set_pull_request, str(job["id"]), record)
        self._announce(job, record)

    @staticmethod
    def _operations(patch: Mapping[str, Any], docs: list[Any], match: Match) -> list[dict[str, Any]]:
        body = patch.get("body")
        if patch.get("format") == "json-patch" and isinstance(body, list):
            return [dict(op) for op in body if isinstance(op, Mapping)]
        try:
            document = resolve(docs[match.document], list(match.prefix))
            ops = strategic_ops(document, body if isinstance(body, Mapping) else {})
        except PatchError as exc:
            raise _Refusal(422, "patch-not-applicable", f"the strategic-merge patch: {exc}") from None
        if not ops:
            raise _Refusal(422, "patch-not-applicable", "the file already has this change")
        return ops

    async def _find(
        self, host: GitHost, ref: str, located: Located, target: Mapping[str, Any]
    ) -> tuple[Location, RepoFile, Match, list[Any]]:
        """The one document that declares the target, trying each location in order."""
        for location in located.locations:
            if location.directory:
                listing = await host.list_files(ref, location.path)
                if listing.truncated:
                    located.note(f"{location.detail}: the Git host listed only part of the tree")
                candidates = [
                    p
                    for p in listing.paths
                    if p.lower().endswith(YAML_SUFFIXES) and listing.sizes.get(p, 0) <= MAX_FILE_BYTES
                ]
                if not candidates:
                    located.note(f"{location.detail}: no YAML files there")
                    continue
                if len(candidates) > MAX_SEARCH_FILES:
                    located.note(
                        f"{location.detail}: {len(candidates)} YAML files, more than "
                        f"{MAX_SEARCH_FILES}; add a pathMapping rule"
                    )
                    continue
            else:
                candidates = [location.path]
            hits: list[tuple[RepoFile, Match, list[Any]]] = []
            for path in candidates:
                try:
                    file = await host.get_file(ref, path)
                except FileProblem as exc:
                    located.note(str(exc))
                    continue
                if file is None:
                    located.note(f"{location.detail}: {path} does not exist on the base branch")
                    continue
                try:
                    docs = await asyncio.to_thread(load_documents, file.text)
                except YamlEditError:
                    located.note(f"{path} is not valid YAML")
                    continue
                hits.extend((file, match, docs) for match in find_documents(docs, target))
            if len(hits) == 1:
                file, match, docs = hits[0]
                return location, file, match, docs
            if len(hits) > 1:
                paths = sorted({hit[0].path for hit in hits})
                raise _Refusal(
                    422,
                    "no-file-mapping",
                    f"{len(hits)} documents declare {describe(target)} under {location.detail} "
                    f"({', '.join(paths[:5])}); ambiguous: add a pathMapping rule",
                    located.notes,
                )
            located.note(f"{location.detail}: no document declares {describe(target)}")
        raise _Refusal(
            422, "no-file-mapping", f"no file in the repository declares {describe(target)}", located.notes
        )

    # ------------------------------------------------------------ GET

    async def status(self, remediation_id: str, *, actor: str, request_id: str | None) -> dict[str, Any]:
        """The stored PullRequest, its state refreshed from the Git host when it is open and was
        checked more than a minute ago. Raises JobRefused (404)."""
        job = await asyncio.to_thread(self.store.get_remediation, remediation_id)
        if job is None:
            raise JobRefused(404, "not-found", "remediation not found")
        record = job.get("pull_request")
        if not record:
            raise JobRefused(404, "not-found", "this remediation has no pull request")
        if not self._due(record):
            return dict(record)
        lock = self._checks.setdefault(remediation_id, asyncio.Lock())
        async with lock:
            job = await asyncio.to_thread(self.store.get_remediation, remediation_id)
            record = dict((job or {}).get("pull_request") or record)
            if job is None or not self._due(record):
                return record
            record = await self._check(job, record, actor, request_id)
        self._checks.pop(remediation_id, None)
        return record

    @staticmethod
    def _due(record: Mapping[str, Any]) -> bool:
        return (
            record.get("state") == "open"
            and isinstance(record.get("number"), int)
            and str(record.get("checked_at") or "") < _ts(CHECK_INTERVAL_SECONDS)
        )

    async def _check(
        self, job: Mapping[str, Any], record: dict[str, Any], actor: str, request_id: str | None
    ) -> dict[str, Any]:
        now = self._clock()
        try:
            repo = self._repo()
            await self._require_token()
            async with self._host(repo, self._sink(str(job["id"]), repo, actor, request_id)) as host:
                info = await host.get_pull_request(int(record["number"]))
        except (JobRefused, GitHostError) as exc:
            record.update(
                check_error=getattr(exc, "message", None) or getattr(exc, "detail", "check failed"),
                checked_at=now,
            )
            await asyncio.to_thread(self.store.set_pull_request, str(job["id"]), record)
            return record
        changed = info.state != record.get("state")
        record.update(state=info.state, url=info.url, checked_at=now, check_error=None)
        if changed:
            record["updated_at"] = now
        await asyncio.to_thread(self.store.set_pull_request, str(job["id"]), record)
        if changed:
            self._announce(job, record)
        return record
