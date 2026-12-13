"""Cross-language parity with the Go node agent (agent/internal/facts).

- The golden NodeFacts record the Go collector produces from its control-plane fixture parses
  with the Python reader, round-trips, and is already redacted the way Python would redact it.
- The NodeFacts *status* form the agent publishes (the record without `node` and `format`, with
  null fields omitted) reads back as the same record (data-formats §2, crds.md).
- The shared redaction cases hold for the Python implementation exactly as they hold for the Go
  port (agent/internal/facts/redact_test.go checks the same file).
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest

from kubepulse.snapshot.formats import REDACTED
from kubepulse.snapshot.nodefacts import (
    NodeFacts,
    _kebab,
    normalize_flags,
    redact_config,
    redact_flags,
)

AGENT_TESTDATA = Path(__file__).resolve().parents[2] / "agent" / "internal" / "facts" / "testdata"
GOLDEN = AGENT_TESTDATA / "golden" / "nodefacts-cp-v2.json"
CASES: dict[str, Any] = json.loads((AGENT_TESTDATA / "redaction-cases.json").read_text(encoding="utf-8"))


def _golden() -> dict[str, Any]:
    record: dict[str, Any] = json.loads(GOLDEN.read_text(encoding="utf-8"))
    return record


def _strip_nulls(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_strip_nulls(v) for v in value]
    return value


# ---------------------------------------------------------------- golden record


def test_golden_record_parses_and_round_trips() -> None:
    record = _golden()
    facts = NodeFacts.from_dict(record)
    assert facts.source == "agent"
    assert facts.to_dict() == record


def test_golden_record_is_already_redacted() -> None:
    facts = NodeFacts.from_dict(_golden())
    assert facts.redacted() == facts
    assert "FIXTURE-SECRET" not in GOLDEN.read_text(encoding="utf-8")


def test_golden_record_content() -> None:
    facts = NodeFacts.from_dict(_golden())
    assert (facts.runtime.name, facts.runtime.version) == ("containerd", "2.1.4")
    assert (facts.cgroup.fs_type, facts.cgroup.version) == ("cgroup2fs", "v2")
    assert facts.static_pods is not None
    assert [pod.component for pod in facts.static_pods] == ["etcd", "kube-apiserver", "kube-scheduler"]
    apiserver = facts.static_pods[1]
    assert apiserver.flags is not None
    # Flag names survive redaction (flag_removed needs them); key and token values do not.
    assert "--token-auth-file=" + REDACTED in apiserver.flags
    assert "--secure-port=6443" in apiserver.flags
    assert facts.cni.mtu == 1440
    assert facts.kubelet.config is not None
    assert facts.kubelet.config["tlsPrivateKeyFile"] == REDACTED


def test_status_form_reads_back_as_the_record() -> None:
    record = _golden()
    status = _strip_nulls({k: v for k, v in record.items() if k not in ("node", "format")})
    reread = NodeFacts.from_dict({**status, "node": record["node"], "format": record["format"]})
    assert reread == NodeFacts.from_dict(record)


# ---------------------------------------------------------------- shared redaction cases


@pytest.mark.parametrize(("name", "want"), CASES["kebab"])
def test_shared_kebab(name: str, want: str) -> None:
    assert _kebab(name) == want


@pytest.mark.parametrize("case", CASES["flags"], ids=lambda c: " ".join(c["in"])[:60])
def test_shared_flags(case: dict[str, list[str]]) -> None:
    assert list(redact_flags(case["in"])) == case["out"]


@pytest.mark.parametrize("case", CASES["normalize"])
def test_shared_normalize(case: dict[str, list[str]]) -> None:
    assert normalize_flags(case["in"]) == case["out"]


@pytest.mark.parametrize("case", CASES["configs"])
def test_shared_configs(case: dict[str, Any]) -> None:
    assert redact_config(case["in"]) == case["out"]


@pytest.mark.parametrize("case", CASES["shlex"], ids=lambda c: repr(c["in"]))
def test_shared_shlex(case: dict[str, Any]) -> None:
    # The agent splits kubelet env files with a port of shlex.split, as testbed/snapshot.py does.
    if case["out"] is None:
        with pytest.raises(ValueError, match="No"):
            shlex.split(case["in"])
    else:
        assert shlex.split(case["in"]) == case["out"]
