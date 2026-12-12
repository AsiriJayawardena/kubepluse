"""YAML loading for KB files: safe loader, timestamps kept as strings.

KB entries carry dates (`retrieved: 2026-12-12`). The JSON Schema types them as strings with
`format: date`, so YAML must not turn them into `datetime.date` objects.
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

import yaml


class YamlError(ValueError):
    """A YAML file could not be read or parsed."""


@functools.cache
def _loader() -> Any:
    base: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

    class _Loader(base):  # type: ignore[misc]
        pass

    _Loader.yaml_implicit_resolvers = {
        first: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
        for first, resolvers in base.yaml_implicit_resolvers.items()
    }
    return _Loader


def load_documents(path: Path) -> list[Any]:
    """All non-empty documents of a YAML file."""
    try:
        with path.open(encoding="utf-8") as stream:
            return [doc for doc in yaml.load_all(stream, Loader=_loader()) if doc is not None]  # noqa: S506 - SafeLoader subclass
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise YamlError(f"{path.name}: cannot read YAML ({exc.__class__.__name__}: {exc})") from exc


def load_one(path: Path) -> Any:
    """The single document of a YAML file (None when the file is empty)."""
    documents = load_documents(path)
    if len(documents) > 1:
        raise YamlError(f"{path.name}: expected one YAML document, found {len(documents)}")
    return documents[0] if documents else None
