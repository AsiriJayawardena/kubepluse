"""Remediation safety guarantees that are about the code itself (ADR-0005; AGENTS.md rules 14 to 16).

- Nothing in the remediation or redaction code, or its API routes, can write to a cluster: they do
  not import a cluster client and contain no write verb aimed at the API server.
- The provider key is a runtime option read from a mounted file; a configured key that is not
  mounted refuses start-up, and the key never appears in the settings model.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from kubepulse.cli import build_parser
from kubepulse.service.defaults import DEFAULT_LLM_API_KEY_FILE
from kubepulse.service.serve import ServeError, check_llm_api_key
from kubepulse.service.settings import ConfigError, Settings, parse_settings

CORE = Path(__file__).resolve().parents[1] / "kubepulse"
ADVISE_ONLY = [
    *sorted((CORE / "remediation").rglob("*.py")),
    *sorted((CORE / "redaction").rglob("*.py")),
    CORE / "api" / "routes" / "remediations.py",
    CORE / "api" / "routes" / "audit.py",
]
CLUSTER_MODULES = (
    "kubernetes",
    "kubepulse.service.kube",
    "kubepulse.service.informer",
    "kubepulse.service.leader",
)


def imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


@pytest.mark.parametrize("path", ADVISE_ONLY, ids=lambda p: p.name)
def test_advise_only_code_has_no_cluster_client(path: Path) -> None:
    used = imports(path)
    assert not [m for m in used if any(m == c or m.startswith(c + ".") for c in CLUSTER_MODULES)]
    text = path.read_text(encoding="utf-8")
    assert ".kube." not in text
    assert "kube.request" not in text
    for verb in ('"PATCH"', '"PUT"', '"DELETE"'):
        assert verb not in text


def test_the_only_post_is_to_the_provider() -> None:
    hits = [p.name for p in ADVISE_ONLY if '"POST"' in p.read_text(encoding="utf-8")]
    assert hits == ["openai_compatible.py"]
    text = (CORE / "remediation" / "openai_compatible.py").read_text(encoding="utf-8")
    assert '"POST", f"{self.base_url}/chat/completions"' in text
    assert "follow_redirects=False" in text


# ---------------------------------------------------------------- runtime option and settings


def settings(**remediation: object) -> Settings:
    return parse_settings({"remediation": remediation})


def test_a_configured_key_must_be_mounted(tmp_path: Path) -> None:
    key_file = tmp_path / "apiKey"
    hosted = settings(provider={"baseUrl": "https://api.example.com/v1", "apiKeySecret": "llm-key"})
    with pytest.raises(ServeError, match="--llm-api-key-file") as info:
        check_llm_api_key(hosted, key_file)
    assert str(tmp_path) not in str(info.value)
    key_file.write_text("sk-not-a-real-key-000000000000", encoding="utf-8")
    check_llm_api_key(hosted, key_file)
    # Local endpoints need no key, and remediation off needs nothing.
    check_llm_api_key(settings(), tmp_path / "missing")
    check_llm_api_key(settings(mode="none", provider={"apiKeySecret": "llm-key"}), tmp_path / "missing")


def test_cli_flag_defaults_to_the_chart_mount() -> None:
    args = build_parser().parse_args(["serve"])
    assert args.llm_api_key_file == str(DEFAULT_LLM_API_KEY_FILE)
    assert DEFAULT_LLM_API_KEY_FILE.as_posix() == "/etc/kubepulse/llm/apiKey"
    custom = build_parser().parse_args(["serve", "--llm-api-key-file", "/tmp/k"])  # noqa: S108 - a path string
    assert custom.llm_api_key_file == "/tmp/k"  # noqa: S108


def test_provider_settings() -> None:
    s = settings(provider={"seed": 7, "temperature": 0.0})
    assert s.remediation.provider.seed == 7
    assert Settings().remediation.provider.seed is None
    assert Settings().remediation.provider.type == "openai-compatible"
    dumped = str(Settings().model_dump(by_alias=True)["remediation"]["provider"])
    assert "apiKeySecret" in dumped
    assert "apiKey'" not in dumped
    for bad in ({"type": "anthropic"}, {"baseUrl": "ftp://x"}, {"temperature": 5}, {"apiKey": "sk-x"}):
        with pytest.raises(ConfigError):
            settings(provider=bad)
