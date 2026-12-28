"""Runtime settings overrides (config.md "Runtime overrides"; api.md "Settings").

The configuration file the chart renders stays the source of every value. A few keys, listed in
`WRITABLE_KEYS`, can be overridden while core runs; the overrides live in the findings store
(`settings_overrides`) and are merged over the file here. Nothing in this module does I/O: core
reads and writes the store and calls these functions on a worker thread.

- **Keys** are dotted camelCase paths as config.yaml writes them (`remediation.provider.model`).
- **`live` keys** apply as soon as a replica reads them; **`restart` keys** when the replica next
  starts, because the objects that use them are built at start-up.
- **Validation** merges the overrides into the file's tree and loads it with the same model as the
  file (`Settings`, `extra="forbid"`, cross-field rules), checks that a redaction mask override only
  adds masks, and builds the runtime engine when a runtime key changes (the detector registry). Error
  messages name the key and never carry a value.
- **Start-up** applies the stored overrides one at a time in key order, each with the ones accepted
  before it, and skips (rejects) the ones that fail, so an override a chart upgrade made invalid can
  never stop core.
- **Secrets**: no writable key holds a credential, and `public_tree` masks user-info and query values
  in the URL settings before the tree leaves core.
"""

from __future__ import annotations

import copy
import functools
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, Final, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic.alias_generators import to_camel
from pydantic.fields import FieldInfo

from kubepulse.service.settings import Settings

Applies = Literal["live", "restart"]


@dataclass(frozen=True)
class WritableKey:
    key: str
    applies: Applies
    description: str


# The table of config.md "Runtime overrides", in its order (GET /settings `fields` keeps it).
WRITABLE_KEYS: Final[tuple[WritableKey, ...]] = (
    WritableKey(
        "incidents.explain",
        "live",
        "When incident analyses run: off, on_demand (only when someone asks) or auto (also when a high "
        "or critical incident opens).",
    ),
    WritableKey(
        "remediation.mode",
        "live",
        "none switches the LLM provider off for core; advise lets people ask for suggestions and analyses.",
    ),
    WritableKey(
        "remediation.provider.model", "live", "The model name core sends to the configured provider endpoint."
    ),
    WritableKey("remediation.provider.temperature", "live", "Sampling temperature of provider requests."),
    WritableKey("remediation.provider.maxTokens", "live", "The most tokens one provider answer may use."),
    WritableKey(
        "remediation.provider.seed", "live", "A sampling seed sent with every request, or null for none."
    ),
    WritableKey(
        "remediation.provider.timeoutSeconds", "live", "Timeout of one provider request, in seconds."
    ),
    WritableKey(
        "remediation.grounding.maxContextTokens",
        "live",
        "Budget for the evidence pack's item texts, at 4 characters per token.",
    ),
    WritableKey(
        "remediation.grounding.releaseNotes.enabled",
        "live",
        "Add Kubernetes release-note passages (R items) to grounded remediation packs.",
    ),
    WritableKey(
        "remediation.redaction.mask",
        "live",
        "Masks applied to everything sent to the provider. An override can only add masks to the ones "
        "the chart sets.",
    ),
    WritableKey(
        "remediation.limits.concurrentJobs",
        "live",
        "Remediation and incident-analysis jobs queued or running at once (429 above it).",
    ),
    WritableKey(
        "remediation.limits.perFinding",
        "live",
        "Jobs queued or running per finding, and analyses per incident (409 above it).",
    ),
    WritableKey(
        "remediation.fix.paused",
        "live",
        "true stops new fixes and approvals and withdraws the waiting ones; a fix that is being watched "
        "finishes. It cannot turn on what the chart left off.",
    ),
    WritableKey(
        "intelligence.runtime.thresholds.investigate",
        "restart",
        "Risk at or above which a detection or rollout window counts as investigate.",
    ),
    WritableKey(
        "intelligence.runtime.thresholds.pause",
        "restart",
        "Risk at or above which a rollout window recommends pause.",
    ),
    WritableKey(
        "intelligence.runtime.hysteresis.raiseWindows",
        "restart",
        "Windows in a row a higher action must hold before the recommendation rises.",
    ),
    WritableKey(
        "intelligence.runtime.hysteresis.clearWindows",
        "restart",
        "Windows in a row a lower action must hold before the recommendation falls.",
    ),
    WritableKey(
        "intelligence.runtime.detectors",
        "restart",
        "The runtime detectors and their params (the whole list, as in the chart values).",
    ),
    WritableKey(
        "incidents.openAfterSeconds", "restart", "How long a rule signal must hold before an incident opens."
    ),
    WritableKey(
        "incidents.resolveAfterMinutes",
        "restart",
        "How long an incident's signals must stay away before it resolves.",
    ),
    WritableKey(
        "incidents.changeLookbackMinutes",
        "restart",
        "How long before an incident opens a change record can be its likely trigger.",
    ),
)
WRITABLE: Final[dict[str, WritableKey]] = {k.key: k for k in WRITABLE_KEYS}
KEY_PATTERN: Final = r"^[A-Za-z][A-Za-z0-9.]{0,127}$"
MAX_KEYS: Final = 50
REDACTED: Final = "<redacted>"
MAX_REASON: Final = 500
RUNTIME_PREFIX: Final = "intelligence.runtime."
MASK_KEY: Final = "remediation.redaction.mask"
MODE_KEY: Final = "remediation.mode"
# URL-valued settings: user-info and query values are masked before the tree is served.
URL_KEYS: Final = (
    "collection.prometheusUrl",
    "collection.remoteWriteUrl",
    "remediation.provider.baseUrl",
    "remediation.gitops.repo",
    "intelligence.preChange.kb.git.url",
)


