"""The inputs of the added comparison (config.yaml): where a cluster comes from, and what is planted in it."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from experiments.common.normalize import KBInfo, kb_categories, norm_ns
from experiments.e1.groundtruth import dotted
from experiments.e3.judge import PROFILE

REPO: Final = Path(__file__).resolve().parents[3]
CONFIG: Final = Path(__file__).with_name("config.yaml")
RUNS: Final = REPO / "results" / "e1" / "added"
TOOLS: Final = ("kubepulse", "kube-upgrade-check", "kubepreflight")


@dataclass(frozen=True)
class Planted:
    category: str
    kind: str
    namespace: str
    name: str  # may start with "*": the name of the cluster stands in front


@dataclass(frozen=True)
class Input:
    id: str
    dir: Path | None  # None: an empty cluster
    profiles: tuple[str, ...]  # the first is scanned; S2 also makes a cluster of the target version
    target: str
    mode: str  # KP_MODE of setup.sh
    after_control: bool
    planted: tuple[Planted, ...]
    absent: tuple[Planted, ...] = ()  # a clean twin: the same objects without the risk

    @property
    def moments(self) -> tuple[str, ...]:
        """`before`: with the risk (or a clean cluster). `control`: the risk is gone."""
        return ("before", "control") if self.after_control else ("before",)


def load_config() -> dict[str, Any]:
    doc: dict[str, Any] = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    return doc


def _planted(found: Any, kb: Mapping[str, KBInfo]) -> Planted:
    obj, info = found["object"], kb[str(found["kb_id"])]
    return Planted(info.category, str(obj["kind"]), norm_ns(obj.get("namespace")), str(obj["name"]))


def load_inputs(config: Mapping[str, Any], repo: Path = REPO) -> Iterator[Input]:
    kb = kb_categories(repo / "kb")
    for entry in config["inputs"]:
        if "profile" in entry:
            yield Input(entry["id"], None, (entry["profile"],), entry["target"], "fault", False, ())
            continue
        folder = repo / entry["dir"]
        env = (folder / "scenario.env").read_text(encoding="utf-8")
        profiles = tuple(dict.fromkeys(PROFILE.findall(env)))
        if (folder / "case.yaml").is_file():
            doc = yaml.safe_load((folder / "case.yaml").read_text(encoding="utf-8"))
            target, findings = str(doc["versions"]["target"]), [doc["finding"]]
        else:
            doc = yaml.safe_load((folder / "scenario.yaml").read_text(encoding="utf-8"))
            target = entry["target"]
            findings = dotted(doc, "ground_truth.pre_change.expected_findings")
        keep = profiles if "S2" in entry["id"] else profiles[:1]
        units = tuple(_planted(f, kb) for f in findings)
        clean = bool(entry.get("clean"))
        yield Input(
            entry["id"],
            folder,
            keep,
            target,
            entry.get("mode", "fault"),
            entry.get("after") == "control",
            () if clean else units,
            units if clean else (),
        )


def accepts(rules: list[str], rule: str) -> bool:
    return any(rule.startswith(r[:-1]) if r.endswith("*") else rule == r for r in rules)


def same_name(wanted: str, text: str) -> bool:
    """Does `text` name this object? As a whole word, so that `web` is not found in `web-2`."""
    if wanted.startswith("*"):
        return re.search(rf"[\w.-]*{re.escape(wanted[1:])}(?![\w.-])", text) is not None
    return re.search(rf"(?<![\w.-]){re.escape(wanted)}(?![\w.-])", text) is not None
