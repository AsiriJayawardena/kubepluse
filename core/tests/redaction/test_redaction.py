"""Redaction layer (security-privacy skill, "Redaction layer"; AGENTS.md rule 14).

Golden cases over realistic objects, a seeded property test that no unmasked IP, host name, e-mail or
token reaches a rendered prompt, determinism, the reverse map, and the optional masks.
"""

from __future__ import annotations

import ipaddress
import random
import re
import string
from typing import Any

import pytest
import yaml

from kubepulse.redaction import Redactor, scrub_credentials
from kubepulse.remediation.engine import EngineConfig, build
from kubepulse.remediation.pack import clean_object

from remediationfixtures import (
    SECRETS_BY_POSITION,
    credential_workload,
    s1_entry,
    s1_finding,
    s1_snapshot,
)

JWT = (
    "eyJhbGciOiJSUzI1NiIsImtpZCI6IjEyMyJ9"
    ".eyJzdWIiOiJzeXN0ZW06c2VydmljZWFjY291bnQifQ"
    ".c2lnbmF0dXJlLXZhbHVlLTEyMw"
)
PEM_B64 = (
    "LS0tLS1CRUdJTiBDRVJUSUZJQ0FURS0tLS0tCk1JSUJrVENCK3dJSkFLSGJ3d3g4Ym5wYU1BMEdDU3FHU0liM0RRRUJDd1VB"
    "TUJFeER6QU5CZ05WQkFNTUJuUmxjM1F0WTJFd0hoY05NalF3TVRBeE1EQXdNREF3V2hjTk1qVXdNVEF4TURBd01EQXdXakFS"
)
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w])")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.")


def node_object(name: str, ip: str) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {
            "name": name,
            "labels": {
                "kubernetes.io/hostname": name,
                "node-role.kubernetes.io/control-plane": "",
                "topology.kubernetes.io/zone": "eu-west-1a",
            },
            "annotations": {"projectcalico.org/IPv4Address": f"{ip}/24"},
        },
        "spec": {"podCIDR": "10.244.0.0/24", "podCIDRs": ["10.244.0.0/24", "fd00:10:244::/64"]},
        "status": {
            "addresses": [
                {"type": "InternalIP", "address": ip},
                {"type": "Hostname", "address": name},
                {"type": "InternalDNS", "address": f"{name}.eu-west-1.compute.internal"},
            ]
        },
    }


# ---------------------------------------------------------------- golden


def test_golden_node_status() -> None:
    r = Redactor()
    node = node_object("ip-10-0-1-23.ec2.internal", "10.0.1.23")
    r.learn([node])
    masked = r.value(node)
    assert masked["metadata"]["name"] == "HOST_1"
    assert masked["metadata"]["labels"] == {
        "kubernetes.io/hostname": "HOST_1",
        "node-role.kubernetes.io/control-plane": "",
        "topology.kubernetes.io/zone": "eu-west-1a",
    }
    assert masked["metadata"]["annotations"] == {"projectcalico.org/IPv4Address": "IP_1/24"}
    assert masked["spec"] == {"podCIDR": "IP_2/24", "podCIDRs": ["IP_2/24", "IP_3/64"]}
    assert masked["status"]["addresses"] == [
        {"type": "InternalIP", "address": "IP_1"},
        {"type": "Hostname", "address": "HOST_1"},
        {"type": "InternalDNS", "address": "HOST_2"},
    ]


def test_golden_kubeadm_config() -> None:
    config = (
        "apiVersion: kubeadm.k8s.io/v1beta3\n"
        "kind: ClusterConfiguration\n"
        "controlPlaneEndpoint: k8s-api.prod.acme.corp:6443\n"
        "apiServer:\n  certSANs: [10.0.0.10, api.acme.corp]\n"
        "networking: {podSubnet: 10.244.0.0/16, serviceSubnet: 10.96.0.0/12, dnsDomain: cluster.local}\n"
        "etcd: {external: {endpoints: ['https://10.0.0.21:2379'], keyFile: /etc/kubernetes/pki/etcd.key}}\n"
        "bootstrapToken: abcdef.0123456789abcdef\n"
    )
    masked = Redactor().text(config)
    assert masked == (
        "apiVersion: kubeadm.k8s.io/v1beta3\n"
        "kind: ClusterConfiguration\n"
        "controlPlaneEndpoint: HOST_1:6443\n"
        "apiServer:\n  certSANs: [IP_1, HOST_2]\n"
        "networking: {podSubnet: IP_2/16, serviceSubnet: IP_3/12, dnsDomain: HOST_3}\n"
        "etcd: {external: {endpoints: ['https://IP_4:2379'], keyFile: /etc/kubernetes/pki/etcd.key}}\n"
        "bootstrapToken: TOKEN_1\n"
    )


