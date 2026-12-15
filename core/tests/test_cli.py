"""The `kubepulse` CLI: version, snapshot validate, and the not-yet-implemented stubs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kubepulse import __version__
from kubepulse.cli import main
from kubepulse.snapshot.writer import write_snapshot

from conftest import node


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version"]) == 0
    out = capsys.readouterr().out
    assert f"kubepulse {__version__}" in out
    assert "kubepulse-snapshot/v1" in out


def test_snapshot_validate_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    meta = write_snapshot(tmp_path, [node("cp-1"), node("w-1")], source="kubectl", server_version="v1.23.17")
    assert main(["snapshot", "validate", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "snapshot OK" in out
    assert f"{meta['id']} (verified)" in out
    assert "minor 1.23" in out
    assert "2 nodes" in out


def test_snapshot_validate_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    meta = write_snapshot(tmp_path, [node("cp-1")], source="kubectl", server_version="v1.24.3")
    assert main(["snapshot", "validate", str(tmp_path), "--output", "json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["id"] == meta["id"]
    assert summary["id_verified"] is True
    assert summary["current_minor"] == "1.24"
    assert summary["kinds"] == {"/Node": 1}


def test_snapshot_validate_fixture(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "meta.yaml").write_text('current_version: "1.23"\ntarget_version: "1.24"\n', encoding="utf-8")
    assert main(["snapshot", "validate", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "(fixture)" in out
    assert "computed from fixture" in out
    assert "target:     1.24" in out


def test_snapshot_validate_rejects_tampering(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_snapshot(tmp_path, [node("cp-1")], source="kubectl")
    objects = tmp_path / "objects.jsonl"
    objects.write_bytes(objects.read_bytes().replace(b"cp-1", b"cp-2"))
    assert main(["snapshot", "validate", str(tmp_path)]) == 2
    assert "id mismatch" in capsys.readouterr().err


def test_snapshot_validate_rejects_unknown_major(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_snapshot(tmp_path, [node("cp-1")], source="kubectl")
    meta = json.loads((tmp_path / "meta.json").read_text(encoding="utf-8"))
    meta["format"] = "kubepulse-snapshot/v2"
    (tmp_path / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    assert main(["snapshot", "validate", str(tmp_path)]) == 2
    assert "unsupported format" in capsys.readouterr().err


def test_snapshot_validate_missing_dir(tmp_path: Path) -> None:
    assert main(["snapshot", "validate", str(tmp_path / "nope")]) == 2


def test_serve_missing_config_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # `serve` is implemented (Phase 2); without a readable config it stops before any cluster access.
    missing = tmp_path / "nope.yaml"
    argv = ["serve", "--context", "kind-kubepulse-default", "--config", str(missing)]
    assert main(argv) == 2
    assert "cannot read configuration" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "phase"),
    [
        (["remediate", "--finding", "f_1"], 3),
        (["remediate", "--help"], 3),
    ],
)
def test_stubs_exit_2_with_phase(argv: list[str], phase: int, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(argv) == 2
    assert f"not implemented until Phase {phase}" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["bogus"],
        ["version", "--extra"],
        ["snapshot"],
        ["snapshot", "validate"],
        ["analyze"],
        ["kb"],
        ["kb", "validate"],
        ["diff", "a"],
    ],
)
def test_usage_errors_exit_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(argv)
    assert excinfo.value.code == 2
