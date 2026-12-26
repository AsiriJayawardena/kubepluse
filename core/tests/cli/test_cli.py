"""The `kubepulse` CLI: version, snapshot validate, and the not-yet-implemented stubs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kubepulse import __version__
from kubepulse.cli import main
from kubepulse.snapshot.writer import write_snapshot

from conftest import SCHEMA_PATH, TEST_KB, node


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


def _record_with_flag_files(flags: list[str]) -> dict[str, object]:
    return {
        "node": "cp-1",
        "source": "vm-ssh",
        "kubelet": {
            "flags": flags,
            "flag_files": [
                {
                    "file": "/var/lib/kubelet/kubeadm-flags.env",
                    "var": "KUBELET_KUBEADM_ARGS",
                    "flags": ["--v=2"],
                },
                {"file": "/etc/default/kubelet", "var": "KUBELET_EXTRA_ARGS", "flags": []},
            ],
        },
    }


def test_snapshot_validate_accepts_kubelet_flag_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_snapshot(tmp_path, [node("cp-1")], source="kubectl", nodefacts=[_record_with_flag_files(["--v=2"])])
    assert main(["snapshot", "validate", str(tmp_path)]) == 0
    assert "1 records" in capsys.readouterr().out


def test_snapshot_validate_rejects_flag_files_that_disagree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "meta.yaml").write_text('current_version: "1.23"\n', encoding="utf-8")
    record = json.dumps(_record_with_flag_files(["--v=3"]))
    (tmp_path / "nodefacts.yaml").write_text(f"- {record}\n", encoding="utf-8")
    assert main(["snapshot", "validate", str(tmp_path)]) == 2
    assert "kubelet.flag_files" in capsys.readouterr().err


def test_analyze_rejects_flag_files_that_disagree(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # data-formats §2: `analyze` refuses a snapshot whose flag_files do not concatenate to kubelet.flags.
    (tmp_path / "meta.yaml").write_text('current_version: "1.23"\n', encoding="utf-8")
    record = json.dumps(_record_with_flag_files(["--v=3"]))
    (tmp_path / "nodefacts.yaml").write_text(f"- {record}\n", encoding="utf-8")
    argv = ["analyze", "--snapshot", str(tmp_path), "--target", "1.24"]
    assert main([*argv, "--kb", str(TEST_KB), "--schema", str(SCHEMA_PATH)]) == 2
    assert "kubelet.flag_files" in capsys.readouterr().err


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


# ---------------------------------------------------------------- --out files (`cli._emit`)


def test_out_replaces_the_file_through_a_unique_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kubepulse import cli

    target = tmp_path / "report.md"
    target.write_text("old", encoding="utf-8")
    made: list[str] = []
    real = cli.tempfile.mkstemp

    def spy(**kwargs: str) -> tuple[int, str]:
        fd, name = real(**kwargs)  # type: ignore[call-overload]
        made.append(name)
        return fd, name

    monkeypatch.setattr(cli.tempfile, "mkstemp", spy)
    cli._emit("first\n", str(target))
    cli._emit("second\n", str(target))
    assert target.read_text(encoding="utf-8") == "second\n"
    assert len(set(made)) == 2  # never one fixed `<name>.tmp`
    assert all(Path(n).name.startswith("report.md.") and n.endswith(".tmp") for n in made)
    assert all(Path(n).parent == tmp_path for n in made)  # beside the target: the rename is atomic
    assert sorted(p.name for p in tmp_path.iterdir()) == ["report.md"]


def test_a_failed_out_write_removes_its_temp_file_and_keeps_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kubepulse import cli

    target = tmp_path / "findings.json"
    target.write_text("{}", encoding="utf-8")

    def refuse(self: Path, other: Path) -> Path:
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(PermissionError):
        cli._emit('{"findings": []}\n', str(target))
    assert target.read_text(encoding="utf-8") == "{}"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["findings.json"]
