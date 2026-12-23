"""Compaction of cache objects (data-formats §1, "Large-cluster mode"; `service/compact.py`).

- a compacted object is equal to the original and serializes to the same canonical JSON;
- equal subtrees and strings of different objects are one object; an object's own values are not
  pooled, and containers holding unique values (timestamps, uids) are never shared;
- `1`, `True`, `1.0`, `"1"` and `-0.0`/`0.0` never stand for each other;
- the pools are bounded and start afresh when full;
- the main readers never change what they are given, so sharing is safe: incidents' parsers, the
  journal's records and rollbacks, workloads, the node view, pack views, the redactor and snapshots.
"""

from __future__ import annotations

import copy
import random
from typing import Any

from kubepulse.changes.record import ChangePolicy, build_record
from kubepulse.incidents.pack import configmap_keys_view, node_labels_view, pod_spec_excerpt
from kubepulse.incidents.rollback import compute_rollback
from kubepulse.incidents.signals import node_from_object, pod_from_object, referenced_configmaps
from kubepulse.redaction.redactor import Redactor
from kubepulse.remediation.pack import clean_object
from kubepulse.service.cache import ClusterCache
from kubepulse.service.compact import Compactor
from kubepulse.service.scale import RESOURCES, fill_cache
from kubepulse.service.settings import ChangesConfig
from kubepulse.service.trim import trim_object
from kubepulse.service.workloads import WorkloadReader
from kubepulse.snapshot.formats import canonical_json
from kubepulse.snapshot.reduce import reduce_object
from kubepulse.snapshot.synthetic import ClusterShape, deployment, node, pod

SHAPE = ClusterShape(nodes=4, pods=24, namespaces=2, pods_per_deployment=4)


def large(obj: dict[str, Any], compactor: Compactor) -> dict[str, Any]:
    reduced = reduce_object(obj)
    assert reduced is not None
    return compactor.compact(trim_object(reduced))


def random_tree(rng: random.Random, depth: int = 0) -> Any:
    choice = rng.randrange(9 if depth < 4 else 6)
    if choice == 0:
        return rng.choice(["a", "b", "", "1", "x" * 300])
    if choice == 1:
        return rng.choice([0, 1, -1, 2**70, 8080])
    if choice == 2:
        return rng.choice([True, False])
    if choice == 3:
        return rng.choice([0.0, -0.0, 1.0, 1.5])
    if choice == 4:
        return None
    if choice == 5:
        return rng.choice(["time", "name", "x"])
    if choice in (6, 7):
        return {
            rng.choice(["a", "b", "time", "uid", "env", "1"]): random_tree(rng, depth + 1)
            for _ in range(rng.randrange(4))
        }
    return [random_tree(rng, depth + 1) for _ in range(rng.randrange(4))]


def test_compacted_objects_equal_the_originals_and_serialize_the_same() -> None:
    compactor = Compactor()
    for i in range(SHAPE.pods):
        original = reduce_object(pod(i, SHAPE))
        assert original is not None
        compacted = compactor.compact(original)
        assert compacted == original
        assert canonical_json(compacted) == canonical_json(original)
    rng = random.Random(7)
    for _ in range(500):
        tree = {"metadata": {"name": "n"}, "spec": random_tree(rng), "status": random_tree(rng)}
        assert canonical_json(compactor.compact(tree)) == canonical_json(tree)


def test_equal_subtrees_of_different_objects_are_one_object() -> None:
    compactor = Compactor()
    a, b = large(pod(0, SHAPE), compactor), large(pod(1, SHAPE), compactor)  # one Deployment
    assert a["spec"]["containers"][0] is b["spec"]["containers"][0]
    assert a["spec"]["tolerations"] is b["spec"]["tolerations"]
    assert a["metadata"]["labels"] is b["metadata"]["labels"]
    assert a["metadata"]["ownerReferences"] is b["metadata"]["ownerReferences"]
    other = large(pod(5, SHAPE), compactor)  # another Deployment: other containers, same tolerations
    assert other["spec"]["tolerations"] is a["spec"]["tolerations"]
    assert other["spec"]["containers"][0] is not a["spec"]["containers"][0]
    assert other["spec"]["containers"][1]["livenessProbe"] is a["spec"]["containers"][1]["livenessProbe"]


def test_an_objects_own_values_are_not_pooled_and_unique_containers_are_not_shared() -> None:
    compactor = Compactor()
    a = large(pod(0, SHAPE), compactor)
    assert a["metadata"]["name"] not in compactor._values
    assert a["metadata"]["uid"] not in compactor._values
    assert a["status"]["startTime"] not in compactor._values
    b = large(pod(0, SHAPE), compactor)  # the same pod again (a relist): equal, but its own dicts
    assert a == b
    assert a is not b
    assert a["metadata"] is not b["metadata"]
    assert a["status"]["conditions"][0] is not b["status"]["conditions"][0]  # holds a timestamp
    assert a["spec"] is b["spec"]  # no unique value inside: shared


