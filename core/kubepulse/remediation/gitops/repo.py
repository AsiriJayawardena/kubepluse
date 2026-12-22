"""The configured repository (`remediation.gitops.repo`, config.md "Pull-request mode").

`parse_repo` accepts `https://github.com/<owner>/<repo>` (another host is GitHub Enterprise Server),
`https://<host>/<group>[/<subgroup>...]/<project>` for GitLab, or `<owner>/<repo>` on github.com or
gitlab.com. https only: no user-info, query or fragment, and no `.` or `..` path segment.
`check_branch` checks `baseBranch`. Error messages never echo the value (configuration errors
reach logs).

`same_repository` compares remote URLs the way GitOps tools write them (`https://`, `ssh://`,
`git@host:path`), by host and path, ignoring scheme, user, port, a `.git` suffix and case.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal
from urllib.parse import quote, urlsplit

Provider = Literal["github", "gitlab"]
_SEGMENT: Final = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_.-]*$")
_SCP: Final = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(?!//)(.+)$")  # git@github.com:org/repo.git
DEFAULT_HOSTS: Final = {"github": "github.com", "gitlab": "gitlab.com"}


class GitopsConfigError(ValueError):
    """`remediation.gitops` cannot be used; the message names the key, never its value."""


@dataclass(frozen=True)
class RepoRef:
    provider: Provider
    host: str  # host[:port], lower case
    path: str  # owner/repo, or group/subgroup/project
    web_url: str  # https://host/path
    api_base: str  # https://api.github.com, https://host/api/v3, https://host/api/v4

    @property
    def owner(self) -> str:
        return self.path.split("/", 1)[0]

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def project_id(self) -> str:
        """GitLab's URL-encoded project path (`group%2Fproject`)."""
        return quote(self.path, safe="")


def _clean_path(path: str) -> str:
    path = path.strip("/")
    if path.lower().endswith(".git"):
        path = path[: -len(".git")]
    return path


def parse_repo(provider: str, repo: str) -> RepoRef:
    if provider not in DEFAULT_HOSTS:
        raise GitopsConfigError("remediation.gitops.provider must be github or gitlab")
    value = repo.strip()
    if not value:
        raise GitopsConfigError("remediation.gitops.repo is empty")
    if "://" in value:
        parts = urlsplit(value)
        if parts.scheme.lower() != "https":
            raise GitopsConfigError("remediation.gitops.repo must be an https URL (or owner/repo)")
        if parts.username or parts.password or "@" in parts.netloc:
            raise GitopsConfigError("remediation.gitops.repo must not carry credentials")
        if parts.query or parts.fragment or not parts.hostname:
            raise GitopsConfigError("remediation.gitops.repo must be a repository URL without a query")
        host = parts.netloc.lower()
        path = _clean_path(parts.path)
    else:
        host = DEFAULT_HOSTS[provider]
        path = _clean_path(value)
    segments = path.split("/") if path else []
    if (
        len(segments) < 2
        or not all(_SEGMENT.match(s) for s in segments)
        or any(s in (".", "..") for s in segments)
    ):
        raise GitopsConfigError("remediation.gitops.repo must name a repository (owner/repo)")
    if provider == "github" and len(segments) != 2:
        raise GitopsConfigError("remediation.gitops.repo must be owner/repo for GitHub")
    if provider == "github":
        api = "https://api.github.com" if host == "github.com" else f"https://{host}/api/v3"
    else:
        api = f"https://{host}/api/v4"
    return RepoRef(
        provider=provider,  # type: ignore[arg-type]  # checked above
        host=host,
        path=path,
        web_url=f"https://{host}/{path}",
        api_base=api,
    )


_BRANCH_BAD: Final = re.compile(r"[\s~^:?*\[\\]|\.\.|//|@\{")


def check_branch(name: str) -> None:
    """`remediation.gitops.baseBranch` is a usable branch name (the chart's schema checks the same):
    no whitespace, `~ ^ : ? * [` or backslash, no `..`, `//` or `@{`, and no `.` or `..` component,
    since it goes into Git host API paths. The message never echoes the value."""
    if (
        not name
        or len(name) > 255
        or _BRANCH_BAD.search(name)
        or name.startswith("/")
        or name.endswith("/")
        or any(part in (".", "..") for part in name.split("/"))
    ):
        raise GitopsConfigError("remediation.gitops.baseBranch is not a usable branch name")


def remote_key(url: str) -> tuple[str, str] | None:
    """(host without port, path) of a Git remote URL, lower case; None when it is not one."""
    value = url.strip()
    if not value:
        return None
    if "://" in value:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        path = _clean_path(parts.path)
    else:
        scp = _SCP.match(value)
        if scp is None:
            return None
        host, path = scp.group(1).lower(), _clean_path(scp.group(2))
    if not host or not path:
        return None
    return host, path.lower()


def same_repository(url: str, repo: RepoRef) -> bool:
    key = remote_key(url)
    return key is not None and key == (repo.host.split(":", 1)[0], repo.path.lower())