class NotWritableError(Exception):
    """Keys that cannot be changed at run time (400 `setting-not-writable`)."""

    def __init__(self, keys: Sequence[str]) -> None:
        super().__init__("not writable at run time")
        self.keys = sorted(keys)


class OverrideError(Exception):
    """A change that makes the configuration invalid (422 `invalid-settings`). `problems` holds
    (key, message) pairs; no message carries a value."""

    def __init__(self, problems: Sequence[tuple[str, str]]) -> None:
        super().__init__("; ".join(f"{k}: {m}" for k, m in problems))
        self.problems = list(problems)

    def reason(self) -> str:
        return "; ".join(m for _, m in self.problems)[:MAX_REASON]


# ---------------------------------------------------------------- trees and paths


def config_tree(settings: Settings) -> dict[str, Any]:
    """The settings as config.yaml writes them (camelCase keys, JSON values)."""
    return settings.model_dump(by_alias=True, mode="json")


def get_path(tree: Mapping[str, Any], key: str) -> Any:
    """The value at a dotted path; KeyError when a part is missing."""
    node: Any = tree
    for part in key.split("."):
        if not isinstance(node, Mapping) or part not in node:
            raise KeyError(key)
        node = node[part]
    return node


def set_path(tree: dict[str, Any], key: str, value: Any) -> None:
    """Set the value at a dotted path, creating mappings on the way."""
    parts = key.split(".")
    node = tree
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def _problems(exc: ValidationError, keys: Iterable[str]) -> list[tuple[str, str]]:
    """Validation errors as (writable key, message), never with the input."""
    keys = sorted(keys, key=len, reverse=True)
    out: list[tuple[str, str]] = []
    for error in exc.errors(include_url=False, include_input=False):
        location = ".".join(str(p) for p in error["loc"])
        message = str(error["msg"])
        owner = next((k for k in keys if location == k or location.startswith(k + ".")), None)
        if owner is not None:
            rest = location[len(owner) + 1 :]
            out.append((owner, f"{rest}: {message}" if rest else message))
            continue
        # A model-level rule above the key (for example a cross-field check on `remediation`).
        below = [k for k in keys if k.startswith(location + ".")] if location else list(keys)
        for key in below or ["settings"]:
            out.append((key, message))
    return out or [("settings", "the configuration is invalid")]


def merge(config: Settings, overrides: Mapping[str, Any]) -> Settings:
    """The file's settings with `overrides` applied. Raises OverrideError."""
    if not overrides:
        return config
    tree = config_tree(config)
    for key, value in overrides.items():
        set_path(tree, key, copy.deepcopy(value))
    try:
        return Settings.model_validate(tree)
    except ValidationError as exc:
        raise OverrideError(_problems(exc, overrides)) from None


def _check_masks(config: Settings, merged: Settings) -> None:
    missing = set(config.remediation.redaction.mask) - set(merged.remediation.redaction.mask)
    if missing:
        raise OverrideError(
            [(MASK_KEY, f"an override can only add masks; keep {', '.join(sorted(missing))}")]
        )


def _check_runtime(merged: Settings) -> None:
    """Build the runtime engine as start-up does (the detector registry); raises OverrideError."""
    from kubepulse.runtime.engine import RuntimeEngine  # heavy imports: only when a runtime key changes
    from kubepulse.runtime.registry import DetectorConfigError

    try:
        RuntimeEngine.from_settings(merged.intelligence.runtime)
    except DetectorConfigError as exc:
        raise OverrideError([("intelligence.runtime.detectors", str(exc)[:MAX_REASON])]) from None
    except (ValueError, TypeError) as exc:
        raise OverrideError(
            [("intelligence.runtime", f"rejected by the runtime engine ({exc.__class__.__name__})")]
        ) from None


