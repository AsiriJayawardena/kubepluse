"""Static serving of the dashboard bundle and `kubepulse openapi` (docs/specs/api.md).

The app is built with a stub service: none of these requests reaches a handler that uses it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from kubepulse.api.app import OPENAPI_URL, create_app, openapi_document
from kubepulse.api.auth import Authenticator
from kubepulse.cli import main
from kubepulse.service.core import CoreService

INDEX = "<!doctype html><title>KubePulse</title><div id=root></div>"


def make_app(ui_dir: Path | None) -> TestClient:
    app = create_app(cast(CoreService, None), Authenticator("none"), manage_lifecycle=False, ui_dir=ui_dir)
    return TestClient(app)


@pytest.fixture
def ui_dir(tmp_path: Path) -> Path:
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(INDEX, encoding="utf-8")
    (root / "assets" / "index-abc123.js").write_text("console.log(1)", encoding="utf-8")
    (root / "robots.txt").write_text("User-agent: *\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    return root


def test_index_served_with_headers(ui_dir: Path) -> None:
    response = make_app(ui_dir).get("/")
    assert response.status_code == 200
    assert response.text == INDEX
    assert response.headers["cache-control"] == "no-cache"
    csp = response.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "script-src 'self'" in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"


def test_spa_fallback(ui_dir: Path) -> None:
    client = make_app(ui_dir)
    for path in ("/nodes/abc", "/findings/f_1", "/workloads/ns/Deployment/web", "/index.html"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.text == INDEX
        assert response.headers["cache-control"] == "no-cache"


def test_hashed_assets_are_immutable(ui_dir: Path) -> None:
    response = make_app(ui_dir).get("/assets/index-abc123.js")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_other_files_get_a_short_cache(ui_dir: Path) -> None:
    response = make_app(ui_dir).get("/robots.txt")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=3600"


def test_missing_asset_is_404_not_the_shell(ui_dir: Path) -> None:
    response = make_app(ui_dir).get("/assets/missing-1.js")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")


@pytest.mark.parametrize(
    "path", ["/api/v1/nope", "/api/", "/api/nope/deeper", "/healthz/x", "/readyz/x", "/metrics"]
)
def test_api_and_ops_paths_never_fall_through(ui_dir: Path, path: str) -> None:
    response = make_app(ui_dir).get(path)
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["status"] == 404
    assert INDEX not in response.text


def test_api_routes_unaffected(ui_dir: Path) -> None:
    client = make_app(ui_dir)
    assert client.get("/healthz").json() == {"status": "ok"}
    spec = client.get(OPENAPI_URL)
    assert spec.status_code == 200
    assert "/{path}" not in spec.json()["paths"]


def test_no_traversal(ui_dir: Path) -> None:
    client = make_app(ui_dir)
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt", "/..%2fsecret.txt"):
        response = client.get(path)
        assert "outside" not in response.text, path


def test_missing_directory_is_handled(tmp_path: Path) -> None:
    for missing in (tmp_path / "nope", None):
        client = make_app(missing)
        response = client.get("/")
        assert response.status_code == 404
        assert "pnpm build" in response.text
        assert client.get("/nodes/abc").status_code == 404
        assert client.get("/healthz").status_code == 200


def test_dir_without_index_is_treated_as_missing(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert make_app(empty).get("/").status_code == 404


def test_openapi_dump_equals_served_document(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "openapi.json"
    assert main(["openapi", "--out", str(out)]) == 0
    dumped = json.loads(out.read_text(encoding="utf-8"))
    served = make_app(None).get(OPENAPI_URL).json()
    assert dumped == served
    assert dumped == openapi_document()
    # Deterministic: sorted keys, stable text, and stdout matches the file.
    assert (
        out.read_text(encoding="utf-8")
        == json.dumps(dumped, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    )
    assert main(["openapi"]) == 0
    assert capsys.readouterr().out == out.read_text(encoding="utf-8")


def test_openapi_can_be_written_to_the_null_device(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`--out /dev/null` (and `nul` on Windows, which Git Bash passes for it) writes nothing anywhere:
    the atomic rename onto a device used to fail, and no `.tmp` file is left behind."""
    monkeypatch.chdir(tmp_path)
    for target in ("/dev/null", os.devnull):
        assert main(["openapi", "--out", target]) == 0, target
    assert list(tmp_path.iterdir()) == []
    regular = tmp_path / "doc.json"
    assert main(["openapi", "--out", str(regular)]) == 0
    assert json.loads(regular.read_text(encoding="utf-8")) == openapi_document()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["doc.json"]  # the temporary file was renamed
