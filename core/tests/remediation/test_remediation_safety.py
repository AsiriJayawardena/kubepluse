"""Remediation safety guarantees that are about the code itself (ADR-0005; AGENTS.md rules 14 to 16).

- Nothing in the remediation, fixes or redaction code, or its API routes, can write to a cluster: they
  do not import a cluster client and contain no write verb aimed at the API server. The only outbound
  writes go to the LLM provider and, in pull-request mode, the configured Git host, which is never
  asked to merge, delete or force anything.
- Planning a fix and applying it stay apart (ADR-0011): `kubepulse.fixes` uses only the pure parts of
  `kubepulse.fixer`, and the fixer never imports the code that plans or asks a model. One file of
  `kubepulse.fixes`, the controller, talks to the API server, and only about its own RemediationFixes.
- The provider key is a runtime option read from a mounted file; a configured key that is not
  mounted refuses start-up, and the key never appears in the settings model.
"""

from __future__ import annotations

import ast
import io
import json
import logging
import re
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from kubepulse.cli import build_parser
from kubepulse.service import logs
from kubepulse.service.defaults import DEFAULT_GITOPS_TOKEN_FILE, DEFAULT_LLM_API_KEY_FILE
from kubepulse.service.serve import ServeArgs, ServeError, check_gitops, check_llm_api_key, serve
from kubepulse.service.settings import ConfigError, Settings, is_cluster_local, parse_settings

from conftest import PACKAGE_DIR

FIX_CONTROLLER = PACKAGE_DIR / "fixes" / "controller.py"
ADVISE_ONLY = [
    *sorted((PACKAGE_DIR / "remediation").rglob("*.py")),
    *sorted(p for p in (PACKAGE_DIR / "fixes").rglob("*.py") if p != FIX_CONTROLLER),
    *sorted((PACKAGE_DIR / "redaction").rglob("*.py")),
    PACKAGE_DIR / "api" / "routes" / "remediations.py",
    PACKAGE_DIR / "api" / "routes" / "analyses.py",
    PACKAGE_DIR / "api" / "routes" / "fixes.py",
    PACKAGE_DIR / "api" / "routes" / "audit.py",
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


GIT_HOST = PACKAGE_DIR / "remediation" / "gitops" / "hosts.py"
# Reads the API's field names and types from the client package's generated model classes, which hold
# no connection and no credentials (test_only_the_model_types_come_from_the_client_package).
API_TYPES = PACKAGE_DIR / "remediation" / "kinds.py"


@pytest.mark.parametrize("path", ADVISE_ONLY, ids=lambda p: p.name)
def test_advise_only_code_has_no_cluster_client(path: Path) -> None:
    used = imports(path) - ({"kubernetes.client"} if path == API_TYPES else set())
    assert not [m for m in used if any(m == c or m.startswith(c + ".") for c in CLUSTER_MODULES)]
    text = path.read_text(encoding="utf-8")
    assert ".kube." not in text
    assert "kube.request" not in text
    for verb in ('"PATCH"', '"DELETE"'):
        assert verb not in text
    if path != GIT_HOST:  # the Git host client PUTs one file to its own branch (below)
        assert '"PUT"' not in text


def test_the_fix_controller_touches_only_its_own_resources() -> None:
    """Core never changes what a fix is about. The controller may create, read, change and delete
    RemediationFixes in KubePulse's namespace and read the fixer's Lease. Everything else that it does with
    its client would fail here, and in a cluster at the chart's RBAC."""
    tree = ast.parse(FIX_CONTROLLER.read_text(encoding="utf-8"))
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    sent, others = [], []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Attribute) and ast.unparse(node) == "self._kube"):
            continue
        call = parents[parents[node]]
        if isinstance(call, ast.Call) and ast.unparse(call.func) == "self._kube.request":
            verb, path = call.args
            sent.append((ast.literal_eval(verb), ast.unparse(path)))
        else:
            others.append(ast.unparse(parents[node]))
    assert sorted(sent) == [
        ("DELETE", "self._path(name)"),
        ("GET", "self._path(name)"),
        ("PATCH", "self._path(name)"),
        ("POST", "self._path()"),
    ]
    assert sorted(others) == [
        "LeaseClient(self._kube, self._namespace, FIXER_LEASE)",
        "self._kube = kube",
    ]
    [path] = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_path"]
    assert [ast.unparse(line) for line in path.body] == [
        "return REMEDIATION_FIXES.path(namespace=self._namespace, name=name)"
    ]
    leases = [
        ast.unparse(parents[n])
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and ast.unparse(n.func) == "LeaseClient"
    ]
    assert leases == ["LeaseClient(self._kube, self._namespace, FIXER_LEASE).get"]


# The parts of the fixer that are pure functions: what a change is, whether it fits, what may be stored.
PURE_FIXER = {
    f"kubepulse.fixer.{name}"
    for name in ("allow", "change", "decide", "fields", "model", "privacy", "revision")
}


