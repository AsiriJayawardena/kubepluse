"""What the fixer may store, and what it may show of an API server's message."""

from __future__ import annotations

from typing import Any

import pytest

from kubepulse.fixer.privacy import MAX_DETAIL, RESTARTED_AT, ObjectView, readable
from kubepulse.service.kube import KubeApiError

POD = ["spec", "template", "spec"]


def deployment(**container: Any) -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "web",
            "namespace": "shop",
            "uid": "u1",
            "labels": {"team": "blue"},
            "annotations": {"contact": "call the night shift", RESTARTED_AT: "2026-12-27T09:00:00Z"},
            "managedFields": [{"manager": "helm", "fieldsV1": {"f:spec": {"f:replicas": {}}}}],
        },
        "spec": {
            "replicas": 2,
            "template": {
                "metadata": {"annotations": {RESTARTED_AT: "2026-12-27T09:00:00+01:00"}},
                "spec": {"containers": [{"name": "web", "image": "shop/web:2", **container}]},
            },
        },
        "status": {"message": "status texts are not part of the object"},
    }


def configmap(namespace: str, name: str, **data: str) -> dict[str, Any]:
    metadata = {"name": name, "namespace": namespace, "uid": "u2"}
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": metadata, "data": data}


@pytest.mark.parametrize(
    ("place", "hidden"),
    [
        ([*POD, "containers", "0", "image"], False),
        ([*POD, "containers", "0", "env", "0", "value"], True),
        ([*POD, "containers", "0", "env"], True),  # a list is one field, so one literal hides it
        ([*POD, "containers", "0", "env", "1"], False),  # a reference is no value
        ([*POD, "containers", "0", "args"], True),
        ([*POD, "containers", "0", "command"], False),
        ([*POD, "containers", "0", "resources"], False),  # absent
        ([*POD, "containers", "7", "image"], False),  # absent
        (["metadata", "labels", "team"], False),
        (["metadata", "annotations", "contact"], True),
        (["metadata", "annotations", RESTARTED_AT], False),  # only a time
        (["spec", "template", "metadata", "annotations", RESTARTED_AT], False),
        (["spec", "template"], True),
        (["spec", "replicas"], False),
    ],
)
def test_the_fields_whose_value_is_never_stored(place: list[str], hidden: bool) -> None:
    view = ObjectView(
        deployment(
            command=["serve"],
            args=["--db-password=hunter2hunter2"],
            env=[
                {"name": "DB_PASSWORD", "value": "correct horse"},
                {"name": "NODE", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}},
            ],
        )
    )
    assert view.hides(place) is hidden


def test_an_annotation_that_only_looks_like_a_restart_stays_hidden() -> None:
    obj = deployment()
    obj["metadata"]["annotations"][RESTARTED_AT] = "hunter2hunter2"
    assert ObjectView(obj).hides(["metadata", "annotations", RESTARTED_AT])


def test_the_dns_configuration_may_be_stored_and_other_configmaps_may_not() -> None:
    corefile = ["data", "Corefile"]
    assert not ObjectView(configmap("kube-system", "coredns", Corefile=".:53 { }")).hides(corefile)
    assert ObjectView(configmap("shop", "coredns", Corefile=".:53 { }")).hides(corefile)


def test_hidden_texts_are_the_values_and_every_argument() -> None:
    texts = ObjectView(
        deployment(
            command=["sh", "-c", "exec serve"],
            args=["-p", "hunter2hunter2"],
            env=[{"name": "DB_PASSWORD", "value": "correct horse"}],
        )
    ).hidden_texts()
    assert texts >= {"correct horse", "hunter2hunter2", "exec serve", "call the night shift"}
    assert not texts & {"DB_PASSWORD", "shop/web:2", "web", "blue", "helm"}
    assert not any("status texts" in text for text in texts)


# ---------------------------------------------------------------- messages


def error(message: str, status: int = 422, reason: str = "Invalid") -> KubeApiError:
    return KubeApiError(status, reason, method="PATCH", path="/x", message=message)


@pytest.mark.parametrize(
    ("message", "shown"),
    [
        (
            'admission webhook "policy.example.com" denied the request: images need a digest',
            'admission webhook "policy.example.com" denied the request: images need a digest',
        ),
        (
            'admission webhook "w.example.com" does not support dry run',
            'admission webhook "w.example.com" does not support dry run',
        ),
        (
            'Deployment.apps "web" is invalid: spec.template.spec.containers[0].image: '
            'Invalid value: "hunter2hunter2": must not be empty',
            'Deployment.apps "web" is invalid: spec.template.spec.containers[0].image: '
            "Invalid value: must not be empty",
        ),
        (
            'Pod "p" is invalid: [spec.a: Invalid value: core.Env{Name:"A", Value:"hunter2hunter2"}: no, '
            'spec.b: Unsupported value: "hunter2hunter2": supported values: "A", "B"]',
            'Pod "p" is invalid: [spec.a: Invalid value: no, spec.b: Unsupported value: supported '
            'values: "A", "B"]',
        ),
        (
            'json: cannot unmarshal string, error found in #10 byte of ...|hunter2hunter2"}|..., bigger '
            "context ...|hunter2hunter2|...",
            "json: cannot unmarshal string",
        ),
        ("two\n  lines", "two lines"),
    ],
)
def test_a_message_names_the_reason_and_no_value(message: str, shown: str) -> None:
    assert readable(error(message)) == shown
    assert "hunter2" not in shown


def test_hidden_texts_and_tokens_are_taken_out_of_a_message() -> None:
    view = ObjectView(
        deployment(
            args=["-p", "swordfish-1"],
            env=[{"name": "A", "value": 'say "hi" twice'}, {"name": "B", "value": "shop"}],
        )
    )
    text = readable(
        error(
            'webhook says: swordfish-1 and say \\"hi\\" twice are bad, shop too, workshops not; '
            "Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789"
        ),
        view.hidden_texts(),
    )
    assert "swordfish" not in text
    assert "twice are" not in text
    assert "<redacted> too, workshops not" in text
    assert "abcdefghijklmnop" not in text
    assert "TOKEN_" not in text


def test_a_long_message_is_cut_and_an_empty_one_explained() -> None:
    assert len(readable(error("no " * 1000))) == MAX_DETAIL
    assert readable(error("", 403, "Forbidden")) == "the API server answered 403 Forbidden"
    assert readable(KubeApiError(0, "unreachable (MaxRetryError)")) == "the API server did not answer"


def test_a_secret_at_the_cut_does_not_survive() -> None:
    """The message is cleaned first and cut afterwards: half a secret is still one."""
    secret = "hunter2" * 20
    text = readable(error("x" * (MAX_DETAIL - 20) + " " + secret), {secret})
    assert "hunter2" not in text