def validate(config: Settings, overrides: Mapping[str, Any], *, runtime: bool) -> Settings:
    """The merged settings, after every rule of config.md "Runtime overrides". Raises OverrideError."""
    merged = merge(config, overrides)
    _check_masks(config, merged)
    if runtime:
        _check_runtime(merged)
    return merged


def check_api_key(config: Settings, value: Any, *, key_file_present: bool) -> None:
    """`remediation.mode` other than none needs the key file when `apiKeySecret` is set."""
    if value != "none" and config.remediation.provider.api_key_secret and not key_file_present:
        raise OverrideError(
            [
                (
                    MODE_KEY,
                    "remediation.provider.apiKeySecret is set but the API key file is not mounted; "
                    "only none is allowed",
                )
            ]
        )


# ---------------------------------------------------------------- resolution


@dataclass(frozen=True)
class Resolution:
    """The settings in effect, the overrides applied to get them, and the ones that were not."""

    settings: Settings
    applied: dict[str, Any] = field(default_factory=dict)
    rejected: dict[str, str] = field(default_factory=dict)


def resolve(config: Settings, overrides: Mapping[str, Any], *, trusted: Iterable[str] = ()) -> Resolution:
    """Apply `overrides` one at a time in key order, each with the ones accepted before it.

    A key that is not writable, or whose value fails validation, is rejected and skipped. `trusted`
    keys were validated before (at start-up) and skip the runtime-engine check, which is the costly
    part; they are still merged and loaded with the model."""
    trusted = frozenset(trusted)
    applied: dict[str, Any] = {}
    rejected: dict[str, str] = {}
    settings = config
    for key in sorted(overrides):
        if key not in WRITABLE:
            rejected[key] = "not writable at run time; reset it"
            continue
        trial = {**applied, key: overrides[key]}
        try:
            settings_trial = validate(
                config, trial, runtime=key.startswith(RUNTIME_PREFIX) and key not in trusted
            )
        except OverrideError as exc:
            rejected[key] = exc.reason()
            continue
        applied, settings = trial, settings_trial
    return Resolution(settings, applied, rejected)


def check_change(
    config: Settings,
    stored: Mapping[str, Any],
    set_values: Mapping[str, Any],
    reset: Sequence[str],
    *,
    key_file_present: bool = True,
) -> Settings:
    """Validate a PUT: `stored` (key -> value) with `set_values` stored and `reset` removed.

    Raises NotWritableError for keys not in the table (a stored key that is no longer writable may
    still be reset) and OverrideError for a change that makes the configuration invalid. Stored
    overrides that are rejected already (a chart upgrade made them invalid) do not block the change.
    Returns the settings the change asks for (restart keys included)."""
    not_writable = [k for k in set_values if k not in WRITABLE]
    not_writable += [k for k in reset if k not in WRITABLE and k not in stored]
    if not_writable:
        raise NotWritableError(not_writable)
    if MODE_KEY in set_values:
        check_api_key(config, set_values[MODE_KEY], key_file_present=key_file_present)
    untouched = {k: v for k, v in stored.items() if k not in set_values and k not in reset}
    base = resolve(config, untouched, trusted=untouched)
    return validate(
        config,
        {**base.applied, **set_values},
        runtime=any(k.startswith(RUNTIME_PREFIX) for k in set_values),
    )


# ---------------------------------------------------------------- what GET /settings shows


def mask_url(value: str) -> str:
    """A URL with its user-info and every query value replaced by `<redacted>` (fragment too)."""
    parts = urlsplit(value)
    if not parts.netloc:
        if "@" in value and "://" not in value:  # scp-like `user:pass@host/path`
            return f"{REDACTED}@{value.rsplit('@', 1)[1]}"
        return value
    netloc = parts.netloc
    if "@" in netloc:
        netloc = f"{REDACTED}@{netloc.rsplit('@', 1)[1]}"
    query = (
        urlencode([(k, REDACTED) for k, _ in parse_qsl(parts.query, keep_blank_values=True)], safe="<>")
        if parts.query
        else ""
    )
    return urlunsplit((parts.scheme, netloc, parts.path, query, REDACTED if parts.fragment else ""))


def public_tree(settings: Settings) -> dict[str, Any]:
    """The settings tree for `GET /settings`: URL settings masked (`*Secret` keys are names only)."""
    tree = config_tree(settings)
    for key in URL_KEYS:
        try:
            value = get_path(tree, key)
        except KeyError:
            continue
        if isinstance(value, str) and value:
            set_path(tree, key, mask_url(value))
    return tree