def test_types_are_never_confused() -> None:
    compactor = Compactor()
    values = [{"v": 1}, {"v": True}, {"v": 1.0}, {"v": "1"}, {"v": 0.0}, {"v": -0.0}, {"v": None}, {"v": [1]}]
    out = [compactor.compact({"metadata": {}, "spec": v}) for v in values]
    for original, compacted in zip(values, out, strict=True):
        assert canonical_json(compacted["spec"]) == canonical_json(original)
        assert type(compacted["spec"]["v"]) is type(original["v"])
    again = [compactor.compact({"metadata": {}, "spec": copy.deepcopy(v)}) for v in values]
    for first, second in zip(out, again, strict=True):
        assert first["spec"] is second["spec"]


def test_the_pools_are_bounded_and_start_afresh() -> None:
    compactor = Compactor(max_entries=50)
    for i in range(SHAPE.pods):
        assert large(pod(i, SHAPE), compactor) == trim_object(reduce_object(pod(i, SHAPE)) or {})
        assert len(compactor) <= 50
    assert compactor.resets > 0


def test_values_of_other_types_are_kept_and_never_shared() -> None:
    import datetime

    when = datetime.datetime(2026, 12, 23, tzinfo=datetime.UTC)
    compactor = Compactor()
    a = compactor.compact({"metadata": {}, "spec": {"at": when, "x": [1]}})
    b = compactor.compact({"metadata": {}, "spec": {"at": when, "x": [1]}})
    assert a["spec"]["at"] is when
    assert a["spec"] is not b["spec"]
    assert a["spec"]["x"] is b["spec"]["x"]


# ---------------------------------------------------------------- readers never change cache objects


def test_the_main_readers_never_change_compacted_cache_objects() -> None:
    cache = ClusterCache(large=lambda: True)
    fill_cache(
        cache, SHAPE, ["nodes", "pods", "deployments.apps", "replicasets.apps", "configmaps", "namespaces"]
    )
    for name in ("services",):
        cache.register(RESOURCES[name])
        cache.replace(name, [])
    everything = {name: cache.list_objects(name) for name in cache.counts()}
    before = copy.deepcopy(everything)

    names = {(r.group, r.kind): r.name for r in RESOURCES.values()}

    def lookup(key: str) -> dict[str, Any] | None:
        group, kind, _ = key.split("/", 2)
        name = names.get((group, kind))
        return cache.get(name, key) if name is not None else None

    pods = everything["pods"]
    nodes = everything["nodes"]
    resolved = set()
    for obj in pods:
        resolved.add(pod_from_object(obj, lookup=lookup).workload)
        referenced_configmaps(obj)
        pod_spec_excerpt(obj)
        clean_object(obj)
    for obj in nodes:
        node_from_object(obj)
        node_labels_view(obj)
        clean_object(obj)
    for obj in everything["configmaps"]:
        key = f"/ConfigMap/{obj['metadata']['namespace']}/{obj['metadata']['name']}"
        configmap_keys_view(key, obj)
    reader = WorkloadReader(cache)
    rows, _ = reader.page(namespace=None, kinds=["Deployment", "ReplicaSet"], after=None, limit=100)
    assert rows
    for row in rows:
        reader.detail(row["namespace"], row["kind"], row["name"])
    redactor = Redactor()
    redactor.learn([*pods, *nodes])
    redactor.value(pods[0])
    config = ChangesConfig()
    policy = ChangePolicy.from_config(config.ignore_annotations, config.controller_managers)
    old_dep = everything["deployments.apps"][0]
    new_dep = large(deployment(0, SHAPE), Compactor())
    new_dep["spec"] = {**new_dep["spec"], "replicas": 99}
    record = build_record("update", old_dep, new_dep, policy=policy, observed_at="2026-12-23T00:00:00Z")
    assert record is not None
    compute_rollback(record, current=new_dep)
    assert any(w and "/Deployment/" in w for w in resolved)  # the owner chain was followed
    snapshot = cache.build_snapshot()
    assert len(snapshot.objects) == sum(len(v) for v in everything.values())
    assert everything == before
    for name, objects in everything.items():
        for obj, saved in zip(objects, before[name], strict=True):
            assert canonical_json(obj) == canonical_json(saved), name
    node_obj = large(node(0, SHAPE), Compactor())
    assert "images" not in node_obj["status"]
