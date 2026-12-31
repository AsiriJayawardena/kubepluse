"""The chart's model server outside a cluster, for the questions that E3 asks offline.

The same image (by digest), the same flags and the same model file as in the chart
(charts/kubepulse/templates/localmodel.yaml); a test compares them. One flag is added: the server does not
keep the start of the last question, so the same question with the same seed gives the same words. The file's
sha256 is checked before every start. The server listens on this machine only and has no key.
"""

from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from experiments.common.manifest import sha256_file
from experiments.e3.session import RefusedError

NAME: Final = "kubepulse-e3-llm"
START_S: Final = 600  # the 7B file is 4.7 GB and is read into memory


def server_args(config: Mapping[str, Any], model: Mapping[str, Any]) -> list[str]:
    """What the image's entrypoint gets, as in the chart."""
    server = config["server"]
    return [
        *("--model", f"/models/{model['file']}", "--alias", model["name"]),
        *("--host", "0.0.0.0", "--port", "8080"),  # noqa: S104 - inside its container
        *("--ctx-size", str(server["context_size"]), "--parallel", str(server["parallel"])),
        *("--cache-ram", str(server["cache_ram_mib"]), "--load-mode", server["load_mode"]),
        *(() if server["prompt_cache"] else ("--no-cache-prompt",)),
    ]


def answers(base_url: str, timeout: float = 5) -> list[str] | None:
    """The names of the models that a server at `base_url` (…/v1) has, or None when it does not answer."""
    try:
        with urllib.request.urlopen(f"{base_url}/models", timeout=timeout) as reply:  # noqa: S310
            return [str(m.get("id")) for m in json.load(reply)["data"]]
    except (OSError, ValueError, KeyError, urllib.error.URLError):
        return None


def loaded(base_url: str) -> bool:
    """llama-server answers 503 on /health until the model is in memory."""
    try:
        with urllib.request.urlopen(f"{base_url.removesuffix('/v1')}/health", timeout=5) as reply:  # noqa: S310
            return bool(reply.status == 200)
    except (OSError, urllib.error.URLError):
        return False


class ModelServer:
    """Starts and stops the container. `cpus` is a Docker cpuset, such as 0-7."""

    def __init__(self, config: Mapping[str, Any], models: Path, *, cpus: str = "", port: int = 18095) -> None:
        self.config, self.models, self.cpus, self.port = config, models.resolve(), cpus, port
        self.base_url = f"http://127.0.0.1:{port}/v1"
        self.running: str | None = None  # the key of the model
        self._checked: set[str] = set()

    def check(self, key: str) -> None:
        """The model file is there and has the sha256 of the plan."""
        model = self.config["models"][key]
        path = self.models / model["file"]
        if model["file"] in self._checked:
            return
        if not path.is_file():
            raise RefusedError(
                f"{path} is missing: download it from {model['repository']}@{model['revision']}"
            )
        if (found := sha256_file(path)) != model["sha256"]:
            raise RefusedError(f"{path} has sha256 {found}, the plan has {model['sha256']}")
        self._checked.add(model["file"])

    def command(self, key: str) -> list[str]:
        model = self.config["models"][key]
        run = f"docker run -d --name {NAME} --user 65532:65532 --read-only --tmpfs /tmp --cap-drop ALL"
        return [
            *run.split(),
            *("-e", "HOME=/tmp", "-p", f"127.0.0.1:{self.port}:8080"),
            *(("--cpuset-cpus", self.cpus) if self.cpus else ()),
            *("-v", f"{self.models}:/models:ro", self.config["server"]["image"]),
            *server_args(self.config, model),
        ]

    def start(self, key: str) -> None:
        """A fresh server with this model. An older one of ours is replaced."""
        self.check(key)
        self.stop()
        done = subprocess.run(  # noqa: S603 - our own command
            self.command(key), capture_output=True, text=True, check=False
        )
        if done.returncode != 0:
            raise RefusedError(f"the model server does not start: {done.stderr.strip()[:300]}")
        self.running = key
        until = time.monotonic() + START_S
        wanted = [self.config["models"][key]["name"]]
        while not loaded(self.base_url) or answers(self.base_url) != wanted:
            if time.monotonic() > until:
                raise RefusedError(f"the model server does not answer after {START_S} s (docker logs {NAME})")
            time.sleep(2)

    def stop(self) -> None:
        subprocess.run(["docker", "rm", "-f", NAME], capture_output=True, check=False)  # noqa: S603, S607
        self.running = None
