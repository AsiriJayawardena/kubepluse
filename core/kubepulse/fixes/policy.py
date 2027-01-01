"""What the operator allows, for the planner, and the `FixPolicy` of the dashboard (api.md, "Fixes"). Pure."""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Protocol
from urllib.parse import urlsplit

from kubepulse.fixer.allow import AllowList
from kubepulse.fixes.choose import ChooseConfig
from kubepulse.fixes.follow import Paused
from kubepulse.fixes.model import ACTIONS, Policy
from kubepulse.service.address import service_of
from kubepulse.service.settings import RemediationConfig, Settings
from kubepulse.store.fixes import Pause

READY_S: Final = 30.0  # the fixer renews its Lease every few seconds


class Objects(Protocol):
    """The part of the cluster cache that `same_node` reads."""

    def get(self, name: str, key: str) -> dict[str, Any] | None: ...
    def list_objects(self, name: str) -> list[dict[str, Any]]: ...


def operator_policy(config: RemediationConfig, own_namespace: str) -> Policy:
    """`remediation.fix` as the planner needs it. NotAllowedError when the fixer would not start with this
    list either."""
    fix = config.fix
    allowed = AllowList.from_flags(
        fix.namespaces, map(str, fix.objects), own_namespace=own_namespace, max_per_hour=fix.max_per_hour
    )
    return Policy(allowed, frozenset(fix.actions or ACTIONS), config.mode == "pull-request")


def asks_model(config: RemediationConfig) -> bool:
    return config.fix.model and config.mode != "none"


def why_no_model(config: RemediationConfig) -> str:
    """`choice.error` when no model is asked."""
    if config.mode == "none":
        return "off: remediation.mode is none"
    if not config.fix.model:
        return "off: remediation.fix.model is false"
    return "off: the request asked for the fixed order"


def choose_config(settings: Settings) -> ChooseConfig:
    config = settings.remediation
    provider = config.provider
    return ChooseConfig(
        temperature=provider.temperature,
        max_tokens=min(ChooseConfig.max_tokens, provider.max_tokens),
        seed=provider.seed,
        redaction_enabled=config.redaction.enabled,
        mask=tuple(config.redaction.mask),
        release_notes=config.grounding.release_notes.enabled,
        log_patterns=settings.log_patterns,
    )


# ---------------------------------------------------------------- the FixPolicy document


@dataclass(frozen=True)
class Known:
    """What the document needs besides the settings."""

    now: datetime
    paused: Paused | None = None
    stored_pause: Pause | None = None
    unacknowledged: str | None = None
    last_outcome: str | None = None  # of the last request to the model, by any feature
    same_node: bool | None = None
    fixer_seen: datetime | None = None  # the last renewal of its Lease
    choice_ms: Sequence[int] = ()  # how long the last picks of a model took


def document(config: RemediationConfig, known: Known) -> dict[str, Any]:
    fix = config.fix
    paused = {
        "enabled": fix.enabled,
        "paused": known.paused is not None,
        "pause_reason": None if known.paused is None else known.paused.text,
        "unacknowledged_fix_id": known.unacknowledged,
        "changed_by": None if known.stored_pause is None else known.stored_pause.by,
        "changed_at": None if known.stored_pause is None else known.stored_pause.at,
    }
    limits = {"max_per_hour": fix.max_per_hour, "approval_ttl_minutes": fix.approval_ttl_minutes}
    if not fix.enabled:
        return {
            **paused,
            **limits,
            "namespaces": [],
            "objects": [],
            "actions": [],
            "model": None,
            "fixer": {"ready": False, "last_seen": None},
            "typical_choice_seconds": None,
        }
    model = {
        "name": config.provider.model,
        "reachable": None if known.last_outcome is None else known.last_outcome == "ok",
        "same_node": known.same_node,
    }
    seen = known.fixer_seen
    typical = math.ceil(statistics.median(known.choice_ms) / 1000) if known.choice_ms else None
    return {
        **paused,
        **limits,
        "namespaces": list(fix.namespaces),
        "objects": [
            {
                "apiVersion": o.api_version,
                "kind": o.kind,
                "namespace": o.namespace or None,
                "name": o.name,
            }
            for o in fix.objects
        ],
        "actions": [action for action in ACTIONS if not fix.actions or action in fix.actions],
        "model": model if asks_model(config) else None,
        "fixer": {
            "ready": seen is not None and (known.now - seen).total_seconds() <= READY_S,
            "last_seen": None if seen is None else seen.strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "typical_choice_seconds": typical,
    }


# ---------------------------------------------------------------- where the model runs


def same_node(base_url: str, objects: Objects, own_pod: tuple[str, str] | None) -> bool | None:
    """Whether a ready pod of the model's Service runs on core's own node. There core reaches it even when
    the network between nodes is down. None for a provider outside the cluster, and when core cannot
    tell. `own_pod` is core's namespace and pod name."""
    service = service_of(urlsplit(base_url).hostname or "")
    if service is None or own_pod is None:
        return None
    namespace, name = service
    selector = _part(objects.get("services", f"/Service/{namespace}/{name}"), "spec").get("selector")
    node = _part(objects.get("pods", f"/Pod/{own_pod[0]}/{own_pod[1]}"), "spec").get("nodeName")
    if not selector or not node:
        return None
    nodes = {
        _part(pod, "spec").get("nodeName")
        for pod in objects.list_objects("pods")
        if _part(pod, "metadata").get("namespace") == namespace
        and selector.items() <= (_part(pod, "metadata").get("labels") or {}).items()
        and _ready(pod)
    }
    return node in nodes if nodes else None


def _part(obj: Mapping[str, Any] | None, key: str) -> Mapping[str, Any]:
    return (obj or {}).get(key) or {}


def _ready(pod: Mapping[str, Any]) -> bool:
    conditions = _part(pod, "status").get("conditions") or ()
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions)
