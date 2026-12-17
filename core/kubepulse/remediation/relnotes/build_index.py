"""Build the bundled release-note index (`kubepulse relnotes build`).

Build time only: core never downloads anything. The tool reads `CHANGELOG-1.NN.md` for a range of
minors, either from a directory (`--from-dir`, `--cache-dir`) or from
`https://raw.githubusercontent.com/kubernetes/kubernetes/<sha>/CHANGELOG/` (the only host it talks to,
no redirects followed; `<sha>` is `--commit` or the commit `--ref` resolves to through `git ls-remote`,
so the cited `blob/<sha>` URLs never move), keeps the release-relevant passages (`parse.py`) and
writes one gzip file of JSON lines:

- line 1, the header: `format`, `index_version`, `retrieved`, `source_url`, `commit` (always set by
  a download build; null only for a `--from-dir` build without `--commit`), `minors`, `files` (per
  file: sha256 and bytes of what was read) and `passages`;
- then one passage per line (`passage_line`), ordered by release.

The output is deterministic: gzip carries no timestamp or name, lines have sorted keys, and
`index_version` is `rn-` plus 12 hex digits of the sha256 of the passage lines. `retrieved` is the
`--retrieved` date, else `SOURCE_DATE_EPOCH`, else today (UTC).
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from kubepulse.remediation.relnotes.parse import Passage, iter_minors, minor_key, parse_changelog
from kubepulse.remediation.relnotes.search import FORMAT, passage_line

RAW_BASE: Final = "https://raw.githubusercontent.com/kubernetes/kubernetes"
GITHUB_BLOB: Final = "https://github.com/kubernetes/kubernetes/blob"
MAX_DOWNLOAD_BYTES: Final = 32 * 1024 * 1024
TIMEOUT_SECONDS: Final = 60
_REF = re.compile(r"^[0-9A-Za-z._/-]{1,100}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")


class BuildError(Exception):
    pass


def changelog_name(minor: str) -> str:
    return f"CHANGELOG-{minor}.md"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect, so the one allowed host is the only host contacted."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None  # the 3xx then surfaces as an HTTPError


_OPENER: Final = urllib.request.build_opener(_NoRedirect)


def resolve_commit(ref: str = "master") -> str:
    """The commit `ref` of kubernetes/kubernetes points to now (`git ls-remote`), as 40 hex digits."""
    if not _REF.match(ref) or ref.startswith("-"):
        raise BuildError(f"invalid git ref {ref!r}")
    refs = [ref] if ref.startswith("refs/") else [f"refs/heads/{ref}", f"refs/tags/{ref}"]
    try:
        done = subprocess.run(  # noqa: S603
            ["git", "ls-remote", "https://github.com/kubernetes/kubernetes", *refs],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise BuildError(f"cannot resolve {ref!r}: {type(exc).__name__}") from exc
    if done.returncode != 0:
        raise BuildError(f"cannot resolve {ref!r}: git ls-remote failed")
    for line in done.stdout.splitlines():
        sha = line.split("\t", 1)[0].strip()
        if _COMMIT.match(sha):
            return sha
    raise BuildError(f"cannot resolve {ref!r}: no such ref")


def _fetch(url: str) -> bytes | None:
    """GET without following redirects. The body, or None on 404."""
    request = urllib.request.Request(url, headers={"User-Agent": "kubepulse-relnotes-build"})  # noqa: S310
    try:
        with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
            body: bytes = response.read(MAX_DOWNLOAD_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        if 300 <= exc.code < 400:
            raise BuildError(f"{url}: redirect refused (HTTP {exc.code})") from exc
        raise BuildError(f"{url}: HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BuildError(f"{url}: {type(exc).__name__}") from exc
    if len(body) > MAX_DOWNLOAD_BYTES:
        raise BuildError(f"{url}: larger than {MAX_DOWNLOAD_BYTES} bytes")
    return body


def _download(url: str) -> bytes | None:
    """The body, or None on 404 (a minor that has no changelog yet). One host, no redirects."""
    if not url.startswith(RAW_BASE + "/"):
        raise BuildError("refusing to download from another host")
    return _fetch(url)


def fetch_changelogs(
    first: str, last: str, *, ref: str, from_dir: Path | None, cache_dir: Path | None
) -> dict[str, bytes | None]:
    """`{minor: bytes}` for each minor in the range; None for a minor with no file."""
    if not _REF.match(ref):
        raise BuildError(f"invalid git ref {ref!r}")
    out: dict[str, bytes | None] = {}
    for minor in iter_minors(first, last):
        name = changelog_name(minor)
        if from_dir is not None:
            path = from_dir / name
            out[minor] = path.read_bytes() if path.is_file() else None
            continue
        cached = cache_dir / name if cache_dir is not None else None
        if cached is not None and cached.is_file():
            out[minor] = cached.read_bytes()
            continue
        body = _download(f"{RAW_BASE}/{ref}/CHANGELOG/{name}")
        out[minor] = body
        if body is not None and cached is not None:
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(body)
    return out


def _retrieved(value: str | None) -> str:
    if value:
        try:
            return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError as exc:
            raise BuildError("--retrieved must be YYYY-MM-DD") from exc
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    moment = datetime.fromtimestamp(int(epoch), UTC) if epoch and epoch.isdigit() else datetime.now(UTC)
    return moment.strftime("%Y-%m-%d")


def build_index(
    files: Mapping[str, bytes | None],
    *,
    ref: str = "master",
    commit: str | None = None,
    retrieved: str | None = None,
) -> tuple[dict[str, Any], list[Passage]]:
    """The header and passages for the given files (`{minor: bytes | None}`)."""
    if commit is not None and not _COMMIT.match(commit):
        raise BuildError("--commit must be a 40-digit lowercase hex SHA")
    passages: list[Passage] = []
    meta: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for minor in sorted(files, key=minor_key):
        body = files[minor]
        if body is None:
            missing.append(minor)
            continue
        meta[minor] = {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}
        passages.extend(parse_changelog(body.decode("utf-8")))
    if not passages:
        raise BuildError("no passages: no changelog was read, or none held release notes")
    digest = hashlib.sha256("\n".join(passage_line(p) for p in passages).encode("utf-8")).hexdigest()
    header: dict[str, Any] = {
        "format": FORMAT,
        "index_version": f"rn-{digest[:12]}",
        "retrieved": _retrieved(retrieved),
        "source_url": f"{GITHUB_BLOB}/{commit or ref}/CHANGELOG",
        "commit": commit,
        "ref": ref,
        "minors": sorted(meta, key=minor_key),
        "missing": missing,
        "files": meta,
        "passages": len(passages),
    }
    return header, passages


def index_bytes(header: Mapping[str, Any], passages: list[Passage]) -> bytes:
    """The gzip file: deterministic (no mtime, no name), best compression."""
    text = "\n".join(
        [json.dumps(dict(header), sort_keys=True, separators=(",", ":")), *map(passage_line, passages)]
    )
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=9, mtime=0, filename="") as handle:
        handle.write((text + "\n").encode("utf-8"))
    return raw.getvalue()


def write_index(path: Path, header: Mapping[str, Any], passages: list[Passage]) -> int:
    """Write atomically; returns the size in bytes."""
    data = index_bytes(header, passages)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    return len(data)
