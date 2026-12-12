#!/usr/bin/env python3
"""Snapshot tool v1: write a `kubepulse-snapshot/v1` directory of a cluster (read-only).

Usage:
  python3 testbed/snapshot.py --context CTX --out DIR [--kind-cluster NAME]
                              [--kubectl BIN] [--docker BIN] [--workers N] [--request-timeout S]

What it does (docs/specs/data-formats.md §1 and §2):
  1. `kubectl --context CTX version -o json` for the server version.
  2. `kubectl --context CTX api-resources --verbs=list -o name` for discovery.
  3. `kubectl --context CTX get RESOURCE -A -o json --chunk-size=500` for every listable resource
     that is not excluded. Excluded resources (Secrets, Events, Leases, Endpoints, EndpointSlices,
     ControllerRevisions, ComponentStatuses, metrics.k8s.io) are never requested at all.
  4. Each response is reduced in memory (kubepulse.snapshot.reduce) before anything touches disk.
  5. With --kind-cluster NAME: node facts from read-only `docker exec` commands (`cat`, `stat`,
     `ls`) in the cluster's node containers, plus Node status. Flag values that name keys, certs or
     tokens are redacted before writing.
  6. kubepulse.snapshot.writer writes meta.json, objects.jsonl and nodefacts.jsonl.

Every kubectl call pins `--context CTX`. Forbidden or failed resources become `warnings` in
meta.json (a short classification only, never raw error text). The kube context name is stored
only as `context_sha256_12`.

Exit codes: 0 written; 1 collection failed (API server unreachable, discovery failed);
2 usage error or the output directory already holds a snapshot.
On success, one JSON line goes to stdout: {"id", "out", "objects", "nodefacts", "warnings"}.

Standard library only (Python 3.9+): it imports kubepulse.snapshot from ../core. PyYAML is optional
and only used to parse the kubelet config and static pod manifests for node facts.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_CORE = Path(__file__).resolve().parent.parent / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

from kubepulse.snapshot import formats  # noqa: E402
from kubepulse.snapshot.nodefacts import (  # noqa: E402
    CgroupFacts,
    CniFacts,
    KubeletFacts,
    NodeFacts,
    StaticPodFacts,
    normalize_flags,
    parse_runtime_version,
)
from kubepulse.snapshot.reduce import reduce_objects  # noqa: E402
from kubepulse.snapshot.writer import write_snapshot  # noqa: E402

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

# The only commands this tool may run. Anything else is a bug and raises before running.
KUBECTL_VERBS = frozenset({"version", "api-resources", "get"})
DOCKER_SUBCOMMANDS = frozenset({"ps", "exec"})
DOCKER_EXEC_COMMANDS = frozenset({"cat", "stat", "ls"})

KIND_CLUSTER_LABEL = "io.x-k8s.kind.cluster"
CNI_CONFIG_SUFFIXES = (".conf", ".conflist", ".json")
KUBELET_ENV_FILES = ("/var/lib/kubelet/kubeadm-flags.env", "/etc/default/kubelet")
KUBELET_ENV_VARS = ("KUBELET_KUBEADM_ARGS", "KUBELET_EXTRA_ARGS")
KUBELET_CONFIG_FILE = "/var/lib/kubelet/config.yaml"
STATIC_POD_DIR = "/etc/kubernetes/manifests"
CNI_DIR = "/etc/cni/net.d"
_SAFE_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_KIND_CLUSTER_NAME = re.compile(r"^[a-z0-9][a-z0-9.-]*$")


class CollectionError(Exception):
    """The snapshot cannot be taken (for example, the API server is unreachable)."""


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


# A runner executes one argv (no shell) and returns its result. Tests inject a fake one.
Runner = Callable[[Sequence[str], float], CommandResult]


def subprocess_runner(argv: Sequence[str], timeout: float) -> CommandResult:
    """Run argv without a shell, capturing UTF-8 output."""
    try:
        proc = subprocess.run(  # noqa: S603 - argv list, no shell; commands are allowlisted by callers
            list(argv),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return CommandResult(127, "", f"{argv[0]}: command not found")
    except subprocess.TimeoutExpired:
        return CommandResult(124, "", f"{argv[0]}: timed out after {timeout:.0f}s")
    return CommandResult(proc.returncode, proc.stdout, proc.stderr)


@dataclass
class Options:
    context: str
    out: Path
    kind_cluster: str | None = None
    kubectl: str = "kubectl"
    docker: str = "docker"
    workers: int = 4
    request_timeout_s: int = 60


@dataclass
class Collected:
    objects: list[dict[str, Any]] = field(default_factory=list)
    resource_counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def classify_failure(result: CommandResult) -> str:
    """A short, content-free reason for a failed kubectl call (raw stderr is never stored)."""
    text = result.stderr.lower()
    if "forbidden" in text:
        return "forbidden"
    if "methodnotallowed" in text or "method not allowed" in text:
        return "not listable"
    if "could not find the requested resource" in text or "notfound" in text or "not found" in text:
        return "not found"
    if result.returncode == 124 or "timeout" in text or "deadline exceeded" in text:
        return "timeout"
    if "unable to connect" in text or "connection refused" in text:
        return "unreachable"
    return f"failed (exit {result.returncode})"


def _first_line(text: str, limit: int = 300) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    return line[:limit]


class Tools:
    """kubectl and docker behind allowlists, with the context pinned on every kubectl call."""

    def __init__(self, options: Options, runner: Runner) -> None:
        self.options = options
        self.runner = runner

    def kubectl(self, *args: str, timeout: float | None = None) -> CommandResult:
        if not args or args[0] not in KUBECTL_VERBS:
            raise RuntimeError(f"refusing kubectl {args[:1]}: only {sorted(KUBECTL_VERBS)} are allowed")
        if args[0] == "get" and (len(args) < 2 or formats.is_excluded_resource(args[1])):
            raise RuntimeError(f"refusing to request excluded resource {args[1:2]}")
        argv = [self.options.kubectl, "--context", self.options.context, *args]
        return self.runner(argv, timeout if timeout is not None else self.options.request_timeout_s + 30)

    def docker(self, *args: str) -> CommandResult:
        if not args or args[0] not in DOCKER_SUBCOMMANDS:
            raise RuntimeError(f"refusing docker {args[:1]}: only {sorted(DOCKER_SUBCOMMANDS)} are allowed")
        if args[0] == "exec" and (len(args) < 3 or args[2] not in DOCKER_EXEC_COMMANDS):
            raise RuntimeError(f"refusing docker exec {args[2:3]}: only {sorted(DOCKER_EXEC_COMMANDS)}")
        return self.runner([self.options.docker, *args], 60)


# ---------------------------------------------------------------- cluster objects


def server_version(tools: Tools) -> str:
    result = tools.kubectl("version", "-o", "json", f"--request-timeout={tools.options.request_timeout_s}s")
    try:
        version = json.loads(result.stdout)["serverVersion"]["gitVersion"] if result.stdout.strip() else None
    except (ValueError, KeyError, TypeError):
        version = None
    if not isinstance(version, str):
        detail = _first_line(result.stderr) or "no serverVersion in output"
        raise CollectionError(f"cannot read the server version ({classify_failure(result)}): {detail}")
    return version


def discover(tools: Tools) -> tuple[list[str], list[str]]:
    """Listable resources (`plural[.group]`) and discovery warnings."""
    result = tools.kubectl(
        "api-resources", "--verbs=list", "-o", "name", f"--request-timeout={tools.options.request_timeout_s}s"
    )
    resources = sorted({line.strip() for line in result.stdout.splitlines() if line.strip()})
    if not resources:
        detail = _first_line(result.stderr) or "empty output"
        raise CollectionError(f"api-resources failed ({classify_failure(result)}): {detail}")
    warnings = []
    if result.returncode != 0:
        warnings.append("api-resources: partial discovery (some API groups were unavailable)")
    return resources, warnings


def fetch(tools: Tools, resource: str) -> tuple[list[dict[str, Any]] | None, list[str]]:
    """Fetch and reduce one resource. Returns (reduced objects or None on failure, warnings)."""
    result = tools.kubectl(
        "get",
        resource,
        "-A",
        "-o",
        "json",
        "--chunk-size=500",
        f"--request-timeout={tools.options.request_timeout_s}s",
    )
    if result.returncode != 0:
        return None, [f"{resource}: {classify_failure(result)}"]
    try:
        document = json.loads(result.stdout)
    except ValueError:
        return None, [f"{resource}: invalid JSON output"]
    del result  # the raw response is never kept beyond this point
    reduction = reduce_objects([document])
    warnings = [f"{resource}: {w}" for w in reduction.warnings()]
    return reduction.objects, warnings


def collect_objects(tools: Tools, resources: Sequence[str]) -> Collected:
    collected = Collected()
    allowed = [r for r in resources if not formats.is_excluded_resource(r)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, tools.options.workers)) as pool:
        futures = {resource: pool.submit(fetch, tools, resource) for resource in allowed}
        for resource in allowed:
            objects, warnings = futures[resource].result()
            collected.warnings.extend(warnings)
            if objects is None:
                continue
            collected.resource_counts[resource] = len(objects)
            collected.objects.extend(objects)
    return collected


# ---------------------------------------------------------------- node facts (kind)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _load_yaml(text: str) -> Any:
    """Parse YAML if PyYAML is available, else JSON; None if neither works."""
    try:
        import yaml
    except ImportError:
        try:
            return json.loads(text)
        except ValueError:
            return None
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    # Normalize to JSON types (YAML can produce dates).
    return json.loads(json.dumps(value, default=str))


def parse_kubelet_env(text: str) -> list[str]:
    """Flags from kubeadm-flags.env / /etc/default/kubelet (`KUBELET_KUBEADM_ARGS="--a=b --c=d"`)."""
    flags: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
        if not match or match.group(1) not in KUBELET_ENV_VARS:
            continue
        try:
            unquoted = " ".join(shlex.split(match.group(2)))
            flags.extend(shlex.split(unquoted))
        except ValueError:
            continue
    return [f for f in normalize_flags(flags) if f.startswith("-")]


def parse_static_pod(document: Any) -> StaticPodFacts | None:
    """Component, image and flags of a static pod manifest (first container)."""
    if not isinstance(document, Mapping):
        return None
    metadata = _mapping(document.get("metadata"))
    containers = _mapping(document.get("spec")).get("containers")
    first = _mapping(containers[0]) if isinstance(containers, list) and containers else {}
    component = _mapping(metadata.get("labels")).get("component") or first.get("name") or metadata.get("name")
    parts = (first.get("command"), first.get("args"))
    tokens = [t for part in parts if isinstance(part, list) for t in part if isinstance(t, str)]
    flags = tuple(f for f in normalize_flags(tokens) if f.startswith("-"))
    image = first.get("image")
    return StaticPodFacts(
        component=component if isinstance(component, str) else None,
        image=image if isinstance(image, str) else None,
        flags=flags,
    )


def parse_cni_mtu(text: str) -> int | None:
    """The first integer `mtu` in a CNI .conf/.conflist (top level, then plugins in order)."""
    try:
        document = json.loads(text)
    except ValueError:
        return None
    if not isinstance(document, Mapping):
        return None
    candidates = [document, *[p for p in document.get("plugins") or [] if isinstance(p, Mapping)]]
    for candidate in candidates:
        mtu = candidate.get("mtu")
        if isinstance(mtu, int) and not isinstance(mtu, bool) and mtu > 0:
            return mtu
    return None


def _str(data: Mapping[str, Any], key: str) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) and value else None


def count_lines(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open("rb") as stream:
        return sum(1 for _ in stream)


def parse_kernel_modules(text: str) -> tuple[str, ...]:
    return tuple(sorted({line.split()[0] for line in text.splitlines() if line.split()}))


def cgroup_version(fs_type: str | None) -> str | None:
    return {"cgroup2fs": "v2", "tmpfs": "v1"}.get(fs_type or "")


class NodeProbe:
    """Read-only facts from one kind node container."""

    def __init__(self, tools: Tools, container: str) -> None:
        self.tools = tools
        self.container = container
        self.notes: list[str] = []

    def run(self, *command: str) -> CommandResult:
        return self.tools.docker("exec", self.container, *command)

    def read(self, path: str) -> str | None:
        result = self.run("cat", path)
        return result.stdout if result.returncode == 0 else None

    def list_dir(self, path: str) -> list[str] | None:
        """File names in a directory; [] if it does not exist; None if the listing failed."""
        result = self.run("ls", "-1", path)
        if result.returncode != 0:
            return [] if "no such file" in result.stderr.lower() else None
        return sorted(n.strip() for n in result.stdout.splitlines() if _SAFE_FILE_NAME.match(n.strip()))

    def kubelet_flags(self) -> tuple[str, ...] | None:
        texts = [t for t in (self.read(p) for p in KUBELET_ENV_FILES) if t is not None]
        if not texts:
            return None
        return tuple(flag for text in texts for flag in parse_kubelet_env(text))

    def kubelet_config(self) -> dict[str, Any] | None:
        text = self.read(KUBELET_CONFIG_FILE)
        config = _load_yaml(text) if text is not None else None
        if text is not None and config is None:
            self.notes.append("kubelet config not parsed (needs PyYAML)")
        return dict(config) if isinstance(config, Mapping) else None

    def static_pods(self) -> tuple[StaticPodFacts, ...] | None:
        """Static pods; () if there are none; None (unknown) if any manifest could not be read."""
        names = self.list_dir(STATIC_POD_DIR)
        if names is None:
            return None
        pods: list[StaticPodFacts] = []
        for name in names:
            if not name.endswith((".yaml", ".yml", ".json")):
                continue
            text = self.read(f"{STATIC_POD_DIR}/{name}")
            pod = parse_static_pod(_load_yaml(text)) if text is not None else None
            if pod is None:
                # A partial list would hide flags from flag_removed; report the facts as unknown.
                self.notes.append(f"static pod {name} not parsed (needs PyYAML); static_pods unknown")
                return None
            pods.append(pod)
        return tuple(sorted(pods, key=lambda p: (p.component or "", p.image or "")))

    def cni(self) -> CniFacts:
        names = self.list_dir(CNI_DIR)
        if names is None:
            return CniFacts()
        # Only CNI config files are listed or read; other files there (such as calico-kubeconfig,
        # which holds a token) are never opened.
        configs = [n for n in names if n.endswith(CNI_CONFIG_SUFFIXES)]
        mtu = None
        if configs:
            text = self.read(f"{CNI_DIR}/{configs[0]}")
            mtu = parse_cni_mtu(text) if text is not None else None
        return CniFacts(config_files=tuple(configs), mtu=mtu)

    def facts(self, node: Mapping[str, Any] | None, collected_at: str) -> NodeFacts:
        stat = self.run("stat", "-fc", "%T", "/sys/fs/cgroup")
        fs_type = (stat.stdout.strip() or None) if stat.returncode == 0 else None
        boot_id = self.read("/proc/sys/kernel/random/boot_id")
        modules = self.read("/proc/modules")
        info = _mapping(_mapping(node.get("status") if node else None).get("nodeInfo"))
        return NodeFacts(
            node=self.container,
            source="kind-docker-exec",
            collected_at=collected_at,
            cgroup=CgroupFacts(fs_type=fs_type, version=cgroup_version(fs_type)),
            runtime=parse_runtime_version(_str(info, "containerRuntimeVersion")),
            kernel=_str(info, "kernelVersion"),
            os_image=_str(info, "osImage"),
            boot_id=(boot_id.strip() or None) if boot_id is not None else None,
            kubelet=KubeletFacts(
                version=_str(info, "kubeletVersion"),
                config=self.kubelet_config(),
                flags=self.kubelet_flags(),
            ),
            static_pods=self.static_pods(),
            cni=self.cni(),
            kernel_modules=parse_kernel_modules(modules) if modules is not None else None,
        )


def kind_containers(tools: Tools, cluster: str) -> list[str] | None:
    result = tools.docker("ps", "--filter", f"label={KIND_CLUSTER_LABEL}={cluster}", "--format", "{{.Names}}")
    if result.returncode != 0:
        return None
    return sorted({n.strip() for n in result.stdout.splitlines() if n.strip()})


def collect_nodefacts(
    tools: Tools, cluster: str, nodes: Mapping[str, Mapping[str, Any]], collected_at: str
) -> tuple[list[NodeFacts], list[str]]:
    containers = kind_containers(tools, cluster)
    if containers is None:
        return [], [f"nodefacts: docker ps failed for kind cluster {cluster}"]
    if not containers:
        return [], [f"nodefacts: no node containers for kind cluster {cluster}"]
    warnings: list[str] = []
    probes = [NodeProbe(tools, c) for c in containers]
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, tools.options.workers)) as pool:
        futures = [pool.submit(p.facts, nodes.get(p.container), collected_at) for p in probes]
        facts = [f.result() for f in futures]
    for probe in probes:
        if probe.container not in nodes:
            warnings.append(f"nodefacts: container {probe.container} has no matching Node object")
        warnings.extend(f"nodefacts[{probe.container}]: {note}" for note in sorted(set(probe.notes)))
    return facts, warnings


# ---------------------------------------------------------------- orchestration


def take_snapshot(
    options: Options, runner: Runner = subprocess_runner, clock: Callable[[], str] = formats.utc_now
) -> dict[str, Any]:
    """Collect, reduce and write a snapshot. Returns meta.json. Raises CollectionError, FileExistsError.

    `clock` gives `collected_at`. NodeFacts records carry it (data-formats §2) and the snapshot id
    hashes nodefacts.jsonl, so two snapshots with node facts taken at different times differ in id.
    """
    if options.kind_cluster is not None and not _KIND_CLUSTER_NAME.match(options.kind_cluster):
        raise CollectionError(f"invalid kind cluster name {options.kind_cluster!r}")
    if (options.out / formats.META_FILE).exists() or (options.out / formats.OBJECTS_FILE).exists():
        raise FileExistsError(f"{options.out} already contains a snapshot")
    tools = Tools(options, runner)
    collected_at = clock()
    version = server_version(tools)
    resources, warnings = discover(tools)
    collected = collect_objects(tools, resources)
    warnings.extend(collected.warnings)
    if "nodes" not in collected.resource_counts:
        warnings.append("nodes: not collected; node_versions is empty")

    nodefacts: list[NodeFacts] = []
    if options.kind_cluster:
        nodes = {
            o["metadata"]["name"]: o
            for o in collected.objects
            if o.get("kind") == "Node" and o.get("apiVersion") == "v1"
        }
        nodefacts, fact_warnings = collect_nodefacts(tools, options.kind_cluster, nodes, collected_at)
        warnings.extend(fact_warnings)

    return write_snapshot(
        options.out,
        collected.objects,
        source="kubectl",
        nodefacts=nodefacts or None,
        collected_at=collected_at,
        server_version=version,
        context=options.context,
        resource_counts=collected.resource_counts,
        warnings=warnings,
    )


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="snapshot.py", description="Take a kubepulse-snapshot/v1 of a cluster with kubectl (read-only)."
    )
    parser.add_argument("--context", required=True, help="kube context; pinned on every kubectl call")
    parser.add_argument("--out", required=True, type=Path, help="output directory (must not hold a snapshot)")
    parser.add_argument(
        "--kind-cluster", help="kind cluster name: collect node facts with read-only docker exec"
    )
    parser.add_argument("--kubectl", default="kubectl", help="kubectl binary (default: kubectl)")
    parser.add_argument("--docker", default="docker", help="docker binary (default: docker)")
    parser.add_argument("--workers", type=int, default=4, help="parallel kubectl/docker calls (default: 4)")
    parser.add_argument("--request-timeout", type=int, default=60, help="kubectl request timeout in seconds")
    args = parser.parse_args(argv)
    if not args.context.strip():
        parser.error("--context must not be empty")
    return args


def main(
    argv: Sequence[str] | None = None,
    runner: Runner = subprocess_runner,
    clock: Callable[[], str] = formats.utc_now,
) -> int:
    args = parse_args(argv)
    options = Options(
        context=args.context,
        out=args.out,
        kind_cluster=args.kind_cluster,
        kubectl=args.kubectl,
        docker=args.docker,
        workers=args.workers,
        request_timeout_s=args.request_timeout,
    )
    try:
        meta = take_snapshot(options, runner, clock)
    except FileExistsError as exc:
        print(f"snapshot.py: {exc}", file=sys.stderr)  # noqa: T201
        return EXIT_USAGE
    except CollectionError as exc:
        print(f"snapshot.py: {exc}", file=sys.stderr)  # noqa: T201
        return EXIT_FAILED
    objects = count_lines(options.out / formats.OBJECTS_FILE)
    nodefacts = count_lines(options.out / formats.NODEFACTS_FILE)
    print(  # noqa: T201
        f"snapshot.py: {meta['id']}: {objects} objects, {nodefacts} nodefacts, "
        f"{len(meta['warnings'])} warnings -> {options.out}",
        file=sys.stderr,
    )
    summary = {
        "id": meta["id"],
        "out": str(options.out),
        "objects": objects,
        "nodefacts": nodefacts,
        "warnings": len(meta["warnings"]),
    }
    print(json.dumps(summary, sort_keys=True))  # noqa: T201
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
