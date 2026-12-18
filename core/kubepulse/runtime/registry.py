"""Detector registry: builds detectors from `intelligence.runtime.detectors` (config.md).

- `rules` and `holt-winters` are built in.
- `isolation-forest`, `toto` and `chronos` are known but not implemented yet: accepted, logged once
  per process, and skipped. They never fail start-up, and their params are not checked yet.
- Entries with `enabled: false` are skipped silently.
- Any other name, a duplicate, an unknown or invalid param, or `modelPath`/`device` on a detector
  that takes no model files raises `DetectorConfigError`, so core refuses to start (config.md, Rules).

`register` adds a factory under a new name (tests, later detectors).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector, HoltWintersParams
from kubepulse.runtime.detectors.params import ParamError
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.features import Catalogue
from kubepulse.runtime.types import Detector
from kubepulse.service.settings import DetectorConfig

log = logging.getLogger(__name__)

NOT_IMPLEMENTED: Final = frozenset({"isolation-forest", "toto", "chronos"})
_logged_not_implemented: set[str] = set()


class DetectorConfigError(ValueError):
    """`intelligence.runtime.detectors` names something core cannot build. Safe to log."""


@dataclass(frozen=True)
class BuildContext:
    window_seconds: int = 60
    cluster: str = ""
    data_dir: Path | None = None
    catalogue: Catalogue | None = None


Factory = Callable[[DetectorConfig, BuildContext], Detector]


def _no_model_files(config: DetectorConfig) -> None:
    if config.model_path is not None or config.device is not None:
        raise DetectorConfigError(f"detector {config.name} takes no modelPath or device")


def _rules(config: DetectorConfig, context: BuildContext) -> Detector:
    _no_model_files(config)
    if config.params:
        raise DetectorConfigError("detector rules takes no params (its thresholds are fixed)")
    return RulesDetector()


def _holt_winters(config: DetectorConfig, context: BuildContext) -> Detector:
    _no_model_files(config)
    try:
        params = HoltWintersParams.from_mapping(config.params)
    except ParamError as exc:
        raise DetectorConfigError(str(exc)) from None
    return HoltWintersDetector(
        window_seconds=context.window_seconds,
        params=params,
        catalogue=context.catalogue,
        data_dir=context.data_dir,
        cluster=context.cluster,
    )


_FACTORIES: dict[str, Factory] = {"rules": _rules, "holt-winters": _holt_winters}


def register(name: str, factory: Factory) -> None:
    """Add a detector factory under a name no other detector uses."""
    if name in _FACTORIES or name in NOT_IMPLEMENTED:
        raise ValueError(f"detector {name} is already known")
    _FACTORIES[name] = factory


def registered() -> list[str]:
    """Names that build a detector."""
    return sorted(_FACTORIES)


def known() -> list[str]:
    """Every name the configuration accepts."""
    return sorted(set(_FACTORIES) | NOT_IMPLEMENTED)


def build_detectors(configs: Iterable[DetectorConfig], context: BuildContext | None = None) -> list[Detector]:
    """The enabled, implemented detectors, in configuration order."""
    context = context or BuildContext()
    seen: set[str] = set()
    built: list[Detector] = []
    for config in configs:
        if config.name in seen:
            raise DetectorConfigError(f"detector {config.name} is listed twice")
        seen.add(config.name)
        if config.name not in _FACTORIES and config.name not in NOT_IMPLEMENTED:
            raise DetectorConfigError(
                f"unknown detector {config.name}; known detectors: {', '.join(known())}"
            )
        if not config.enabled:
            log.debug("detector %s is disabled", config.name)
            continue
        if config.name in NOT_IMPLEMENTED:
            if config.name not in _logged_not_implemented:
                _logged_not_implemented.add(config.name)
                log.warning("detector %s is not implemented yet; it is accepted and skipped", config.name)
            continue
        built.append(_FACTORIES[config.name](config, context))
    return built


def params_of(detector: Detector) -> Mapping[str, object]:
    """The effective params of a built detector, for run manifests and frozen E2 configs."""
    if isinstance(detector, HoltWintersDetector):
        p = detector.params
        return {
            "seasonal_periods": p.seasonal_periods,
            "trend": p.trend,
            "min_history_minutes": p.min_history_minutes,
            "history_hours": p.history_hours,
            "refit_minutes": p.refit_minutes,
        }
    return {}
