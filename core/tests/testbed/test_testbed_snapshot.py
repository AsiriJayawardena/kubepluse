"""testbed/snapshot.py driven by a fake kubectl/docker runner with recorded responses.

No test here runs a real kubectl or docker: every test injects `FakeCluster`, and an autouse
fixture makes the real subprocess runner fail loudly if anything reaches it.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import subprocess
import sys
import textwrap
import threading
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from kubepulse.snapshot.formats import REDACTED, is_excluded_resource
from kubepulse.snapshot.nodefacts import FlagFile, joined_flags
from kubepulse.snapshot.reader import load_snapshot

from conftest import DATA_DIR, REPO_ROOT

TESTBED_SNAPSHOT = REPO_ROOT / "testbed" / "snapshot.py"
KUBEADM_ENV = "/var/lib/kubelet/kubeadm-flags.env"
DEFAULT_ENV = "/etc/default/kubelet"
CONTEXT = "kind-kubepulse-calico-rr"
CLUSTER = "kubepulse-calico-rr"
KUBECTL = json.loads((DATA_DIR / "testbed" / "kubectl.json").read_text(encoding="utf-8"))
DOCKER = json.loads((DATA_DIR / "testbed" / "docker.json").read_text(encoding="utf-8"))
CANARY_PREFIX = "CANARY-tb-"


def load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("kubepulse_testbed_snapshot", TESTBED_SNAPSHOT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tool = load_tool()


class FakeCluster:
    """Answers kubectl and docker argv from the recorded JSON. Records every call."""

    def __init__(
        self,
        *,
        version_ok: bool = True,
        discovery_rc: int = 0,
        docker_ok: bool = True,
        api_resources: list[str] | None = None,
    ) -> None:
        self.calls: list[list[str]] = []
        self.version_ok = version_ok
        self.discovery_rc = discovery_rc
        self.docker_ok = docker_ok
        self.api_resources = api_resources if api_resources is not None else KUBECTL["api_resources"]
        self._lock = threading.Lock()

    def __call__(self, argv: Sequence[str], timeout: float) -> Any:
        argv = list(argv)
        with self._lock:
            self.calls.append(argv)
        assert timeout > 0
        if argv[0] == "kubectl":
            return self.kubectl(argv)
        if argv[0] == "docker":
            return self.docker(argv)
        raise AssertionError(f"unexpected binary {argv[0]}")

    def kubectl(self, argv: list[str]) -> Any:
        assert argv[1:3] == ["--context", CONTEXT], argv
        verb = argv[3]
        if verb == "version":
            if not self.version_ok:
                return tool.CommandResult(1, "", "Unable to connect to the server: dial tcp 127.0.0.1:6443")
            return tool.CommandResult(0, json.dumps(KUBECTL["version"]), "")
        if verb == "api-resources":
            stderr = "error: unable to retrieve the complete list of server APIs" if self.discovery_rc else ""
            return tool.CommandResult(self.discovery_rc, "\n".join(self.api_resources) + "\n", stderr)
        if verb == "get":
            resource = argv[4]
            flags = ["--chunk-size=500", "--show-managed-fields", "--request-timeout=60s"]
            assert argv[5:] == ["-A", "-o", "json", *flags], argv
            if resource in KUBECTL["forbidden"]:
                return tool.CommandResult(
                    1,
                    "",
                    f'Error from server (Forbidden): {resource} is forbidden: User "x" cannot list resource',
                )
            empty = {"apiVersion": "v1", "kind": "List", "items": [], "metadata": {"resourceVersion": ""}}
            return tool.CommandResult(0, json.dumps(KUBECTL["get"].get(resource, empty)), "")
        raise AssertionError(f"unexpected kubectl verb {verb}")

    def docker(self, argv: list[str]) -> Any:
        if not self.docker_ok:
            return tool.CommandResult(1, "", "Cannot connect to the Docker daemon")
        if argv[1] == "ps":
            assert argv[2:] == [
                "--filter",
                f"label=io.x-k8s.kind.cluster={CLUSTER}",
                "--format",
                "{{.Names}}",
            ]
            return tool.CommandResult(0, "\n".join(DOCKER["containers"]) + "\n", "")
        assert argv[1] == "exec"
        container = DOCKER["containers"][argv[2]]
        command = argv[3:]
        if command == ["stat", "-fc", "%T", "/sys/fs/cgroup"]:
            return tool.CommandResult(0, container["cgroup_fs"] + "\n", "")
        if command[:2] == ["ls", "-1"]:
            if command[2] in container["dirs"]:
                return tool.CommandResult(0, "".join(f"{n}\n" for n in container["dirs"][command[2]]), "")
            return tool.CommandResult(2, "", f"ls: cannot access '{command[2]}': No such file or directory")
        if command[0] == "cat":
            if command[1] in container["files"]:
                return tool.CommandResult(0, container["files"][command[1]], "")
            return tool.CommandResult(1, "", f"cat: {command[1]}: No such file or directory")
        raise AssertionError(f"unexpected docker exec {command}")

    def kubectl_calls(self) -> list[list[str]]:
        return [c for c in self.calls if c[0] == "kubectl"]

    def docker_calls(self) -> list[list[str]]:
        return [c for c in self.calls if c[0] == "docker"]


@pytest.fixture(autouse=True)
def no_real_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the tool's view of `subprocess` so that a real kubectl or docker can never run."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test tried to run a real command")

    fake_subprocess = SimpleNamespace(run=refuse, TimeoutExpired=subprocess.TimeoutExpired)
    monkeypatch.setattr(tool, "subprocess", fake_subprocess)


def test_real_runner_is_disabled_in_tests() -> None:
    with pytest.raises(AssertionError, match="real command"):
        tool.subprocess_runner(["kubectl", "version"], 1)


def run(tmp_path: Path, fake: FakeCluster, *extra: str) -> tuple[int, Path]:
    out = tmp_path / "snap"
    code = tool.main(["--context", CONTEXT, "--out", str(out), *extra], runner=fake)
    return code, out


def all_text(directory: Path) -> str:
    return "".join(p.read_text(encoding="utf-8") for p in sorted(directory.iterdir()) if p.is_file())


# ---------------------------------------------------------------- end to end


def test_end_to_end_with_kind_node_facts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeCluster()
    code, out = run(tmp_path, fake, "--kind-cluster", CLUSTER)
    assert code == 0

    summary = json.loads(capsys.readouterr().out)
    snap = load_snapshot(out)
    assert summary == {
        "id": snap.id,
        "out": str(out),
        "objects": len(snap.objects),
        "nodefacts": 2,
        "warnings": 1,
    }
    assert snap.meta.source == "kubectl"
    assert snap.meta.server_version == "v1.23.17"
    assert snap.current_minor == "1.23"
    assert snap.meta.node_versions == {
        "kubepulse-calico-rr-control-plane": "v1.23.17",
        "kubepulse-calico-rr-worker": "v1.23.17",
    }
    assert snap.meta.context_sha256_12 is not None
    assert CONTEXT not in (out / "meta.json").read_text(encoding="utf-8")
    assert list(snap.meta.warnings) == ["bgpfilters.crd.projectcalico.org: forbidden"]
    assert snap.meta.resource_counts == {
        "apiservices.apiregistration.k8s.io": 0,
        "bgppeers.crd.projectcalico.org": 1,
        "configmaps": 4,
        "cronjobs.batch": 1,
        "daemonsets.apps": 0,
        "deployments.apps": 0,
        "namespaces": 3,
        "nodes": 2,
        "pods": 1,
        "serviceaccounts": 0,
    }
    assert snap.get("crd.projectcalico.org/BGPPeer//peer-with-route-reflectors") is not None


def test_never_requests_excluded_resources(tmp_path: Path) -> None:
    fake = FakeCluster()
    code, _ = run(tmp_path, fake, "--kind-cluster", CLUSTER)
    assert code == 0
    requested = [c[4] for c in fake.kubectl_calls() if c[3] == "get"]
    assert requested, "no resources were fetched"
    assert not [r for r in requested if is_excluded_resource(r)]
    for forbidden in ("secrets", "events", "endpoints", "pods.metrics.k8s.io", "leases.coordination.k8s.io"):
        assert forbidden not in requested
    assert sorted(requested) == sorted(r for r in KUBECTL["api_resources"] if not is_excluded_resource(r))


def test_every_kubectl_call_pins_the_context_and_is_read_only(tmp_path: Path) -> None:
    fake = FakeCluster()
    run(tmp_path, fake, "--kind-cluster", CLUSTER)
    for call in fake.kubectl_calls():
        assert call[1:3] == ["--context", CONTEXT]
        assert call[3] in {"version", "api-resources", "get"}
        # kubectl leaves managedFields out unless it is asked, and `api_removed` reads them.
        assert ("--show-managed-fields" in call) is (call[3] == "get")
    for call in fake.docker_calls():
        assert call[1] in {"ps", "exec"}
        if call[1] == "exec":
            assert call[3] in {"cat", "stat", "ls"}


def test_no_canary_reaches_disk(tmp_path: Path) -> None:
    fake = FakeCluster()
    code, out = run(tmp_path, fake, "--kind-cluster", CLUSTER)
    assert code == 0
    text = all_text(out)
    assert CANARY_PREFIX not in text
    assert '"kind":"Secret"' not in text
    assert '"kind":"Event"' not in text
    assert '"kind":"Endpoints"' not in text


def test_cni_credentials_file_is_never_read(tmp_path: Path) -> None:
    fake = FakeCluster()
    run(tmp_path, fake, "--kind-cluster", CLUSTER)
    read = [c[4] for c in fake.docker_calls() if c[1] == "exec" and c[3] == "cat"]
    assert "/etc/cni/net.d/calico-kubeconfig" not in read
    assert "/etc/cni/net.d/10-calico.conflist" in read


def test_objects_are_reduced(tmp_path: Path) -> None:
    code, out = run(tmp_path, FakeCluster())
    assert code == 0
    snap = load_snapshot(out)
    pod = snap.get("/Pod/shop/web-0")
    assert pod is not None
    assert pod["spec"]["containers"][0]["env"] == [{"name": "API_TOKEN", "value": REDACTED}]
    assert pod["metadata"]["annotations"]["kubectl.kubernetes.io/last-applied-configuration"] == (
        '{"apiVersion":"v1","kind":"Pod"}'
    )
    cronjob = snap.get("batch/CronJob/shop/report")
    assert cronjob is not None
    template = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert template["containers"][0]["env"][0]["value"] == REDACTED
    assert snap.get("/ConfigMap/shop/app") == {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "app", "namespace": "shop"},
        "kubepulseRedactedKeys": ["db-url"],
    }
    kube_proxy = snap.get("/ConfigMap/kube-system/kube-proxy")
    assert kube_proxy is not None
    assert kube_proxy["data"] == {"config.conf": "mode: iptables\n"}
    node = snap.get("/Node//kubepulse-calico-rr-control-plane")
    assert node is not None
    assert node["metadata"]["managedFields"] == [
        {"manager": "kubeadm", "operation": "Update", "apiVersion": "v1", "time": "2026-12-11T10:00:00Z"}
    ]


def test_node_facts(tmp_path: Path) -> None:
    code, out = run(tmp_path, FakeCluster(), "--kind-cluster", CLUSTER)
    assert code == 0
    facts = load_snapshot(out).nodefacts_by_node
    assert sorted(facts) == ["kubepulse-calico-rr-control-plane", "kubepulse-calico-rr-worker"]

    cp = facts["kubepulse-calico-rr-control-plane"]
    assert cp.source == "kind-docker-exec"
    assert (cp.cgroup.fs_type, cp.cgroup.version) == ("cgroup2fs", "v2")
    assert (cp.runtime.name, cp.runtime.version) == ("containerd", "1.6.19")
    assert cp.kernel == "6.8.0-45-generic"
    assert cp.os_image == "Ubuntu 22.04.2 LTS"
    assert cp.boot_id == "0f1e2d3c-4b5a-4968-8776-655443322110"
    assert cp.kubelet.version == "v1.23.17"
    assert cp.kubelet.flags is not None
    assert "--container-runtime=remote" in cp.kubelet.flags
    assert "--node-ip=172.18.0.3" in cp.kubelet.flags
    assert "--node-labels=" in cp.kubelet.flags
    assert cp.kubelet.config is not None
    assert cp.kubelet.config["cgroupDriver"] == "systemd"
    assert cp.kubelet.config["tlsPrivateKeyFile"] == REDACTED
    assert cp.kubelet.config["authentication"]["x509"]["clientCAFile"] == REDACTED
    assert cp.kubelet.config["authorization"] == {"mode": "Webhook"}
    assert cp.cni.config_files == ("10-calico.conflist",)
    assert cp.cni.mtu == 1440
    assert cp.kernel_modules == ("br_netfilter", "ip_tables", "overlay")

    assert cp.static_pods is not None
    pods = {p.component: p for p in cp.static_pods}
    assert sorted(pods) == ["etcd", "kube-apiserver", "kube-controller-manager", "kube-scheduler"]
    apiserver = pods["kube-apiserver"]
    assert apiserver.image == "registry.k8s.io/kube-apiserver:v1.23.17"
    assert apiserver.flags == (
        "--advertise-address=172.18.0.3",
        "--authorization-mode=Node,RBAC",
        f"--client-ca-file={REDACTED}",
        f"--etcd-keyfile={REDACTED}",
        f"--service-account-key-file={REDACTED}",
        f"--tls-private-key-file={REDACTED}",
        f"--oidc-client-id={REDACTED}",
        "--secure-port=6443",
        "--feature-gates=EphemeralContainers=true",
    )
    assert pods["kube-scheduler"].flags == ("--bind-address=127.0.0.1", f"--kubeconfig={REDACTED}")
    assert pods["etcd"].flags == (
        "--data-dir=/var/lib/etcd",
        f"--key-file={REDACTED}",
        "--listen-client-urls=https://127.0.0.1:2379",
    )

    worker = facts["kubepulse-calico-rr-worker"]
    assert worker.static_pods == ()
    assert worker.kubelet.flags == (
        "--container-runtime-endpoint=unix:///run/containerd/containerd.sock",
        "--node-ip=172.18.0.4",
        f"--bootstrap-kubeconfig={REDACTED}",
    )


def test_node_facts_say_which_env_file_each_kubelet_flag_comes_from(tmp_path: Path) -> None:
    code, out = run(tmp_path, FakeCluster(), "--kind-cluster", CLUSTER)
    assert code == 0
    facts = load_snapshot(out).nodefacts_by_node
    # The control plane has kubeadm-flags.env only: /etc/default/kubelet is absent, so it has no item.
    cp = facts["kubepulse-calico-rr-control-plane"]
    assert cp.kubelet.flag_files == (FlagFile(KUBEADM_ENV, "KUBELET_KUBEADM_ARGS", cp.kubelet.flags),)
    # The worker has both files, read in that order.
    worker = facts["kubepulse-calico-rr-worker"]
    assert worker.kubelet.flag_files == (
        FlagFile(
            KUBEADM_ENV,
            "KUBELET_KUBEADM_ARGS",
            ("--container-runtime-endpoint=unix:///run/containerd/containerd.sock", "--node-ip=172.18.0.4"),
        ),
        FlagFile(DEFAULT_ENV, "KUBELET_EXTRA_ARGS", (f"--bootstrap-kubeconfig={REDACTED}",)),
    )
    for record in facts.values():
        assert record.kubelet.flag_files is not None
        assert joined_flags(record.kubelet.flag_files) == record.kubelet.flags


def test_without_kind_cluster_there_are_no_docker_calls_and_no_nodefacts(tmp_path: Path) -> None:
    fake = FakeCluster()
    code, out = run(tmp_path, fake)
    assert code == 0
    assert fake.docker_calls() == []
    assert not (out / "nodefacts.jsonl").exists()


def fixed_clock(value: str = "2026-12-11T10:00:00Z") -> Any:
    return lambda: value


def test_snapshot_is_deterministic_across_runs(tmp_path: Path) -> None:
    first = tool.main(
        ["--context", CONTEXT, "--out", str(tmp_path / "a"), "--kind-cluster", CLUSTER],
        runner=FakeCluster(),
        clock=fixed_clock(),
    )
    second = tool.main(
        ["--context", CONTEXT, "--out", str(tmp_path / "b"), "--kind-cluster", CLUSTER, "--workers", "1"],
        runner=FakeCluster(),
        clock=fixed_clock(),
    )
    assert first == second == 0
    assert load_snapshot(tmp_path / "a").id == load_snapshot(tmp_path / "b").id
    assert (tmp_path / "a" / "objects.jsonl").read_bytes() == (tmp_path / "b" / "objects.jsonl").read_bytes()


def test_collection_time_is_part_of_the_id_when_node_facts_exist(tmp_path: Path) -> None:
    """NodeFacts carry collected_at (data-formats §2) and the id hashes nodefacts.jsonl."""
    args = ["--context", CONTEXT, "--kind-cluster", CLUSTER]
    tool.main([*args, "--out", str(tmp_path / "a")], runner=FakeCluster(), clock=fixed_clock())
    tool.main(
        [*args, "--out", str(tmp_path / "b")], runner=FakeCluster(), clock=fixed_clock("2026-12-11T10:00:01Z")
    )
    a, b = load_snapshot(tmp_path / "a"), load_snapshot(tmp_path / "b")
    assert a.objects == b.objects
    assert a.id != b.id
    assert a.nodefacts[0].collected_at == "2026-12-11T10:00:00Z"
    assert a.meta.collected_at == "2026-12-11T10:00:00Z"


# ---------------------------------------------------------------- failures


def test_unreachable_api_server_exits_1_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = run(tmp_path, FakeCluster(version_ok=False))
    assert code == 1
    assert not out.exists()
    assert "cannot read the server version (unreachable)" in capsys.readouterr().err


def test_empty_discovery_exits_1(tmp_path: Path) -> None:
    code, out = run(tmp_path, FakeCluster(api_resources=[], discovery_rc=1))
    assert code == 1
    assert not out.exists()


def test_partial_discovery_is_a_warning(tmp_path: Path) -> None:
    code, out = run(tmp_path, FakeCluster(discovery_rc=1))
    assert code == 0
    assert (
        "api-resources: partial discovery (some API groups were unavailable)"
        in load_snapshot(out).meta.warnings
    )


def test_docker_failure_is_a_warning(tmp_path: Path) -> None:
    code, out = run(tmp_path, FakeCluster(docker_ok=False), "--kind-cluster", CLUSTER)
    assert code == 0
    snap = load_snapshot(out)
    assert snap.nodefacts == ()
    assert f"nodefacts: docker ps failed for kind cluster {CLUSTER}" in snap.meta.warnings


def test_existing_snapshot_is_not_overwritten(tmp_path: Path) -> None:
    code, out = run(tmp_path, FakeCluster())
    assert code == 0
    before = (out / "meta.json").read_bytes()
    fake = FakeCluster()
    assert tool.main(["--context", CONTEXT, "--out", str(out)], runner=fake) == 2
    assert fake.calls == []
    assert (out / "meta.json").read_bytes() == before


@pytest.mark.parametrize(
    "argv", [[], ["--context", CONTEXT], ["--out", "x"], ["--context", " ", "--out", "x"]]
)
def test_usage_errors(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        tool.main(argv, runner=FakeCluster())
    assert excinfo.value.code == 2


def test_invalid_kind_cluster_name(tmp_path: Path) -> None:
    code, _ = run(tmp_path, FakeCluster(), "--kind-cluster", "Bad Name")
    assert code == 1


# ---------------------------------------------------------------- guards and parsers


def make_tools(fake: FakeCluster) -> Any:
    return tool.Tools(tool.Options(context=CONTEXT, out=Path("unused")), fake)


@pytest.mark.parametrize(
    "args",
    [
        ("get", "secrets"),
        ("get", "Secrets"),
        ("get", "events.events.k8s.io"),
        ("get", "pods.metrics.k8s.io"),
        ("get",),
        ("delete", "pod", "x"),
        ("apply", "-f", "x.yaml"),
        ("label", "node", "x", "a=b"),
        ("config", "view", "--raw"),
        (),
    ],
)
def test_kubectl_guard_refuses(args: tuple[str, ...]) -> None:
    fake = FakeCluster()
    with pytest.raises(RuntimeError, match="refusing"):
        make_tools(fake).kubectl(*args)
    assert fake.calls == []


@pytest.mark.parametrize(
    "args",
    [
        ("rm", "-f", "x"),
        ("exec", "x", "sh", "-c", "id"),
        ("exec", "x", "rm", "/f"),
        ("exec", "x"),
        ("run", "img"),
        (),
    ],
)
def test_docker_guard_refuses(args: tuple[str, ...]) -> None:
    fake = FakeCluster()
    with pytest.raises(RuntimeError, match="refusing"):
        make_tools(fake).docker(*args)
    assert fake.calls == []


@pytest.mark.parametrize(
    ("stderr", "returncode", "expected"),
    [
        ('Error from server (Forbidden): x is forbidden: User "u"', 1, "forbidden"),
        ("Error from server (NotFound): the server could not find the requested resource", 1, "not found"),
        ("Error from server (MethodNotAllowed): the server does not allow this method", 1, "not listable"),
        ("Unable to connect to the server: dial tcp", 1, "unreachable"),
        ("", 124, "timeout"),
        ("weird", 3, "failed (exit 3)"),
    ],
)
def test_classify_failure(stderr: str, returncode: int, expected: str) -> None:
    assert tool.classify_failure(tool.CommandResult(returncode, "", stderr)) == expected


def test_parse_kubelet_env() -> None:
    text = textwrap.dedent(
        """\
        # comment
        KUBELET_KUBEADM_ARGS="--a=1 --b='two words' --c"
        export KUBELET_EXTRA_ARGS=--d=4
        OTHER="--ignored=1"
        """
    )
    assert tool.parse_kubelet_env(text) == ["--a=1", "--b=two words", "--c", "--d=4"]
    assert tool.parse_kubelet_env("") == []
    assert tool.parse_kubelet_env('KUBELET_KUBEADM_ARGS="unterminated') == []


@pytest.mark.parametrize(
    ("text", "items"),
    [
        (
            "KUBELET_KUBEADM_ARGS=\"--a=1 --b='two words' --c\"\n"
            'export KUBELET_EXTRA_ARGS=--d=4\nOTHER="--x=1"\n',
            [("KUBELET_KUBEADM_ARGS", ["--a=1", "--b=two words", "--c"]), ("KUBELET_EXTRA_ARGS", ["--d=4"])],
        ),
        ("", []),
        ("# nothing here\nOTHER=--x\n", []),
        # An empty assignment is an item; a line that does not split is none.
        ('KUBELET_EXTRA_ARGS=\nKUBELET_EXTRA_ARGS="--v=2\n', [("KUBELET_EXTRA_ARGS", [])]),
        # The same variable twice: one item per assignment, in line order.
        (
            "KUBELET_EXTRA_ARGS=--v=2\nKUBELET_EXTRA_ARGS='--max-pods=110 positional'\n",
            [("KUBELET_EXTRA_ARGS", ["--v=2"]), ("KUBELET_EXTRA_ARGS", ["--max-pods=110"])],
        ),
        # The two-item form is joined inside one assignment, never across two (as in the agent): a
        # flag ending one assignment takes no value from the next, and that value is no flag.
        (
            'KUBELET_KUBEADM_ARGS="--kubeconfig /etc/k.conf --token"\nKUBELET_EXTRA_ARGS="s3cr3t --v=2"\n',
            [
                ("KUBELET_KUBEADM_ARGS", ["--kubeconfig=/etc/k.conf", "--token"]),
                ("KUBELET_EXTRA_ARGS", ["--v=2"]),
            ],
        ),
    ],
)
def test_parse_kubelet_env_assignments(text: str, items: list[tuple[str, list[str]]]) -> None:
    assert tool.parse_kubelet_env_assignments(text) == items
    # A file's share of kubelet.flags is its items' flags concatenated.
    assert tool.parse_kubelet_env(text) == [flag for _, flags in items for flag in flags]


def env_probe(files: dict[str, str | None]) -> Any:
    """A probe whose `cat` answers from `files` (None: the file is absent or unreadable)."""
    entries = {
        ("cat", path): tool.CommandResult(0, text, "")
        if text is not None
        else tool.CommandResult(1, "", "absent")
        for path, text in files.items()
    }
    return tool.BundleProbe(entries, "n")


def test_kubelet_flag_files_null_empty_and_both_files() -> None:
    # Neither file readable: the flags are unknown, and so is where they come from.
    assert env_probe({KUBEADM_ENV: None, DEFAULT_ENV: None}).kubelet_flag_files() is None
    assert env_probe({KUBEADM_ENV: None, DEFAULT_ENV: None}).kubelet_flags() is None
    # Read, but no assignment: known to be empty.
    probe = env_probe({KUBEADM_ENV: "# kubeadm\n", DEFAULT_ENV: None})
    assert probe.kubelet_flag_files() == ()
    assert probe.kubelet_flags() == ()
    # Both files: kubeadm-flags.env first, then /etc/default/kubelet, each in line order.
    probe = env_probe(
        {
            KUBEADM_ENV: 'KUBELET_KUBEADM_ARGS="--node-ip=10.0.0.5 --pod-infra-container-image=pause:3.10"\n',
            DEFAULT_ENV: "KUBELET_EXTRA_ARGS=\nKUBELET_EXTRA_ARGS=--pod-infra-container-image=pause:3.9\n",
        }
    )
    assert probe.kubelet_flag_files() == (
        FlagFile(
            KUBEADM_ENV,
            "KUBELET_KUBEADM_ARGS",
            ("--node-ip=10.0.0.5", "--pod-infra-container-image=pause:3.10"),
        ),
        FlagFile(DEFAULT_ENV, "KUBELET_EXTRA_ARGS", ()),
        FlagFile(DEFAULT_ENV, "KUBELET_EXTRA_ARGS", ("--pod-infra-container-image=pause:3.9",)),
    )
    assert probe.kubelet_flags() == (
        "--node-ip=10.0.0.5",
        "--pod-infra-container-image=pause:3.10",
        "--pod-infra-container-image=pause:3.9",
    )


def test_an_assignment_that_does_not_split_leaves_flag_files_unknown() -> None:
    # systemd accepts a value continued on the next line; the collector reads line by line. The flags it
    # did read stay, but it must not claim to know where every flag is set (data-formats §2).
    probe = env_probe(
        {
            KUBEADM_ENV: 'KUBELET_KUBEADM_ARGS="--pod-infra-container-image=pause:3.10"\n',
            DEFAULT_ENV: 'KUBELET_EXTRA_ARGS="--v=2 \\\n  --pod-infra-container-image=pause:3.9"\n',
        }
    )
    assert probe.kubelet_flag_files() is None
    assert probe.kubelet_flags() == ("--pod-infra-container-image=pause:3.10",)
    record = probe.facts(None, "2026-12-26T00:00:00Z").kubelet
    assert (record.flags, record.flag_files) == (("--pod-infra-container-image=pause:3.10",), None)


def test_parse_static_pod_edge_cases() -> None:
    assert tool.parse_static_pod(None) is None
    assert tool.parse_static_pod(["x"]) is None
    pod = tool.parse_static_pod({"metadata": {"name": "custom"}, "spec": {"containers": [{"image": 3}]}})
    assert (pod.component, pod.image, pod.flags) == ("custom", None, ())


@pytest.mark.parametrize(
    ("text", "mtu"),
    [
        ('{"plugins": [{"type": "calico", "mtu": 1440}]}', 1440),
        ('{"type": "bridge", "mtu": 1500}', 1500),
        ('{"plugins": [{"type": "portmap"}, {"type": "x", "mtu": 9000}]}', 9000),
        ('{"plugins": [{"mtu": "__CNI_MTU__"}]}', None),
        ('{"plugins": [{"mtu": true}]}', None),
        ("not json", None),
        ("[1]", None),
    ],
)
def test_parse_cni_mtu(text: str, mtu: int | None) -> None:
    assert tool.parse_cni_mtu(text) == mtu


@pytest.mark.parametrize(
    ("fs_type", "version"), [("cgroup2fs", "v2"), ("tmpfs", "v1"), ("ext4", None), (None, None)]
)
def test_cgroup_version(fs_type: str | None, version: str | None) -> None:
    assert tool.cgroup_version(fs_type) == version


# ---------------------------------------------------------------- Tier 2 VMs: node facts over SSH

AGENT_TESTDATA = REPO_ROOT / "agent" / "internal" / "facts" / "testdata"
VM_CP = "kubepulse-t2-s9-cp"


def kpnf_line(op: str, key: str, rc: int, data: str = "") -> str:
    """One line as testbed/vm/nodefacts-remote.sh prints it."""
    encoded = base64.b64encode(data.encode("utf-8")).decode("ascii") if data else ""
    return f"KPNF1\t{op}\t{key}\t{rc}\t{encoded}"


def bundle_from_rootfs(
    root: Path,
    *,
    fs_type: str = "cgroup2fs",
    kubelet: str = "Kubernetes v1.31.4",
    containerd: str = "containerd github.com/containerd/containerd v2.1.4 abc",
    kernel: str = "6.8.0-45-generic",
) -> str:
    """The bundle nodefacts-remote.sh would print for a host whose files are under `root`."""

    def cat(path: str) -> str:
        f = root / path.lstrip("/")
        return (
            kpnf_line("cat", path, 0, f.read_text(encoding="utf-8"))
            if f.is_file()
            else kpnf_line("cat", path, 1)
        )

    def ls(path: str) -> tuple[str, list[str]]:
        d = root / path.lstrip("/")
        if not d.is_dir():
            return kpnf_line("ls", path, 2, "ls: cannot access: No such file or directory"), []
        names = sorted(n.name for n in d.iterdir())
        return kpnf_line("ls", path, 0, "".join(f"{n}\n" for n in names)), names

    lines = [kpnf_line("stat", "/sys/fs/cgroup", 0, fs_type + "\n")]
    lines += [
        cat("/var/lib/kubelet/kubeadm-flags.env"),
        cat("/etc/default/kubelet"),
        cat("/var/lib/kubelet/config.yaml"),
    ]
    line, names = ls("/etc/kubernetes/manifests")
    lines.append(line)
    lines += [cat(f"/etc/kubernetes/manifests/{n}") for n in names if n.endswith((".yaml", ".yml", ".json"))]
    line, names = ls("/etc/cni/net.d")
    lines.append(line)
    first = next((n for n in names if n.endswith((".conf", ".conflist", ".json"))), None)
    if first:
        lines.append(cat(f"/etc/cni/net.d/{first}"))
    lines += [cat("/proc/sys/kernel/random/boot_id"), cat("/proc/modules"), cat("/etc/os-release")]
    lines.append(kpnf_line("cmd", "uname_r", 0, kernel + "\n"))
    lines.append(kpnf_line("cmd", "kubelet_version", 0, kubelet + "\n"))
    lines.append(kpnf_line("cmd", "containerd_version", 0, containerd + "\n"))
    return "\n".join(lines) + "\n"


def test_vm_bundle_matches_the_agents_golden_record() -> None:
    """Same files, same parsing and redaction as the agent (agent/internal/facts golden record)."""
    golden = json.loads((AGENT_TESTDATA / "golden" / "nodefacts-cp-v2.json").read_text(encoding="utf-8"))
    facts, notes = tool.nodefacts_from_vm_bundle(
        bundle_from_rootfs(AGENT_TESTDATA / "rootfs" / "cp-v2"), "kp-control-plane", golden["collected_at"]
    )
    got = facts.to_dict()
    assert got["source"] == "vm-ssh"
    assert notes == []
    for key in ("cgroup", "runtime", "kernel", "boot_id", "kubelet", "static_pods", "cni", "kernel_modules"):
        assert got[key] == golden[key], key
    # The agent reads the OS image from node status; the fixture tree has no /etc/os-release.
    assert got["os_image"] is None


def test_vm_bundle_versions_cgroup_v1_and_unknowns() -> None:
    root_lines = [
        kpnf_line("stat", "/sys/fs/cgroup", 0, "tmpfs\n"),
        kpnf_line(
            "cat",
            "/var/lib/kubelet/kubeadm-flags.env",
            0,
            'KUBELET_KUBEADM_ARGS="--container-runtime-endpoint=unix:///run/containerd/containerd.sock '
            "--pod-infra-container-image=registry.k8s.io/pause:3.10 --register-schedulable=true "
            '--bootstrap-kubeconfig=/etc/kubernetes/bootstrap-kubelet.conf"\n',
        ),
        kpnf_line("cat", "/etc/default/kubelet", 1),
        kpnf_line(
            "cat",
            "/var/lib/kubelet/config.yaml",
            0,
            "apiVersion: kubelet.config.k8s.io/v1beta1\nkind: KubeletConfiguration\ncgroupDriver: systemd\n",
        ),
        kpnf_line("ls", "/etc/kubernetes/manifests", 0, ""),
        kpnf_line("ls", "/etc/cni/net.d", 2, "ls: cannot access: No such file or directory"),
        kpnf_line("cat", "/etc/os-release", 0, 'NAME="Ubuntu"\nPRETTY_NAME="Ubuntu 22.04.5 LTS"\n'),
        kpnf_line("cmd", "uname_r", 0, "6.8.0-1041-azure\n"),
        kpnf_line("cmd", "kubelet_version", 0, "Kubernetes v1.33.13\n"),
        kpnf_line("cmd", "containerd_version", 0, "containerd github.com/containerd/containerd 1.7.27\n"),
        "garbage line",
        "KPNF1\tcat\t/x\tnot-a-number\t",
        "KPNF1\tcat\t/y\t0\t!!!not-base64",
    ]
    facts, _ = tool.nodefacts_from_vm_bundle("\n".join(root_lines), VM_CP, "2026-12-24T10:00:00Z")
    assert (facts.cgroup.fs_type, facts.cgroup.version) == ("tmpfs", "v1")
    assert (facts.runtime.name, facts.runtime.version) == ("containerd", "1.7.27")
    assert facts.kernel == "6.8.0-1041-azure"
    assert facts.os_image == "Ubuntu 22.04.5 LTS"
    assert facts.kubelet.version == "v1.33.13"
    assert facts.kubelet.flags == (
        "--container-runtime-endpoint=unix:///run/containerd/containerd.sock",
        "--pod-infra-container-image=registry.k8s.io/pause:3.10",
        "--register-schedulable=true",
        f"--bootstrap-kubeconfig={REDACTED}",
    )
    # /etc/default/kubelet is absent (rc 1): one item, from kubeadm-flags.env, redacted the same way.
    assert facts.kubelet.flag_files == (FlagFile(KUBEADM_ENV, "KUBELET_KUBEADM_ARGS", facts.kubelet.flags),)
    assert facts.kubelet.config == {
        "apiVersion": "kubelet.config.k8s.io/v1beta1",
        "kind": "KubeletConfiguration",
        "cgroupDriver": "systemd",
    }
    assert facts.static_pods == ()
    assert facts.cni.config_files == ()
    # Not in the bundle: unknown (null), never empty.
    assert facts.boot_id is None
    assert facts.kernel_modules is None


def test_vm_bundle_missing_commands_leave_versions_unknown() -> None:
    text = "\n".join(
        [kpnf_line("stat", "/sys/fs/cgroup", 0, "cgroup2fs"), kpnf_line("cmd", "kubelet_version", 127)]
    )
    facts, _ = tool.nodefacts_from_vm_bundle(text, VM_CP, "2026-12-24T10:00:00Z")
    assert facts.kubelet.version is None
    assert facts.kubelet.flags is None  # no kubelet env file in the bundle: unknown
    assert facts.kubelet.flag_files is None  # and so is where they come from
    assert (facts.runtime.name, facts.runtime.version) == (None, None)
    assert facts.static_pods is None


def test_vm_bundle_without_lines_is_an_error() -> None:
    with pytest.raises(tool.CollectionError):
        tool.nodefacts_from_vm_bundle(
            "ssh: connect to host x port 22: timed out\n", VM_CP, "2026-12-24T10:00:00Z"
        )


def write_nodefacts_file(path: Path, *names: str, source: str = "vm-ssh") -> Path:
    lines = []
    for name in names:
        facts, _ = tool.nodefacts_from_vm_bundle(
            bundle_from_rootfs(AGENT_TESTDATA / "rootfs" / "cp-v2"), name, "2026-12-24T10:00:00Z"
        )
        record = facts.to_dict()
        record["source"] = source
        # An unredacted value: --nodefacts-file must redact again before writing. It goes into the
        # last assignment too, so that kubelet.flag_files still concatenates to kubelet.flags.
        record["kubelet"]["flags"] = [*record["kubelet"]["flags"], "--tls-private-key-file=/etc/x.key"]
        record["kubelet"]["flag_files"][-1]["flags"].append("--tls-private-key-file=/etc/x.key")
        lines.append(json.dumps(record))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_nodefacts_file_end_to_end(tmp_path: Path) -> None:
    facts_file = write_nodefacts_file(
        tmp_path / "nodefacts.jsonl", "kubepulse-calico-rr-control-plane", "kubepulse-t2-s9-w9"
    )
    fake = FakeCluster()
    code, out = run(tmp_path, fake, "--nodefacts-file", str(facts_file))
    assert code == 0
    assert fake.docker_calls() == []
    snap = load_snapshot(out)  # what `kubepulse snapshot validate` does
    facts = snap.nodefacts_by_node
    assert sorted(facts) == ["kubepulse-calico-rr-control-plane", "kubepulse-t2-s9-w9"]
    cp = facts["kubepulse-calico-rr-control-plane"]
    assert cp.source == "vm-ssh"
    assert cp.kubelet.flags is not None
    assert f"--tls-private-key-file={REDACTED}" in cp.kubelet.flags
    assert cp.kubelet.flag_files is not None
    assert cp.kubelet.flag_files[-1].flags[-1] == f"--tls-private-key-file={REDACTED}"
    assert "/etc/x.key" not in (out / "nodefacts.jsonl").read_text(encoding="utf-8")
    assert "nodefacts: record for kubepulse-t2-s9-w9 has no matching Node object" in snap.meta.warnings
    assert (
        "nodefacts: node kubepulse-calico-rr-worker has no record in the nodefacts file" in snap.meta.warnings
    )


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json\n", "not a JSON object"),
        ('{"format": "kubepulse-nodefacts/v1", "source": "vm-ssh"}\n', "without node"),
        ('{"format": "kubepulse-nodefacts/v2", "node": "n", "source": "vm-ssh"}\n', ""),
        ('{"node": "n", "source": "laptop"}\n', "unknown nodefacts source"),
        ('{"node": "n", "source": "vm-ssh"}\n{"node": "n", "source": "vm-ssh"}\n', "a second record"),
    ],
)
def test_nodefacts_file_rejects_bad_records(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str, message: str
) -> None:
    facts_file = tmp_path / "nodefacts.jsonl"
    facts_file.write_text(content, encoding="utf-8")
    fake = FakeCluster()
    code, out = run(tmp_path, fake, "--nodefacts-file", str(facts_file))
    assert code == 1
    assert message in capsys.readouterr().err
    assert fake.calls == []  # checked before any kubectl call
    assert not out.exists() or not any(out.iterdir())


def test_nodefacts_file_and_kind_cluster_are_exclusive(tmp_path: Path) -> None:
    facts_file = write_nodefacts_file(tmp_path / "nodefacts.jsonl", "kubepulse-calico-rr-worker")
    with pytest.raises(SystemExit) as excinfo:
        tool.main(
            [
                "--context",
                CONTEXT,
                "--out",
                str(tmp_path / "s"),
                "--kind-cluster",
                CLUSTER,
                "--nodefacts-file",
                str(facts_file),
            ],
            runner=FakeCluster(),
        )
    assert excinfo.value.code == 2


def test_missing_nodefacts_file_exits_1(tmp_path: Path) -> None:
    code, _ = run(tmp_path, FakeCluster(), "--nodefacts-file", str(tmp_path / "absent.jsonl"))
    assert code == 1


# ---------------------------------------------------------------- plain-Python run without PyYAML

PLAIN_PYTHON_PROBE = textwrap.dedent(
    """
    import importlib.util, json, sys

    class Block:
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in {"yaml", "_yaml", "pytest"}:
                raise ImportError("blocked: " + name)
            return None

    sys.meta_path.insert(0, Block())
    tool_path, data_dir, out = sys.argv[1:4]
    spec = importlib.util.spec_from_file_location("snapshot_tool", tool_path)
    tool = importlib.util.module_from_spec(spec)
    sys.modules["snapshot_tool"] = tool
    spec.loader.exec_module(tool)
    kubectl = json.load(open(data_dir + "/kubectl.json", encoding="utf-8"))
    docker = json.load(open(data_dir + "/docker.json", encoding="utf-8"))

    def runner(argv, timeout):
        argv = list(argv)
        if argv[0] == "kubectl":
            verb = argv[3]
            if verb == "version":
                return tool.CommandResult(0, json.dumps(kubectl["version"]), "")
            if verb == "api-resources":
                return tool.CommandResult(0, "\\n".join(kubectl["api_resources"]), "")
            body = kubectl["get"].get(argv[4], {"apiVersion": "v1", "kind": "List", "items": []})
            return tool.CommandResult(0, json.dumps(body), "")
        if argv[1] == "ps":
            return tool.CommandResult(0, "\\n".join(docker["containers"]), "")
        node = docker["containers"][argv[2]]
        cmd = argv[3:]
        if cmd[0] == "stat":
            return tool.CommandResult(0, node["cgroup_fs"], "")
        if cmd[0] == "ls":
            names = node["dirs"].get(cmd[2])
            if names is None:
                return tool.CommandResult(2, "", "No such file")
            return tool.CommandResult(0, "\\n".join(names), "")
        content = node["files"].get(cmd[1])
        if content is None:
            return tool.CommandResult(1, "", "No such file")
        return tool.CommandResult(0, content, "")

    argv = ["--context", "kind-x", "--out", out, "--kind-cluster", "kubepulse-calico-rr"]
    code = tool.main(argv, runner=runner)
    sys.exit(code)
    """
)


def test_tool_runs_with_plain_python_and_no_pyyaml(tmp_path: Path) -> None:
    out = tmp_path / "snap"
    result = subprocess.run(  # noqa: S603 - fixed argv, current interpreter
        [
            sys.executable,
            "-I",
            "-c",
            PLAIN_PYTHON_PROBE,
            str(TESTBED_SNAPSHOT),
            str(DATA_DIR / "testbed"),
            str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    snap = load_snapshot(out)
    assert len(snap.nodefacts) == 2
    cp = snap.nodefacts_by_node["kubepulse-calico-rr-control-plane"]
    # Without PyYAML the kubelet config and YAML static pods are unknown (None, not empty).
    assert cp.kubelet.config is None
    assert cp.static_pods is None
    assert snap.nodefacts_by_node["kubepulse-calico-rr-worker"].static_pods == ()
    assert cp.kubelet.flags is not None
    assert any("kubelet config not parsed" in w for w in snap.meta.warnings)
    assert CANARY_PREFIX not in all_text(out)
