"""Build the bundled release-note index (`kubepulse relnotes build`).

Build time only: core never downloads anything. The tool reads `CHANGELOG-1.NN.md` for a range of
minors, either from a directory (`--from-dir`, `--cache-dir`) or from
`https://raw.githubusercontent.com/kubernetes/kubernetes/<ref>/CHANGELOG/` (the only host it talks to),
keeps the release-relevant passages (`parse.py`) and writes one gzip file of JSON lines:

- line 1, the header: `format`, `index_version`, `retrieved`, `source_url`, `commit` (null when not
  given: raw.githubusercontent.com does not reveal it), `minors`, `files` (per file: sha256 and
  bytes of what was read) and `passages`;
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


def _download(url: str) -> bytes | None:
    """The body, or None on 404 (a minor that has no changelog yet)."""
    if not url.startswith(RAW_BASE + "/"):
        raise BuildError("refusing to download from another host")
    request = urllib.request.Request(url, headers={"User-Agent": "kubepulse-relnotes-build"})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            body: bytes = response.read(MAX_DOWNLOAD_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise BuildError(f"{url}: HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BuildError(f"{url}: {type(exc).__name__}") from exc
    if len(body) > MAX_DOWNLOAD_BYTES:
        raise BuildError(f"{url}: larger than {MAX_DOWNLOAD_BYTES} bytes")
    return body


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