def test_golden_calico_resources() -> None:
    r = Redactor()
    pool = {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "IPPool",
        "metadata": {"name": "default-ipv4-ippool"},
        "spec": {"cidr": "192.168.0.0/16", "ipipMode": "Always", "nodeSelector": "all()"},
    }
    peer = {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "BGPPeer",
        "metadata": {"name": "rack-tor"},
        "spec": {"peerIP": "172.16.0.1", "asNumber": 64512, "nodeSelector": "rack == 'r1'"},
    }
    r.learn([pool, peer])
    assert r.value(pool)["spec"]["cidr"] == "IP_1/16"
    assert r.value(peer) == {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "BGPPeer",
        "metadata": {"name": "rack-tor"},
        "spec": {"peerIP": "IP_2", "asNumber": 64512, "nodeSelector": "rack == 'r1'"},
    }


def test_golden_webhook_ca_bundle_and_url() -> None:
    hook = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingWebhookConfiguration",
        "metadata": {"name": "policy"},
        "webhooks": [
            {
                "name": "validate.policy.acme.corp",
                "failurePolicy": "Fail",
                "clientConfig": {"caBundle": PEM_B64, "url": "https://policy.acme.internal:9443/validate"},
            }
        ],
    }
    masked = Redactor().value(hook)
    webhook = masked["webhooks"][0]
    assert webhook["clientConfig"] == {"caBundle": "TOKEN_1", "url": "https://HOST_2:9443/validate"}
    assert webhook["name"] == "HOST_1"
    assert masked["apiVersion"] == "admissionregistration.k8s.io/v1"


def test_golden_annotations_with_urls_and_credentials() -> None:
    r = Redactor()
    annotations = {
        "acme.corp/dashboard": "https://grafana.ops.acme.internal/d/abc?orgId=1&token=s3cr3tT0ken",
        "acme.corp/owner": "Alice <alice.smith@acme.corp>",
        "acme.corp/registry": "https://bot:hunter2pass@registry.acme.corp/v2/",
        "acme.corp/note": f"call with Authorization: Bearer {JWT}",
        "acme.corp/arn": "arn:aws:iam::123456789012:role/node-role",
        "acme.corp/gh": "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
    }
    obj = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "annotations": annotations},
    }
    r.learn([obj])
    masked = r.value(obj)["metadata"]["annotations"]
    assert set(masked) == set(annotations)  # keys are structure (their domain is learned)
    assert masked["acme.corp/dashboard"] == "https://HOST_1/d/abc?orgId=1&token=TOKEN_1"
    assert masked["acme.corp/owner"] == "Alice <EMAIL_1>"
    assert masked["acme.corp/registry"] == "https://TOKEN_2@HOST_2/v2/"
    assert masked["acme.corp/note"] == "call with Authorization: Bearer TOKEN_3"
    assert masked["acme.corp/arn"] == "TOKEN_4"
    assert masked["acme.corp/gh"] == "TOKEN_5"


# ---------------------------------------------------------------- credentials by position (review blocker)


