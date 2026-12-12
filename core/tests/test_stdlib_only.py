"""The modules that testbed/snapshot.py imports must work without third-party packages."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]

STDLIB_MODULES = (
    "kubepulse",
    "kubepulse.snapshot",
    "kubepulse.snapshot.formats",
    "kubepulse.snapshot.reduce",
    "kubepulse.snapshot.nodefacts",
    "kubepulse.snapshot.writer",
    "kubepulse.snapshot.model",
    "kubepulse.snapshot.reader",
    "kubepulse.snapshot.diff",
)

PROBE = textwrap.dedent(
    """
    import importlib, sys

    class Block:
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in {"yaml", "_yaml"}:
                raise ImportError("third-party import blocked: " + name)
            return None

    sys.meta_path.insert(0, Block())
    sys.path.insert(0, sys.argv[1])
    for module in sys.argv[2:]:
        importlib.import_module(module)
    from kubepulse.snapshot.reader import load_snapshot
    from kubepulse.snapshot.writer import write_snapshot
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        namespace = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "x"}}
        write_snapshot(tmp, [namespace], source="kubectl")
        assert load_snapshot(tmp).objects[0]["metadata"]["name"] == "x"
    print("ok")
    """
)


def test_snapshot_modules_import_and_run_without_pyyaml() -> None:
    result = subprocess.run(  # noqa: S603 - fixed argv, current interpreter
        [sys.executable, "-I", "-c", PROBE, str(CORE), *STDLIB_MODULES],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
