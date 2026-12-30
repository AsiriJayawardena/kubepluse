"""`kubepulse serve`: build kubepulse-core from its config and run it (uvicorn on :8080, metrics on :8081).

Cluster access:
- out of cluster, `--context` is required: core never falls back to the kubeconfig's current
  context, so it cannot silently watch the wrong cluster;
- in a pod (service-account token mounted and `KUBERNETES_SERVICE_HOST` set), in-cluster config
  is used when no `--context` is given.

Process options that are not Helm values come from flags and the downward API (see
docs/specs/config.md, "Runtime options"): `--data-dir` (the PVC), `--kb`, `--token-file`,
`--llm-api-key-file`, `--gitops-token-file`, `--metrics-auth-dir`, `--namespace`/`POD_NAMESPACE`,
`POD_NAME`.
"""

from __future__ import annotations

import logging
import os
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.fixer.allow import NotAllowedError
from kubepulse.kb.loader import KBError, load_kb
from kubepulse.remediation.gitops.repo import GitopsConfigError, check_branch, parse_repo
from kubepulse.runtime.registry import DetectorConfigError
from kubepulse.service import logs
from kubepulse.service.core import CoreService, RuntimeOptions, default_identity
from kubepulse.service.defaults import (
    API_PORT,
    DEFAULT_DATA_DIR,
    DEFAULT_GITOPS_TOKEN_FILE,
    DEFAULT_KB_DIR,
    DEFAULT_LLM_API_KEY_FILE,
    DEFAULT_TOKEN_FILE,
    DEFAULT_UI_DIR,
    METRICS_PORT,
)
from kubepulse.service.kube import KubeClient, RestKubeClient, in_cluster
from kubepulse.service.metrics_auth import BasicAuthFiles, MetricsAuthError
from kubepulse.service.overrides import OverrideState
from kubepulse.service.settings import ConfigError, Settings, load_settings
from kubepulse.store.db import DB_FILE, sqlite_engine, upgrade
from kubepulse.store.repo import Store

log = logging.getLogger("kubepulse.serve")

ALL_INTERFACES: Final = "0.0.0.0"  # noqa: S104 - in a pod core must accept traffic from the Service


class ServeError(Exception):
    """Start-up refused; the message says why (exit code 2)."""


@dataclass
class ServeArgs:
    config: Path
    context: str | None = None
    kubeconfig: str | None = None
    namespace: str | None = None
    data_dir: Path = DEFAULT_DATA_DIR
    kb_dir: Path = DEFAULT_KB_DIR
    kb_schema: Path | None = None
    token_file: Path | None = None
    llm_api_key_file: Path = DEFAULT_LLM_API_KEY_FILE
    gitops_token_file: Path = DEFAULT_GITOPS_TOKEN_FILE
    metrics_auth_dir: Path | None = None
    ui_dir: Path | None = DEFAULT_UI_DIR
    host: str | None = None
    port: int = API_PORT
    metrics_port: int = METRICS_PORT
    leader_elect: bool = True
    log_level: str = "info"


def kube_client(args: ServeArgs) -> tuple[KubeClient, bool]:
    """(client, in_cluster). Raises ServeError when out of cluster without --context."""
    if args.context:
        try:
            return RestKubeClient.from_kubeconfig(args.context, args.kubeconfig), False
        except Exception as exc:  # noqa: BLE001 - the loader raises several types; report the class only
            raise ServeError(
                f"cannot load kube context {args.context!r} ({exc.__class__.__name__})"
            ) from None
    if in_cluster():
        return RestKubeClient.in_cluster(), True
    raise ServeError(
        "running outside a cluster: pass --context CONTEXT (the current context is never assumed)"
    )


def check_settings(settings: Settings) -> None:
    if settings.core.storage.type != "sqlite":
        raise ServeError("core.storage.type postgres is not available yet; use sqlite")
    if settings.intelligence.pre_change.kb.source != "bundled":
        raise ServeError(
            "intelligence.preChange.kb.source configMap and git are not available yet; use bundled"
        )


def check_llm_api_key(settings: Settings, key_file: Path) -> None:
    """A configured `apiKeySecret` must be mounted (config.md, "Runtime options"). The path is
    not echoed, like the token file's."""
    remediation = settings.remediation
    if remediation.mode != "none" and remediation.provider.api_key_secret and not key_file.is_file():
        raise ServeError(
            "remediation.provider.apiKeySecret is set but the API key file is not mounted "
            "(see --llm-api-key-file)"
        )


def check_gitops(settings: Settings, token_file: Path) -> None:
    """Pull-request mode in the file needs a usable repository and a mounted token (config.md,
    "Runtime options", `--gitops-token-file`). Neither the path nor a value is echoed."""
    remediation = settings.remediation
    if remediation.mode != "pull-request":
        return
    try:
        parse_repo(remediation.gitops.provider, remediation.gitops.repo)
        check_branch(remediation.gitops.base_branch)
    except GitopsConfigError as exc:
        raise ServeError(f"remediation.mode is pull-request but {exc}") from None
    if not remediation.gitops.token_secret:
        raise ServeError("remediation.mode is pull-request but remediation.gitops.tokenSecret is empty")
    if not token_file.is_file():
        raise ServeError(
            "remediation.mode is pull-request but the Git token file is not mounted (see --gitops-token-file)"
        )