def test_golden_container_flags_and_probe_headers() -> None:
    cleaned = clean_object(credential_workload())
    container = cleaned["spec"]["template"]["spec"]["containers"][0]
    assert container["command"] == ["/bin/exporter", "--db-password=<redacted>"]
    assert container["args"] == [
        "--password",
        "<redacted>",
        "--db-password=<redacted>",
        "--token",
        "<redacted>",
        "--tls-key-file=<redacted>",
        "--port",
        "9100",  # not a sensitive flag: kept
        "-v=2",
    ]
    assert container["livenessProbe"]["httpGet"]["httpHeaders"] == [
        {"name": "Authorization", "value": "<redacted>"},
        {"name": "X-Api-Key", "value": "<redacted>"},
        {"name": "X-Request-Source", "value": "kubelet"},
    ]
    assert container["lifecycle"]["postStart"]["httpGet"]["httpHeaders"] == [
        {"name": "Cookie", "value": "<redacted>"}
    ]
    assert container["image"] == "acme/exporter:1.2"


def test_named_value_entries_anywhere_are_scrubbed() -> None:
    crd = {
        "spec": {
            "endpoints": [
                {"headers": [{"name": "X-Auth-Token", "value": "abc"}, {"name": "Accept", "value": "json"}]}
            ]
        }
    }
    assert scrub_credentials(crd) == {
        "spec": {
            "endpoints": [
                {
                    "headers": [
                        {"name": "X-Auth-Token", "value": "<redacted>"},
                        {"name": "Accept", "value": "json"},
                    ]
                }
            ]
        }
    }


def test_golden_basic_and_bearer_credentials_in_text() -> None:
    r = Redactor()
    assert r.text("Authorization: Basic dXNlcjpwYXNzd29yZA==") == "Authorization: Basic TOKEN_1"
    assert (
        r.text("curl -H 'Authorization: basic YWRtaW46czNjcjN0'") == "curl -H 'Authorization: basic TOKEN_2'"
    )
    assert r.text("Bearer supersecret") == "Bearer TOKEN_3"  # any Bearer value, words included
    # Prose stays readable: a Basic value is base64, never a plain word.
    assert r.text("uses Basic Authentication, not basic authorization") == (
        "uses Basic Authentication, not basic authorization"
    )


def test_redactor_value_scrubs_credentials_even_with_masks_off() -> None:
    masked = Redactor(enabled=False).value(credential_workload())
    text = yaml.safe_dump(masked)
    for secret in SECRETS_BY_POSITION:
        assert secret not in text, secret


def test_credentials_by_position_never_reach_a_rendered_prompt() -> None:
    pack, _, messages = build(
        s1_finding(), s1_entry(), s1_snapshot([credential_workload()]), grounded=True, config=EngineConfig()
    )
    assert "object apps/Deployment/monitoring/rr-exporter" in [i.source for i in pack.items]
    prompt = "\n".join(m["content"] for m in messages)
    assert "--password" in prompt  # flag names stay: they are structure
    for secret in SECRETS_BY_POSITION:
        assert secret not in prompt, secret
    # Not in the real (re-hydrated) texts either: scrubbed values are never restored.
    corpus = "\n".join(i.text for i in pack.items)
    for secret in SECRETS_BY_POSITION:
        assert secret not in corpus, secret


SHELL_SECRETS = ("hunter2", "apikeyval9", "pwdval77", "passval55", "envsecret42", "quoted pw 1")


def shell_workload() -> dict[str, Any]:
    """Credentials inside `sh -c` scripts and in flags the first rule missed."""
    sh = {
        "name": "sh",
        "image": "acme/sh:1",
        "command": [
            "sh",
            "-c",
            "app --password hunter2 --port 9100 && other --api-key apikeyval9 --pwd=pwdval77"
            " && DB_PASSWORD=envsecret42 run",
        ],
    }
    args_form = {
        "name": "args",
        "image": "acme/a:1",
        "command": ["/entry"],
        "args": ["-c", "tool --pass passval55 --name web --token 'quoted pw 1'"],
    }
    flags = {
        "name": "flags",
        "image": "acme/f:1",
        "args": ["--apikey", "apikeyval9", "--pass", "passval55", "--pwd", "pwdval77", "--port", "9100"],
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "rr-shell", "namespace": "monitoring"},
        "spec": {
            "selector": {"matchLabels": {"app": "rr-shell"}},
            "template": {
                "metadata": {"labels": {"app": "rr-shell"}},
                "spec": {
                    "nodeSelector": {"node-role.kubernetes.io/master": ""},
                    "containers": [sh, args_form, flags],
                },
            },
        },
    }


