"""Pinned foundation-model weights and the fetch helper (`kubepulse models fetch`).

The `chronos` and `toto` detectors load their weights from `modelPath`, a local directory; nothing is
downloaded at import or start-up. `fetch` downloads one pinned revision from Hugging Face into a
directory, checks every file's size and sha256 while it streams, and writes `kubepulse-model.json`
(the pin) beside the files, so a detector can report which revision it runs. Sources, licences and
sizes: docs/research/foundation-forecasters.md.

The model files are written as `<file>.part` and renamed only when their hash matches, so an
interrupted fetch never leaves a file that looks complete. Files already present with the right
hash are kept.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import httpx

HUB: Final = "https://huggingface.co"
PIN_FILE: Final = "kubepulse-model.json"
PIN_FORMAT: Final = "kubepulse-model-pin/v1"
CHUNK: Final = 1 << 20


@dataclass(frozen=True)
class PinnedFile:
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ModelPin:
    """One model at one revision. `family` is the detector that loads it."""

    name: str
    family: str  # chronos | toto
    repo: str
    revision: str
    licence: str
    parameters: int
    files: tuple[PinnedFile, ...]

    def url(self, file: PinnedFile) -> str:
        return f"{HUB}/{self.repo}/resolve/{self.revision}/{file.name}"

    def to_dict(self) -> dict[str, object]:
        return {
            "format": PIN_FORMAT,
            "name": self.name,
            "family": self.family,
            "repo": self.repo,
            "revision": self.revision,
            "licence": self.licence,
            "parameters": self.parameters,
            "files": [{"name": f.name, "size": f.size, "sha256": f.sha256} for f in self.files],
        }


# Revisions, sizes and hashes from the Hugging Face API (`/api/models/<repo>?blobs=true`; the
# safetensors hashes are the LFS sha256 it reports) and, for config.json, hashed after download,
# 2026-12-18. Parameter counts are the API's safetensors totals.
PINS: Final[Mapping[str, ModelPin]] = {
    pin.name: pin
    for pin in (
        ModelPin(
            name="chronos-bolt-tiny",
            family="chronos",
            repo="amazon/chronos-bolt-tiny",
            revision="b2a474ce261ca45f27a2113e01fc731cf34f9095",
            licence="Apache-2.0",
            parameters=8_652_672,
            files=(
                PinnedFile(
                    "config.json", 1120, "278f0086733031635fb1c861cb01c1bad6477420c7fcb19381a2993e335785e0"
                ),
                PinnedFile(
                    "model.safetensors",
                    34_622_352,
                    "75068728d376d2bec670379eeef4bfb4d24c0cfe24d957451f8d19b447030a32",
                ),
            ),
        ),
        ModelPin(
            name="chronos-bolt-small",
            family="chronos",
            repo="amazon/chronos-bolt-small",
            revision="a910a04544e1ca518777f0ebc30f0ca2a0ea08bb",
            licence="Apache-2.0",
            parameters=47_718_016,
            files=(
                PinnedFile(
                    "config.json", 1121, "9ca0ebbe049ccebacb0546361e8aa728f0cf104cd18d1838d78d296aa317bd21"
                ),
                PinnedFile(
                    "model.safetensors",
                    190_888_824,
                    "06a6a19bbe74bc10a9cd193bd4bf2bf638ae07f7e0d51653ae7ab8ea968a21dd",
                ),
            ),
        ),
        ModelPin(
            name="toto-open-base-1.0",
            family="toto",
            repo="Datadog/Toto-Open-Base-1.0",
            revision="0411ceb27bdf7fc3e4892e99edc8ad08192dc3c5",
            licence="Apache-2.0",
            parameters=151_306_080,
            files=(
                PinnedFile(
                    "config.json", 582, "e381ed28a05898bf2ea3386adb839f9f2742d66d97825db492b6658d4af1f778"
                ),
                PinnedFile(
                    "model.safetensors",
                    605_239_264,
                    "69b67e60decc90baf741729abcf1fe8fe0881e3e3337176042053c28a122fa4c",
                ),
            ),
        ),
    )
}


class FetchError(RuntimeError):
    """A download failed or a file did not match its pin (the message names the file, not a URL
    with credentials: none are ever sent)."""


Progress = Callable[[str, int, int], None]  # (file name, bytes so far, total bytes)


def _matches(path: Path, file: PinnedFile) -> bool:
    if not path.is_file() or path.stat().st_size != file.size:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest() == file.sha256


def fetch(
    name: str,
    dest: Path,
    *,
    client: httpx.Client | None = None,
    progress: Progress | None = None,
    timeout_seconds: float = 60.0,
) -> Path:
    """Download pin `name` into `dest` (created). Returns `dest`. Raises FetchError or KeyError."""
    pin = PINS[name]
    dest.mkdir(parents=True, exist_ok=True)
    own = client is None
    http = client or httpx.Client(follow_redirects=True, timeout=timeout_seconds, trust_env=False)
    try:
        for file in pin.files:
            target = dest / file.name
            if _matches(target, file):
                continue
            partial = target.with_name(target.name + ".part")
            digest = hashlib.sha256()
            size = 0
            try:
                with http.stream("GET", pin.url(file)) as response:
                    if response.status_code != 200:
                        raise FetchError(f"{name}: {file.name} answered HTTP {response.status_code}")
                    with partial.open("wb") as handle:
                        for chunk in response.iter_bytes(CHUNK):
                            size += len(chunk)
                            if size > file.size:
                                raise FetchError(f"{name}: {file.name} is larger than pinned")
                            digest.update(chunk)
                            handle.write(chunk)
                            if progress is not None:
                                progress(file.name, size, file.size)
            except httpx.HTTPError as exc:
                partial.unlink(missing_ok=True)
                raise FetchError(f"{name}: {file.name} download failed ({exc.__class__.__name__})") from None
            except FetchError:
                partial.unlink(missing_ok=True)
                raise
            if size != file.size or digest.hexdigest() != file.sha256:
                partial.unlink(missing_ok=True)
                raise FetchError(f"{name}: {file.name} does not match its pinned size and sha256")
            partial.replace(target)
    finally:
        if own:
            http.close()
    (dest / PIN_FILE).write_text(json.dumps(pin.to_dict(), indent=1) + "\n", encoding="utf-8")
    return dest


def read_pin(model_path: Path) -> dict[str, object] | None:
    """The pin `fetch` wrote into `model_path`, or None (weights placed by hand)."""
    try:
        document = json.loads((model_path / PIN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) and document.get("format") == PIN_FORMAT else None


def missing_files(model_path: Path) -> list[str]:
    """The weight files a forecaster needs that `model_path` lacks (`config.json`, `model.safetensors`)."""
    return [n for n in ("config.json", "model.safetensors") if not (model_path / n).is_file()]