def test_the_plan_uses_only_the_pure_parts_of_the_fixer() -> None:
    pure = [PACKAGE_DIR / "fixer" / f"{name.rsplit('.', 1)[1]}.py" for name in PURE_FIXER]
    for path in [*sorted((PACKAGE_DIR / "fixes").rglob("*.py")), *sorted(pure)]:
        used = {m for m in imports(path) if m == "kubepulse.fixer" or m.startswith("kubepulse.fixer.")}
        assert used - {"kubepulse.fixer"} <= PURE_FIXER, path.name
    for path in pure:
        taken = [
            ast.unparse(node)
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(CLUSTER_MODULES)
        ]
        assert set(taken) <= {"from kubepulse.service.kube import KubeApiError"}, path.name  # only its type


def test_the_fixer_imports_nothing_that_plans_or_asks_a_model() -> None:
    asking = ("kubepulse.fixes", "kubepulse.remediation.provider", "kubepulse.remediation.openai_compatible")
    for path in sorted((PACKAGE_DIR / "fixer").rglob("*.py")):
        assert not [m for m in imports(path) if m.startswith(asking)], path.name


def test_only_the_model_types_come_from_the_client_package() -> None:
    """The one exception to the rule above: `kinds.py` imports `models` and looks classes up in it."""
    tree = ast.parse(API_TYPES.read_text(encoding="utf-8"))
    imported = [
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom) and "kubernetes" in ast.unparse(node)
    ]
    assert imported == ["from kubernetes.client import models"]
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    uses = [parents[n] for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "models"]
    assert [ast.unparse(use) for use in uses] == ["getattr(models, name, None)"]


def test_outbound_writes_go_only_to_the_provider_and_the_git_host() -> None:
    posts = sorted(p.name for p in ADVISE_ONLY if '"POST"' in p.read_text(encoding="utf-8"))
    assert posts == ["hosts.py", "openai_compatible.py"]
    assert [p.name for p in ADVISE_ONLY if '"PUT"' in p.read_text(encoding="utf-8")] == ["hosts.py"]
    text = (PACKAGE_DIR / "remediation" / "openai_compatible.py").read_text(encoding="utf-8")
    # One POST and one URL, the provider's. A route may change the address it connects to, but the Host
    # header, the TLS name and the certificate check stay that URL's (test_remediation_provider_route.py).
    assert (text.count('"POST"'), text.count("httpx.URL(")) == (1, 1)
    assert 'httpx.URL(f"{self.base_url}/chat/completions")' in text
    assert "follow_redirects=False" in text


def test_the_git_host_client_never_merges_deletes_or_leaves_its_host() -> None:
    """Pull-request mode (api.md "Pull requests"): a branch, one commit, a request; never a merge,
    a delete, a force push or another host. The behaviour is tested in test_pull_requests.py."""
    text = GIT_HOST.read_text(encoding="utf-8")
    assert "base_url=self.repo.api_base" in text
    assert "follow_redirects=False" in text
    assert "trust_env=False" in text
    assert not re.search(
        r"/merge[\"'/?]", text
    )  # GitHub /pulls/{n}/merge, GitLab /merge_requests/{iid}/merge
    for word in (
        "merge_when_pipeline_succeeds",
        "auto_merge",
        "automerge",
        '"force"',
        "force=",
        '"DELETE"',
        '"PATCH"',
    ):
        assert word not in text  # GitHub's ref update takes "force"; nothing here sends it
    prs = (PACKAGE_DIR / "remediation" / "pullrequests.py").read_text(encoding="utf-8")
    assert 'BRANCH_PREFIX: Final = "kubepulse/fix-"' in prs


def test_a_pull_request_mode_config_needs_its_repository_and_token(tmp_path: Path) -> None:
    token = tmp_path / "token"
    ok = {"repo": "https://github.com/acme/gitops", "tokenSecret": "kubepulse-git"}
    with pytest.raises(ServeError, match="--gitops-token-file") as info:
        check_gitops(settings(mode="pull-request", gitops=ok), token)
    assert str(tmp_path) not in str(info.value)
    token.write_text("ghp_not_a_real_token_000000000000", encoding="utf-8")
    check_gitops(settings(mode="pull-request", gitops=ok), token)
    for bad in (
        {**ok, "repo": ""},
        {**ok, "repo": "http://github.com/acme/gitops"},
        {**ok, "tokenSecret": ""},
        {**ok, "baseBranch": "../../pulls"},  # review 2026-12-22 nit 1
    ):
        with pytest.raises(ServeError, match="pull-request") as info:
            check_gitops(settings(mode="pull-request", gitops=bad), token)
        assert "http://github.com" not in str(info.value)
    check_gitops(
        settings(gitops={"repo": "", "tokenSecret": ""}), tmp_path / "missing"
    )  # advise: nothing needed
    args = build_parser().parse_args(["serve"])
    assert args.gitops_token_file == str(DEFAULT_GITOPS_TOKEN_FILE)
    assert DEFAULT_GITOPS_TOKEN_FILE.as_posix() == "/etc/kubepulse/gitops/token"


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