def test_golden_shell_scripts_and_new_sensitive_names() -> None:
    out = scrub_credentials(shell_workload())
    containers = out["spec"]["template"]["spec"]["containers"]
    assert containers[0]["command"] == [
        "sh",
        "-c",
        "app --password <redacted> --port 9100 && other --api-key <redacted> --pwd=<redacted>"
        " && DB_PASSWORD=<redacted> run",
    ]
    assert containers[1]["args"][1] == "tool --pass <redacted> --name web --token <redacted>"
    assert containers[2]["args"] == [
        "--apikey",
        "<redacted>",
        "--pass",
        "<redacted>",
        "--pwd",
        "<redacted>",
        "--port",
        "9100",
    ]


def test_shell_script_that_cannot_be_split_is_redacted_whole() -> None:
    out = scrub_credentials({"command": ["bash", "-lc", "app --password 'hunter2"]})
    assert out["command"] == ["bash", "-lc", "<redacted>"]
    # Not a shell script: left to the flag rule.
    assert scrub_credentials({"args": ["-c", "/etc/app/app.conf"]})["args"] == ["-c", "/etc/app/app.conf"]


def test_shell_scripts_without_credentials_are_untouched() -> None:
    script = "echo 'hello world'; app --port 9100\nsleep 1"
    assert scrub_credentials({"command": ["sh", "-c", script]})["command"] == ["sh", "-c", script]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("app --password hunter2 --port 9100", "app --password TOKEN_1 --port 9100"),
        ("app --db-api-key=abcd1234", "app --db-api-key=TOKEN_1"),
        ("app --api_key 'abcd1234'", "app --api_key 'TOKEN_1'"),
        ("app --apikey abcd1234", "app --apikey TOKEN_1"),
        ("app --pwd s3cr3t", "app --pwd TOKEN_1"),
        # `-p` is a port as often as a password: excluded, as documented.
        ("mysql -p 3306", "mysql -p 3306"),
        # A flag that merely contains the letters, or a following flag, is not a value.
        ("app --bypass fast --password --port 1", "app --bypass fast --password --port 1"),
        ("app --password <redacted>", "app --password <redacted>"),
    ],
)
def test_golden_space_separated_flags_in_text(text: str, expected: str) -> None:
    assert Redactor().text(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # The credential word at the end of a longer name: `_` is a word character, so a plain `\b`
        # before the word missed these (found by the Events store work, 2026-12-19).
        ("DB_PASSWORD=hunter2xyz", "DB_PASSWORD=TOKEN_1"),
        ("MYSQL_ROOT_PASSWORD: s3cr3tpw", "MYSQL_ROOT_PASSWORD: TOKEN_1"),
        ("GITHUB_TOKEN=plainvalue1", "GITHUB_TOKEN=TOKEN_1"),
        ("AWS_SECRET_ACCESS_KEY=abcdEFGH1234", "AWS_SECRET_ACCESS_KEY=TOKEN_1"),
        ("GET /cb?access_token=Zx9qPq1 failed", "GET /cb?access_token=TOKEN_1 failed"),
        # camelCase names.
        ("dbPassword=camelvalue1", "dbPassword=TOKEN_1"),
        ('{"apiToken": "jsonval99"}', '{"apiToken": "TOKEN_1"}'),
        # Look-alikes stay: the word must be followed by the separator, and a lowercase run with no
        # boundary (`nopassword`) is not split.
        ("tokenizer=bert", "tokenizer=bert"),
        ("passwordless=true", "passwordless=true"),
        ("pwdHistory=5x", "pwdHistory=5x"),
        ("token bucket refilled", "token bucket refilled"),
        ("nopassword=yesplease", "nopassword=yesplease"),
    ],
)
def test_golden_compound_and_camel_case_credential_names(text: str, expected: str) -> None:
    assert Redactor().text(text) == expected


