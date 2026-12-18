"""Detector registry: builds detectors from `intelligence.runtime.detectors` (config.md).

- `rules`, `holt-winters` and `isolation-forest` are built in and always available.
- `chronos` and `toto` are the optional foundation-model forecasters. Their params are checked like
  any other; when their libraries (the `foundation` extra; Toto by hand) or their weight files under
  `modelPath` are missing, they are logged once per process as unavailable and skipped, so they
  never fail start-up. A model that fails to load later is reported the same way by the detector.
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

from kubepulse.runtime.detectors.forecaster import (
    Family,
    ForecasterDetector,
    ForecasterParams,
    availability,
    backend_loader,
)
from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector, HoltWintersParams
from kubepulse.runtime.detectors.isolation_forest import IsolationForestDetector, IsolationForestParams
from kubepulse.runtime.detectors.params import ParamError
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.features import Catalogue
from kubepulse.runtime.types import Detector
from kubepulse.service.settings import DetectorConfig

log = logging.getLogger(__name__)

OPTIONAL: Final = frozenset({"toto", "chronos"})  # may be unavailable: logged once and skipped
_logged_unavailable: set[str] = set()


class DetectorConfigError(ValueError):
    """`intelligence.runtime.detectors` names something core cannot build. Safe to log."""


@dataclass(frozen=True)
class BuildContext:
    window_seconds: int = 60
    cluster: str = ""
    data_dir: Path | None = None
    catalogue: Catalogue | None = None


# A factory returns None when an optional detector cannot run here (after logging why).
Factory = Callable[[DetectorConfig, BuildContext], Detector | None]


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


def _isolation_forest(config: DetectorConfig, context: BuildContext) -> Detector:
    _no_model_files(config)
    try:
        params = IsolationForestParams.from_mapping(config.params)
    except ParamError as exc:
        raise DetectorConfigError(str(exc)) from None
    return IsolationForestDetector(
        window_seconds=context.window_seconds,
        params=params,
        catalogue=context.catalogue,
        data_dir=context.data_dir,
        cluster=context.cluster,
    )


def _forecaster(family: Family) -> Factory:
    def build(config: DetectorConfig, context: BuildContext) -> Detector | None:
        try:
            params = ForecasterParams.from_mapping(family, config.params)
        except ParamError as exc:
            raise DetectorConfigError(str(exc)) from None
        model_path = Path(config.model_path) if config.model_path else None
        reason = availability(family, model_path)
        if reason is not None or model_path is None:
            if config.name not in _logged_unavailable:
                _logged_unavailable.add(config.name)
                log.warning("detector %s is unavailable: %s; it is accepted and skipped", config.name, reason)
            return None
        return ForecasterDetector(
            family,
            window_seconds=context.window_seconds,
            loader=backend_loader(family, model_path, device=config.device or "cpu", params=params),
            params=params,
            catalogue=context.catalogue,
            data_dir=context.data_dir,
            cluster=context.cluster,
        )

    return build


_FACTORIES: dict[str, Factory] = {
    "rules": _rules,
    "holt-winters": _holt_winters,
    "isolation-forest": _isolation_forest,
    "chronos": _forecaster("chronos"),
    "toto": _forecaster("toto"),
}


def register(name: str, factory: Factory) -> None:
    """Add a detector factory under a name no other detector uses."""
    if name in _FACTORIES:
        raise ValueError(f"detector {name} is already known")
    _FACTORIES[name] = factory


def registered() -> list[str]:
    """Names that build a detector (the optional ones only where they are available)."""
    return sorted(_FACTORIES)


def known() -> list[str]:
    """Every name the configuration accepts."""
    return sorted(_FACTORIES)


def build_detectors(configs: Iterable[DetectorConfig], context: BuildContext | None = None) -> list[Detector]:
    """The enabled detectors that can run here, in configuration order."""
    context = context or BuildContext()
    seen: set[str] = set()
    built: list[Detector] = []
    for config in configs:
        if config.name in seen:
            raise DetectorConfigError(f"detector {config.name} is listed twice")
        seen.add(config.name)
        if config.name not in _FACTORIES:
            raise DetectorConfigError(
                f"unknown detector {config.name}; known detectors: {', '.join(known())}"
            )
        if not config.enabled:
            log.debug("detector %s is disabled", config.name)
            continue
        detector = _FACTORIES[config.name](config, context)
        if detector is not None:
            built.append(detector)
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
    if isinstance(detector, IsolationForestDetector | ForecasterDetector):
        return detector.params.to_dict()
    return {}