def endpoint_of(url: str) -> str:
    """Scheme, host and port of a URL: never its path, query or user-info (`GET /about`)."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if not host:
        return ""
    if ":" in host:
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    return f"{parts.scheme}://{host}" + (f":{port}" if port is not None else "")


def _field(model: type[BaseModel], alias: str) -> FieldInfo:
    for name, info in model.model_fields.items():
        if (info.alias or to_camel(name)) == alias or name == alias:
            return info
    raise KeyError(alias)


@functools.cache
def value_schema(key: str) -> dict[str, Any]:
    """The JSON Schema of one writable key's value (type, enum, bounds), for an editor."""
    model: type[BaseModel] = Settings
    parts = key.split(".")
    for index, part in enumerate(parts):
        info = _field(model, part)
        if index == len(parts) - 1:
            annotation: Any = info.annotation
            if info.metadata:
                annotation = Annotated[(annotation, *info.metadata)]
            schema = TypeAdapter(annotation).json_schema(by_alias=True)
            return schema
        child = info.annotation
        if not (isinstance(child, type) and issubclass(child, BaseModel)):
            raise KeyError(key)
        model = child
    raise KeyError(key)


class OverrideState:
    """One replica's view of the overrides: the file, what it applied at start-up, the latest
    stored map and the resolution in effect now. Thread-safe; every method is blocking-free but
    may take milliseconds of CPU, so core calls them on a worker thread."""

    def __init__(self, config: Settings, stored: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        copied: dict[str, dict[str, Any]] = {k: dict(v) for k, v in (stored or {}).items()}
        self.config = config
        self._lock = threading.Lock()
        self.started_values: dict[str, Any] = {k: d.get("value") for k, d in copied.items()}
        self.started = resolve(config, self.started_values)
        self.stored: dict[str, dict[str, Any]] = copied
        self.current = self.started

    @property
    def settings(self) -> Settings:
        return self.current.settings

    def refresh(self, stored: Mapping[str, Mapping[str, Any]]) -> Settings | None:
        """Take a freshly read stored map. Returns the new settings when what is in effect changed
        (only `live` keys can change it; `restart` keys keep what start-up applied)."""
        fresh = {k: dict(v) for k, v in stored.items()}
        with self._lock:
            if fresh == self.stored:
                return None
            self.stored = fresh
            restart = {k: v for k, v in self.started.applied.items() if WRITABLE[k].applies == "restart"}
            live = {
                k: d.get("value")
                for k, d in fresh.items()
                if not (k in WRITABLE and WRITABLE[k].applies == "restart")
            }
            resolution = resolve(self.config, {**restart, **live}, trusted=restart)
            changed = resolution.settings != self.current.settings
            self.current = resolution
            return resolution.settings if changed else None

    def values(self) -> dict[str, Any]:
        with self._lock:
            return {k: d.get("value") for k, d in self.stored.items()}

    def _pending(self, key: str) -> bool:
        if WRITABLE[key].applies != "restart":
            return False
        stored = self.stored.get(key)
        if (stored is None) != (key not in self.started_values):
            return True
        return stored is not None and stored.get("value") != self.started_values.get(key)

    def pending_restart(self) -> list[str]:
        with self._lock:
            return [k.key for k in WRITABLE_KEYS if self._pending(k.key)]

    def rejected(self) -> dict[str, str]:
        with self._lock:
            return self._rejected()

    def _rejected(self) -> dict[str, str]:
        out = {
            k: reason
            for k, reason in self.started.rejected.items()
            if k in WRITABLE and WRITABLE[k].applies == "restart" and k in self.stored
        }
        out.update({k: r for k, r in self.current.rejected.items() if k in self.stored})
        return dict(sorted(out.items()))

    def view(self, *, writes_enabled: bool) -> dict[str, Any]:
        """The `SettingsView` of `GET /settings` (api.md "Settings")."""
        with self._lock:
            effective = self.current.settings
            applied = self.current.applied
            stored = dict(self.stored)
            rejected = self._rejected()
            pending = {k.key: self._pending(k.key) for k in WRITABLE_KEYS}
        effective_tree = config_tree(effective)
        config = config_tree(self.config)
        fields = []
        for writable in WRITABLE_KEYS:
            key = writable.key
            override = stored.get(key)
            fields.append(
                {
                    "key": key,
                    "applies": writable.applies,
                    "value": get_path(effective_tree, key),
                    "origin": "override" if key in applied else "config",
                    "config_value": get_path(config, key),
                    "override": (
                        {
                            "value": override.get("value"),
                            "updated_at": override.get("updated_at"),
                            "updated_by": override.get("updated_by"),
                        }
                        if override is not None
                        else None
                    ),
                    "pending_restart": pending[key],
                    "description": writable.description,
                    "value_schema": value_schema(key),
                }
            )
        return {
            "settings": public_tree(effective),
            "fields": fields,
            "rejected": [{"key": k, "reason": r} for k, r in rejected.items()],
            "writes_enabled": writes_enabled,
        }