def test_shell_credentials_never_reach_a_rendered_prompt_or_the_pack() -> None:
    pack, _, messages = build(
        s1_finding(), s1_entry(), s1_snapshot([shell_workload()]), grounded=True, config=EngineConfig()
    )
    assert "object apps/Deployment/monitoring/rr-shell" in [i.source for i in pack.items]
    prompt = "\n".join(m["content"] for m in messages)
    corpus = "\n".join(i.text for i in pack.items)
    for secret in SHELL_SECRETS:
        assert secret not in prompt, secret
        assert secret not in corpus, secret
    assert Redactor(enabled=False).value(shell_workload()) == scrub_credentials(shell_workload())


@pytest.mark.parametrize(
    "text",
    [
        "field spec.template.spec.nodeSelector and metadata.name",
        "node-role.kubernetes.io/master and has(node-role.kubernetes.io/control-plane)",
        "apiVersion: crd.projectcalico.org/v1 policy/v1 apps/v1",
        "kubeadm 1.24.0 removes it; kernel 6.8.0-45-generic; containerd://1.7.24",
        "image docker.io/calico/node:v3.25.2 and registry.k8s.io/kube-proxy:v1.24.17",
        "see https://github.com/kubernetes/kubernetes/blob/master/CHANGELOG/CHANGELOG-1.24.md",
        "config.yaml kubeadm-flags.env /var/lib/kubelet/config.yaml",
        "kube-prometheus-stack-prometheus-node-exporter-12345 calico-kube-controllers-5d7f8b9c6b-x2kzp",
        "secretName: db-credentials and tokenSecret: '' and serviceAccountToken: true",
    ],
)
def test_structure_stays_readable(text: str) -> None:
    assert Redactor().text(text) == text


# ---------------------------------------------------------------- determinism and the reverse map


def test_placeholders_are_stable_within_a_pack_and_deterministic_across_packs() -> None:
    text = "10.0.0.1 talks to db.prod.svc.cluster.local and 10.0.0.2, then 10.0.0.1 again"
    first, second = Redactor(), Redactor()
    assert first.text(text) == second.text(text) == "IP_1 talks to HOST_1 and IP_2, then IP_1 again"
    assert first.text("db.prod.svc.cluster.local") == "HOST_1"


def test_rehydrate_restores_known_placeholders_only() -> None:
    r = Redactor()
    masked = r.value({"peerIP": "172.16.0.1", "host": "a.acme.internal"})
    assert masked == {"peerIP": "IP_1", "host": "HOST_1"}
    patch = {"HOST_1": ["IP_1/32", "HOST_9", "TOKEN_1"], "n": 3}
    assert r.rehydrate(patch) == {"a.acme.internal": ["172.16.0.1/32", "HOST_9", "TOKEN_1"], "n": 3}


def test_repr_and_counts_never_show_originals() -> None:
    r = Redactor()
    r.text("10.9.8.7 and secret-host.acme.corp")
    assert "10.9.8.7" not in repr(r)
    assert "acme" not in repr(r)
    assert r.placeholder_counts() == {"HOST": 1, "IP": 1}


def test_disabled_redaction_changes_nothing() -> None:
    r = Redactor(enabled=False)
    text = "10.0.0.1 alice@acme.corp db.acme.corp"
    assert r.text(text) == text
    assert r.mask == frozenset()


def test_unknown_mask_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown mask"):
        Redactor(["ips", "secrets"])


# ---------------------------------------------------------------- optional masks


def test_optional_masks_namespaces_labels_uuids() -> None:
    obj = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "web",
            "namespace": "payments",
            "uid": "0f3c2a1e-9b7d-4c6f-8a2b-1c3d4e5f6a7b",
            "labels": {"team": "payments-core", "app": "web"},
        },
        "spec": {"selector": {"matchLabels": {"app": "web"}}},
    }
    plain = Redactor()
    plain.learn([obj])
    assert plain.value(obj) == obj
    r = Redactor(["ips", "hostnames", "tokens", "namespaces", "labels", "uuids"])
    r.learn([obj])
    masked = r.value(obj)
    assert masked["metadata"]["namespace"] == "NS_1"
    assert masked["metadata"]["uid"] == "UUID_1"
    assert masked["metadata"]["labels"] == {"team": "LABEL_1", "app": "LABEL_2"}
    assert masked["spec"]["selector"]["matchLabels"] == {"app": "LABEL_2"}
    assert r.text("the payments namespace, team payments-core") == "the NS_1 namespace, team LABEL_1"
    assert r.rehydrate(masked) == obj


