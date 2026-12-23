"""The one-walk copy of the reduction (`reduce._copy_redacting`) equals deepcopy plus `redact_env`.

The reduction now copies and redacts env literals in one walk (a large cluster's snapshot copies
every cached object); its output must stay byte-identical: random JSON-shaped trees, env entries
whose literal holds containers, dict and list subclasses, values deepcopy keeps (datetimes), the
writer's single serialization, and a self-referencing YAML document (which fails as before).
"""

from __future__ import annotations

import copy
import datetime
import random
from collections import OrderedDict
from typing import Any

import pytest
import yaml

from kubepulse.snapshot.formats import canonical_json, dumps_line
from kubepulse.snapshot.reduce import _copy_redacting, redact_env, reduce_object
from kubepulse.snapshot.synthetic import ClusterShape, deployment, node, pod
from kubepulse.snapshot.writer import build_payload

from conftest import sample_raw_objects


def reference(value: Any) -> Any:
    copied = copy.deepcopy(value)
    redact_env(copied)
    return copied


def tree(rng: random.Random, depth: int = 0) -> Any:
    pick = rng.randrange(8 if depth < 5 else 4)
    if pick == 0:
        return rng.choice(["v", "", "<redacted>", 7, 1.5, True, None])
    if pick == 1:
        return [{"name": "A", "value": tree(rng, depth + 1)}, {"name": "B", "valueFrom": {"x": 1}}]
    if pick in (2, 3):
        return rng.choice([3, "s", False])
    if pick in (4, 5):
        return {
            rng.choice(["env", "spec", "containers", "value", "a"]): tree(rng, depth + 1)
            for _ in range(rng.randrange(4))
        }
    return [tree(rng, depth + 1) for _ in range(rng.randrange(4))]


def test_random_trees_copy_like_deepcopy_then_redact() -> None:
    rng = random.Random(20261223)
    for _ in range(2000):
        value = {"env": tree(rng), "spec": tree(rng)}
        assert canonical_json(_copy_redacting(value)) == canonical_json(reference(value))


def test_an_env_literal_holding_a_container_is_dropped_whole() -> None:
    value = {"env": [{"name": "X", "value": {"env": [{"name": "Y", "value": "secret"}]}}]}
    assert _copy_redacting(value) == {"env": [{"name": "X", "value": "<redacted>"}]} == reference(value)


def test_subclasses_and_other_types_keep_deepcopys_behaviour() -> None:
    when = datetime.datetime(2026, 12, 23, tzinfo=datetime.UTC)
    value = {
        "spec": OrderedDict(env=[{"name": "X", "value": "s"}]),
        "at": when,
        "env": [OrderedDict(name="Y", value="t")],
    }
    copied = _copy_redacting(value)
    assert copied == reference(value)
    assert type(copied["spec"]) is OrderedDict
    assert copied["at"] == when
    assert copied["env"][0]["value"] == "<redacted>"


def test_the_copy_never_shares_containers_with_the_input() -> None:
    source = pod(1, ClusterShape(nodes=2, pods=4))
    copied = _copy_redacting(source)
    copied["spec"]["containers"][0]["name"] = "changed"
    assert source["spec"]["containers"][0]["name"] == "app"


def test_reduced_objects_and_payloads_are_unchanged() -> None:
    shape = ClusterShape(nodes=3, pods=12, namespaces=2, pods_per_deployment=4)
    raw = [*sample_raw_objects(), node(0, shape), pod(3, shape), deployment(1, shape)]
    for obj in raw:
        expected = copy.deepcopy(obj)
        out = reduce_object(obj)
        assert obj == expected  # the input is not modified
        if out is not None:
            assert out == reduce_object(copy.deepcopy(obj))
    payload = build_payload(raw)
    assert payload.objects_bytes == b"".join(dumps_line(o) for o in payload.objects)


def test_a_self_referencing_yaml_document_fails_as_before() -> None:
    """deepcopy copes with the cycle, but redact_env never did: unchanged, a RecursionError."""
    doc = yaml.safe_load("&a {apiVersion: v1, kind: ConfigMap, metadata: {name: x, namespace: y}, self: *a}")
    with pytest.raises(RecursionError):
        reference(doc)
    with pytest.raises(RecursionError):
        reduce_object(doc)