# ---------------------------------------------------------------- where keys and unmasked prompts go (9, 10)

CLUSTER_LOCAL = (
    "http://ollama.kubepulse-system.svc:11434/v1",
    "http://vllm.models.svc.cluster.local:8000/v1",
    "http://localhost:11434/v1",
    "http://10.96.12.4:8000/v1",
    "http://172.20.0.5/v1",
    "http://192.168.1.10/v1",
    "http://[fd00::1]:8000/v1",
)
NOT_LOCAL = (
    "http://api.example.com/v1",
    "http://ollama.svc.attacker.example/v1",
    "http://8.8.8.8/v1",
    "http://100.64.0.1/v1",
    "http://ollama/v1",
)


@pytest.mark.parametrize("url", CLUSTER_LOCAL)
def test_cluster_local_hosts(url: str) -> None:
    assert is_cluster_local(url)


@pytest.mark.parametrize("url", NOT_LOCAL)
def test_hosts_outside_the_cluster(url: str) -> None:
    assert not is_cluster_local(url)


@pytest.mark.parametrize("url", NOT_LOCAL)
def test_an_api_key_is_never_sent_over_plain_http_outside_the_cluster(url: str) -> None:
    with pytest.raises(ConfigError, match="apiKeySecret needs an https baseUrl") as info:
        settings(provider={"baseUrl": url, "apiKeySecret": "llm-key"})
    assert url not in str(info.value)  # configuration errors never echo the URL
    settings(provider={"baseUrl": url.replace("http://", "https://", 1), "apiKeySecret": "llm-key"})
    settings(provider={"baseUrl": url})  # no key: nothing to protect


@pytest.mark.parametrize("url", CLUSTER_LOCAL)
def test_an_api_key_may_use_http_inside_the_cluster(url: str) -> None:
    settings(provider={"baseUrl": url, "apiKeySecret": "llm-key"})


def test_redaction_can_be_switched_off_only_for_a_cluster_local_provider() -> None:
    with pytest.raises(ConfigError, match=r"redaction\.enabled: false is allowed only") as info:
        settings(provider={"baseUrl": "https://api.example.com/v1"}, redaction={"enabled": False})
    assert "example.com" not in str(info.value)
    local = settings(redaction={"enabled": False})  # the default in-cluster Ollama
    assert local.remediation.redaction.enabled is False


# ---------------------------------------------------------------- logs (finding 9, and logging never blocks)


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    quiet = {name: logging.getLogger(name).level for name in ("httpx", "httpcore", "uvicorn.access")}
    yield
    logs.shutdown()
    root.handlers[:] = handlers
    root.setLevel(level)
    for name, previous in quiet.items():
        logging.getLogger(name).setLevel(previous)


def test_http_client_loggers_never_log_the_provider_url(restore_logging: None) -> None:
    out = io.StringIO()
    logs.configure("info", stream=out)
    logging.getLogger("httpx").info("HTTP Request: POST https://llm.internal.example/v1/chat/completions")
    logging.getLogger("httpcore.connection").info("connect_tcp.started host='llm.internal.example'")
    logging.getLogger("kubepulse.test").warning("remediation %s failed (%s)", "s_1", "Timeout")
    logs.shutdown()
    text = out.getvalue()
    assert "llm.internal.example" not in text
    [line] = [json.loads(x) for x in text.splitlines()]
    assert line["msg"] == "remediation s_1 failed (Timeout)"


def test_logging_never_blocks_when_stderr_stalls(restore_logging: None) -> None:
    class Stalled(io.StringIO):
        stalled = True

        def write(self, text: str) -> int:
            if self.stalled:
                time.sleep(1.0)
            return super().write(text)

    stream = Stalled()
    logs.configure("info", stream=stream)
    log = logging.getLogger("kubepulse.test")
    started = time.monotonic()
    for number in range(50):
        log.warning("event %d", number)
    took = time.monotonic() - started
    stream.stalled = False  # let the writer drain at teardown
    assert took < 0.2


def test_a_refused_start_up_stops_the_log_writer(tmp_path: Path, restore_logging: None) -> None:
    with pytest.raises(ServeError):
        serve(ServeArgs(config=tmp_path / "missing.yaml", context="kind-kubepulse-default"))
    assert not [h for h in logging.getLogger().handlers if isinstance(h, logs.NonBlockingQueueHandler)]
    assert logs._listener is None


def test_queued_records_keep_the_exception_class_without_the_traceback(restore_logging: None) -> None:
    out = io.StringIO()
    logs.configure("info", stream=out)
    try:
        raise ValueError("secret-detail-in-message")
    except ValueError:
        logging.getLogger("kubepulse.test").exception("job failed")
    logs.shutdown()
    [line] = [json.loads(x) for x in out.getvalue().splitlines()]
    assert line["exc_type"] == "ValueError"
    assert "traceback" not in line
    assert "secret-detail-in-message" not in out.getvalue()