def test_builtin_namespaces_stay() -> None:
    r = Redactor(["namespaces"])
    r.learn(
        [{"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "x", "namespace": "kube-system"}}]
    )
    assert r.text("kube-system") == "kube-system"


# ---------------------------------------------------------------- property: nothing leaks into a prompt


def _random_ip(rng: random.Random) -> str:
    return ".".join(str(rng.randint(1, 254)) for _ in range(4))


def _random_host(rng: random.Random) -> str:
    word = "".join(rng.choice(string.ascii_lowercase) for _ in range(rng.randint(4, 9)))
    return f"{word}.{rng.choice(['acme.corp', 'internal', 'svc.cluster.local', 'example-corp.com', 'lan'])}"


def _random_token(rng: random.Random) -> str:
    alphabet = string.ascii_letters + string.digits
    core = "".join(rng.choice(alphabet) for _ in range(40))
    return rng.choice(["ghp_" + core[:36], "sk-" + core, "glpat-" + core[:24], core + "Aa1"])


@pytest.mark.parametrize("seed", range(12))
def test_no_unmasked_ip_host_email_or_token_reaches_the_prompt(seed: int) -> None:
    rng = random.Random(seed)
    ips = [_random_ip(rng) for _ in range(4)]
    ipv6 = str(ipaddress.IPv6Address(rng.getrandbits(128)))
    hosts = [_random_host(rng) for _ in range(3)]
    email = f"{rng.choice(['ops', 'alice', 'sre'])}{seed}@{_random_host(rng)}"
    tokens = [_random_token(rng) for _ in range(3)]
    secrets = [*ips, ipv6, *hosts, email, *tokens, JWT]
    noisy = {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "BGPConfiguration",
        "metadata": {
            "name": "default",
            "annotations": {
                "ops.example-corp.com/contact": email,
                "ops.example-corp.com/endpoint": f"https://{hosts[0]}:8443/hook?token={tokens[0]}",
                "note": f"peers {ips[0]}, {ips[1]} and {ipv6}; jwt {JWT}; key={tokens[1]}",
                hosts[1]: ips[2],
            },
        },
        "spec": {"asNumber": 64512, "nodeToNodeMeshEnabled": False, "listenAddress": ips[3], "x": tokens[2]},
    }
    node = node_object(hosts[2], ips[3])
    snapshot = s1_snapshot([noisy, node])
    finding = s1_finding()
    finding["evidence"] = {**finding["evidence"], "detail": f"see {hosts[0]} at {ips[0]}"}
    _, _, messages = build(finding, s1_entry(), snapshot, grounded=True, config=EngineConfig())
    prompt = "\n".join(m["content"] for m in messages)
    assert "BGPConfiguration" in prompt  # the noisy object is in the pack
    for value in secrets:
        assert value not in prompt, value
    assert not IPV4.findall(prompt)
    assert not EMAIL.findall(prompt)
    assert not JWT_RE.findall(prompt)
    for candidate in re.findall(r"[0-9A-Fa-f:]{6,}", prompt):
        if candidate.count(":") >= 2:
            with pytest.raises(ValueError, match="IPv6"):
                ipaddress.IPv6Address(candidate)


def test_node_names_are_masked_in_every_item() -> None:
    _, _, messages = build(s1_finding(), s1_entry(), s1_snapshot(), grounded=True, config=EngineConfig())
    user = messages[1]["content"]
    assert "cp-1" not in user
    assert "HOST_1" in user
    item = re.search(r'<item id="G2".*?</item>', user, re.DOTALL)
    assert item is not None
    nodes = yaml.safe_load(item.group(0).split("\n", 1)[1].rsplit("</item>", 1)[0])
    assert nodes[0]["name"] == "HOST_1"
    assert nodes[0]["labels"]["node-role.kubernetes.io/control-plane"] == ""