def check_metrics_auth(directory: Path | None) -> None:
    """`--metrics-auth-dir`, when set, must hold non-empty `username` and `password` files
    (config.md, "Runtime options"). Neither the path nor a value is echoed."""
    if directory is None:
        return
    try:
        BasicAuthFiles(directory).check()
    except MetricsAuthError as exc:
        raise ServeError(str(exc)) from None


def build(args: ServeArgs) -> tuple[CoreService, Authenticator, bool]:
    try:
        settings = load_settings(args.config)
    except ConfigError as exc:
        raise ServeError(str(exc)) from None
    check_settings(settings)
    check_llm_api_key(settings, args.llm_api_key_file)
    check_gitops(settings, args.gitops_token_file)
    check_metrics_auth(args.metrics_auth_dir)

    namespace = args.namespace or os.environ.get("POD_NAMESPACE") or None
    if args.leader_elect and not namespace:
        raise ServeError("leader election needs core's namespace: set POD_NAMESPACE or pass --namespace")
    if settings.remediation.fix.enabled and not namespace:
        raise ServeError("approved fixes need core's namespace: set POD_NAMESPACE or pass --namespace")

    auth_mode = settings.dashboard.auth.mode
    token_file = args.token_file or (DEFAULT_TOKEN_FILE if auth_mode == "token" else None)
    if auth_mode == "token" and (token_file is None or not token_file.is_file()):
        raise ServeError("dashboard.auth.mode is token but the token file is not mounted (see --token-file)")

    kube, pod = kube_client(args)
    try:
        kb = load_kb(args.kb_dir, schema_path=args.kb_schema, check_fixtures=False)
    except KBError as exc:
        raise ServeError(str(exc)) from None
    if kb.problems:
        log.warning(
            "KB: %d entries have problems and are skipped", len({p.entry_id or p.path for p in kb.problems})
        )

    args.data_dir.mkdir(parents=True, exist_ok=True)
    engine = sqlite_engine(args.data_dir / DB_FILE)
    upgrade(engine)
    store = Store(engine)
    # Runtime overrides (config.md "Runtime overrides"): applied over the file before core is built,
    # so `restart` keys reach the detectors and the incident engine. One that fails is skipped and
    # reported; it never stops start-up. The checks above used the file's values on purpose.
    overrides = OverrideState(settings, store.settings_overrides())
    for key in overrides.started.rejected:
        log.warning("settings override %s is not applied (not writable, or invalid for this config)", key)
    if overrides.started.applied:
        log.info("settings: %d runtime overrides applied", len(overrides.started.applied))
    options = RuntimeOptions(
        data_dir=args.data_dir,
        namespace=namespace,
        identity=default_identity(os.environ.get("POD_NAME") or socket.gethostname()),
        context=args.context,
        leader_elect=args.leader_elect,
        llm_api_key_file=args.llm_api_key_file,
        gitops_token_file=args.gitops_token_file,
        metrics_auth_dir=args.metrics_auth_dir,
        pod_name=os.environ.get("POD_NAME") or None,
    )
    try:
        core = CoreService(overrides.settings, options, kube, store, kb, overrides=overrides)
    except DetectorConfigError as exc:
        raise ServeError(f"intelligence.runtime.detectors: {exc}") from None
    except NotAllowedError as exc:  # it speaks of the fixer's flags, which the chart writes from these values
        raise ServeError(f"remediation.fix.namespaces and objects: {exc}") from None
    return core, Authenticator(auth_mode, token_file), pod


def serve(args: ServeArgs) -> int:
    """Run until SIGTERM/SIGINT. Raises ServeError on a refused start-up."""
    import uvicorn
    from prometheus_client import start_http_server

    logs.configure(args.log_level)
    try:
        core, auth, pod = build(args)
        host = args.host or (ALL_INTERFACES if pod else "127.0.0.1")
        metrics_server, metrics_thread = start_http_server(args.metrics_port, addr=host)
        app = create_app(core, auth, ui_dir=args.ui_dir)
        config = uvicorn.Config(
            app,
            host=host,
            port=args.port,
            log_config=None,
            server_header=False,
            proxy_headers=False,
            timeout_graceful_shutdown=20,
        )
        log.info("kubepulse-core serving on %s:%d (metrics :%d)", host, args.port, args.metrics_port)
        try:
            uvicorn.Server(config).run()
        finally:
            metrics_server.shutdown()
            metrics_thread.join(timeout=2)
            core.store.close()
    finally:
        logs.shutdown()  # also on a refused start-up: flush, and stop the writer thread
    return 0
