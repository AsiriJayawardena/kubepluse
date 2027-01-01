"""One kind cluster with KubePulse in it, for the live runs of E3 (experiments/e3/live.py).

Every step is one method. All clusters are throwaway sandbox clusters named like those of the judge
(`kubepulse-<profile>-fix<lane>`), so the nodes have the names that a stored cluster has when a change is
tried. Each has a kubeconfig of its own under `.cache/e3-live/`, which knows no other cluster. The scripts
check the context themselves (testbed/lib.sh, require_sandbox_context), and every kubectl call here names it.

What is the same in every run:
- KubePulse is installed from the chart of this working tree before the apps are there, so that its journal
  has seen them from the start.
- KubePulse and the model server stay off the last worker (it is cordoned while they start), because one
  case switches that node off.
- The model file is copied into the node instead of being downloaded in every run. The chart's own check of
  its sha256 finds it there and leaves the download out.
- For the upgrade problems KubePulse is removed before the nodes are emptied. It has finished by then, and
  moving it from node to node would only disturb the check of the app.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import yaml

from experiments.common.gates import gate_sandbox_context
from experiments.e3.judge import PROFILE, load_tool
from experiments.e3.session import REPO, Case, RefusedError

sys.path.insert(0, str(REPO / "testbed"))
from kpclient import Api, Wrong, must, wait

SYSTEM: Final = "kubepulse-system"
# Ctrl+C is for live.py alone: it lets the run end. The programs that it started must not get it.
OWN_SESSION: Final = os.name != "nt"
MODELS_DIR: Final = "/var/local/kp-e3-models"
STORAGE: Final = "kp-e3-models"
HEALTHY_S: Final = 60  # how long the app is healthy before the change (case.yaml, live.before)
STILL_BROKEN_S: Final = 300  # how long a problem without a fix is watched afterwards
CHECK_S: Final = 90  # one check, as in scenarios/remediate.sh
SETTING: Final = re.compile(r"^(REM_\w+)=(\w+)$", re.MULTILINE)
# What the approval page shows of a change starts like this. The stand-in finds the planted one by it.
TITLES: Final = {
    "rollback_change": r"^Undo the change",
    "previous_revision": r"^Go back to",
    "restart_workload": r"^Restart ",
    "raise_memory_limit": r"^Raise the memory limit",
    "scale_out": r"^Run \d+ copies",
    "relax_pdb": r"^Let PodDisruptionBudget",
}
# The objects whose desired state is compared before a change and after its undo. Pods, ReplicaSets and what
# KubePulse writes for itself are left out.
COMPARED: Final = (
    "deployments.apps,statefulsets.apps,daemonsets.apps,cronjobs.batch,services,configmaps,"
    "networkpolicies.networking.k8s.io,poddisruptionbudgets.policy,horizontalpodautoscalers.autoscaling,"
    "validatingwebhookconfigurations.admissionregistration.k8s.io,"
    "mutatingwebhookconfigurations.admissionregistration.k8s.io"
)


def bash() -> str:
    return shutil.which("bash") or "bash"


class NotSeen(Exception):
    """KubePulse did not report the problem in the time that the case gives it."""


class LiveCluster:
    def __init__(
        self,
        case: Case,
        config: Mapping[str, Any],
        folder: Path,
        *,
        models: Path | None,
        lane: int = 1,
        planted: Mapping[str, Any] | None = None,
    ) -> None:
        text = (case.scenario / "scenario.env").read_text(encoding="utf-8")
        self.profile = PROFILE.findall(text)[0]
        self.case, self.config, self.folder, self.models, self.planted = case, config, folder, models, planted
        self.name = f"kubepulse-{self.profile}-fix{lane}"
        self.context = f"kind-{self.name}"
        gate = gate_sandbox_context(REPO, mutating=True, context=self.context)
        if not gate.passed:
            raise RefusedError(gate.detail)
        self.port = 18200 + lane
        self.own = REPO / ".cache" / "e3-live" / self.name
        hooks = case.scenario / "remediate"
        rules = hooks / "remediate.env"
        self.rules = dict(SETTING.findall(rules.read_text(encoding="utf-8"))) if rules.is_file() else {}
        self.hooks = hooks
        self.token = secrets.token_urlsafe(32)
        self.api = Api(f"http://127.0.0.1:{self.port}", self.token)
        self._forward: subprocess.Popen[bytes] | None = None
        self._forwarding = threading.Event()
        self._app_first = bool((planted or {}).get("app_first"))
        self._tool = load_tool()
        self._assessment, self._assess_again = "", 0.0
        self.env = {
            **os.environ,
            "KP_CLUSTER_SUFFIX": f"fix{lane}",
            "KUBECONFIG": str(self.own / "kubeconfig"),
            "KP_RUN_DIR": folder.as_posix(),
            "KP_MODE": "fault",
            "KP_WITHOUT_KUBEPULSE": "1",  # the case's setup does not install it; this class does
            "KUBEPULSE_DASHBOARD_TOKEN": self.token,
        }

    # ------------------------------------------------ tools

    def sh(self, script: Path, *args: str, log: str, limit: float = 2400, **env: str) -> int:
        """The exit code of one of our scripts; its words are in `logs/<log>.log`."""
        path = self.folder / "logs" / f"{log}.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("ab") as out:
            done = subprocess.run(  # noqa: S603 - our own scripts
                [bash(), script.as_posix(), *args],
                cwd=REPO,
                env={**self.env, **env},
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=limit,
                check=False,
                start_new_session=OWN_SESSION,
            )
        return done.returncode

    def need(self, script: Path, *args: str, log: str, **env: str) -> None:
        code = self.sh(script, *args, log=log, **env)
        must(code == 0, f"{script.name} ended with {code} (logs/{log}.log)")

    def kubectl(self, *args: str, stdin: str | None = None, limit: float = 300) -> str:
        done = subprocess.run(  # noqa: S603 - fixed program, arguments without a shell
            ["kubectl", "--context", self.context, *args],  # noqa: S607
            env=self.env,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=limit,
            check=False,
            start_new_session=OWN_SESSION,
        )
        must(done.returncode == 0, f"kubectl {' '.join(args[:4])}: {done.stderr.strip()[:300]}")
        return done.stdout

    def docker(self, *args: str) -> str:
        done = subprocess.run(  # noqa: S603
            ["docker", *args],  # noqa: S607
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        must(done.returncode == 0, f"docker {' '.join(args[:3])}: {done.stderr.strip()[:300]}")
        return done.stdout

    def _hook(self, name: str, own: str) -> Path:
        path = self.hooks / name
        return path if path.is_file() else self.case.scenario / own

    # ------------------------------------------------ the cluster and KubePulse

    def exists(self) -> bool:
        nodes = self.docker("ps", "-a", "--filter", f"label=io.x-k8s.kind.cluster={self.name}", "-q")
        return bool(nodes.strip())

    def up(self) -> None:
        """The cluster, KubePulse and the model (or the stand-in for a planted pick)."""
        shutil.rmtree(self.own, ignore_errors=True)
        self.own.mkdir(parents=True, mode=0o700)
        (self.folder / "artifacts").mkdir(parents=True, exist_ok=True)
        self.need(REPO / "testbed/up.sh", self.profile, log="up")
        if self._app_first:
            self.need(self._hook("setup.sh", "setup.sh"), log="setup")
        workers = self._workers()
        self.kubectl("cordon", workers[-1])
        self.need(REPO / "hack/images.sh", self.context, log="images")
        lists = self.case.doc["live"]["operator_lists"]
        if not self._app_first:  # its setup has made them
            for namespace in lists["namespaces"]:  # the chart puts a Role into each
                self.kubectl("create", "namespace", namespace)
        values = self._values(lists)
        if self.planted is None:
            self._bring_model(workers[0])
        else:
            pick = str(self.planted.get("title") or TITLES[self.planted["action"]])
            self.need(REPO / "testbed/llm-stub/up.sh", self.context, log="stand-in", KP_STUB_PICK=pick)
        file = self.folder / "values.yaml"
        file.write_text(yaml.safe_dump(values), encoding="utf-8")
        install = (self.context, "--dashboard-token")
        self.need(
            REPO / "hack/install.sh",
            "install",
            *install,
            log="install",
            KUBEPULSE_EXTRA_VALUES=file.as_posix(),
        )
        parts = ["deploy/kubepulse-core", "deploy/kubepulse-fixer"]
        parts += ["deploy/kubepulse-llm"] if self.planted is None else []
        for part in parts:
            self.kubectl("-n", SYSTEM, "rollout", "status", part, "--timeout=900s", limit=960)
        self.kubectl("uncordon", workers[-1])
        self.kubectl("-n", "kubepulse-agent", "rollout", "status", "ds/kubepulse-agent", "--timeout=300s")
        self._start_forward()
        wait("core answers", lambda: self.api.request("GET", "/fix-policy")[0] == 200, 180)
        wait("the fixer is ready", lambda: self.api.get("/fix-policy")["fixer"]["ready"], 180)

    def _workers(self) -> list[str]:
        nodes = json.loads(self.kubectl("get", "nodes", "-o", "json"))["items"]
        role = "node-role.kubernetes.io/control-plane"
        return sorted(n["metadata"]["name"] for n in nodes if role not in n["metadata"].get("labels", {}))

    def _values(self, lists: Mapping[str, Any]) -> dict[str, Any]:
        objects = []
        for named in lists["objects"]:
            api_version, kind, namespace, name = named.rsplit("/", 3)
            objects.append({"apiVersion": api_version, "kind": kind, "namespace": namespace, "name": name})
        remediation: dict[str, Any] = {
            "mode": "advise",
            "fix": {
                "enabled": True,
                "namespaces": list(lists["namespaces"]),
                "objects": objects,
                "model": True,
            },
        }
        if self.planted is None:
            remediation["localModel"] = {
                "enabled": True,
                "preset": self.config["models"]["main"]["chart_preset"],
                "timeoutSeconds": self.config["sampling"]["timeout_s"],
                "storage": {"storageClass": STORAGE},
            }
        else:
            stub = yaml.safe_load((REPO / "testbed/llm-stub/values.yaml").read_text(encoding="utf-8"))
            remediation["provider"] = stub["remediation"]["provider"]
        return {"remediation": remediation}

    def _bring_model(self, node: str) -> None:
        """The model file, on a volume of this node that the chart's claim binds to."""
        if self.models is None:
            raise RefusedError("a live run needs the folder with the model file (--models)")
        model = self.config["models"]["main"]
        self.docker("exec", node, "mkdir", "-p", MODELS_DIR)
        self.docker("cp", str(self.models / model["file"]), f"{node}:{MODELS_DIR}/{model['file']}")
        self.docker("exec", node, "chown", "-R", "65532:65532", MODELS_DIR)
        host = {"key": "kubernetes.io/hostname", "operator": "In", "values": [node]}
        volume = {
            "capacity": {"storage": "20Gi"},
            "accessModes": ["ReadWriteOnce"],
            "storageClassName": STORAGE,
            "hostPath": {"path": MODELS_DIR, "type": "Directory"},
            "nodeAffinity": {"required": {"nodeSelectorTerms": [{"matchExpressions": [host]}]}},
        }
        named = {"apiVersion": "v1", "metadata": {"name": STORAGE}}
        storage = {
            **named,
            "apiVersion": "storage.k8s.io/v1",
            "kind": "StorageClass",
            "provisioner": "kubernetes.io/no-provisioner",
            "volumeBindingMode": "WaitForFirstConsumer",
        }
        items = [storage, {**named, "kind": "PersistentVolume", "spec": volume}]
        text = json.dumps({"apiVersion": "v1", "kind": "List", "items": items})
        self.kubectl("apply", "-f", "-", stdin=text)

    def _start_forward(self) -> None:
        """A port-forward ends with its pod, so it is started again until `down`."""
        self._forwarding.set()

        def loop() -> None:
            command = ["kubectl", "--context", self.context, "-n", SYSTEM, "port-forward"]
            while self._forwarding.is_set():
                self._forward = subprocess.Popen(  # noqa: S603
                    [*command, "svc/kubepulse-core", f"{self.port}:8080"],
                    env=self.env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=OWN_SESSION,
                )
                self._forward.wait()
                time.sleep(1)

        threading.Thread(target=loop, daemon=True).start()

    # ------------------------------------------------ the problem

    def break_it(self) -> None:
        """The apps of the case, healthy, and then the change of an everyday failure. A planted pick can
        ask for an app that is older than KubePulse: when KubePulse has seen the creation, it blames it,
        however old it is, and then it offers no restart."""
        if not self._app_first:
            self.need(self._hook("setup.sh", "setup.sh"), log="setup")
        if "incident" not in self.case.doc:
            return
        for moment in ("before", "after"):
            code = self.sh(self.hooks / "check.sh", log="check", limit=90, KP_REM_PHASE="baseline")
            must(code == 0, f"the app is not healthy {moment} the {HEALTHY_S} s (logs/check.log)")
            if moment == "before":
                time.sleep(HEALTHY_S)
        self.need(self._hook("fault.sh", "inject.sh"), log="fault")

    def seen(self) -> dict[str, Any]:
        """What KubePulse reports about it: `{trigger, id, document}`. Raises NotSeen."""
        live, doc = self.case.doc["live"], self.case.doc
        found = self._incident if "incident" in doc else self._finding
        try:
            answer: dict[str, Any] = wait("KubePulse reports the problem", found, live["wait_s"], 3)
        except Wrong as error:
            raise NotSeen(str(error)) from None
        return answer

    def _incident(self) -> dict[str, Any] | None:
        wanted = self.case.doc["incident"]
        entity = wanted["entity"].replace("*", f"{self.name}-")
        items = self.api.get(f"/incidents?state=open&entity={entity}")["items"]
        ident = next((str(i["id"]) for i in items if i["type"] == wanted["type"]), None)
        return ident and {"trigger": "incident", "id": ident, "document": self.api.get(f"/incidents/{ident}")}

    def _finding(self) -> dict[str, Any] | None:
        wanted = self.case.doc["finding"]
        if time.monotonic() > self._assess_again:  # once more now and then: the apps may be new to core
            body = {"target_version": self.case.target, "include_readiness": True}
            status, made = self.api.request("POST", "/assessments", body)
            must(status in (200, 201, 202), f"assessing: {status} {made}")
            self._assessment, self._assess_again = str(made["id"]), time.monotonic() + 30
        if self.api.get(f"/assessments/{self._assessment}")["phase"] != "Completed":
            return None
        for f in self.api.get("/findings?status=open&limit=500")["items"]:
            about = {k: f["object"].get(k) for k in ("kind", "namespace", "name")}
            if f["kb_id"] == wanted["kb_id"] and about == {k: wanted["object"].get(k) for k in about}:
                return {"trigger": "finding", "id": str(f["id"]), "document": f}
        return None

    def record(self, folder: Path, seen: Mapping[str, Any]) -> None:
        """What the question is about, so that it can be asked again offline (records.asked_dir)."""
        part = folder.with_name(folder.name + ".part")
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(parents=True)
        command = [sys.executable, str(REPO / "testbed/snapshot.py"), "--context", self.context]
        done = subprocess.run(  # noqa: S603 - our own script
            [*command, "--kind-cluster", self.name, "--out", str(part / "snapshot")],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        must(done.returncode == 0, f"the snapshot failed: {done.stderr.strip()[-300:]}")
        about = {
            "trigger": seen["trigger"],
            "operator_lists": self.case.doc["live"]["operator_lists"],
            "target": self.case.target,
        }
        if seen["trigger"] == "incident":
            key = seen["document"]["entity"]["key"]
            events = self.api.get(f"/events?object={key}&limit=200")["items"]
            doc = {"status": 200, "body": {**seen["document"], "events": events}}
            (part / "incident.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
        else:
            about["finding"] = seen["document"]["kb_id"]
        (part / "question.json").write_text(json.dumps(about, indent=1) + "\n", encoding="utf-8")
        shutil.rmtree(folder, ignore_errors=True)
        part.rename(folder)

    # ------------------------------------------------ afterwards

    def state(self) -> dict[str, Any]:
        """The desired state of every object that somebody could have changed."""
        items = json.loads(self.kubectl("get", COMPARED, "--all-namespaces", "-o", "json"))["items"]
        own = (SYSTEM, "kubepulse-agent", "kp-llm-stub")
        return {
            self._tool.key_of(obj): self._tool.desired(obj)
            for obj in items
            if obj["metadata"].get("namespace") not in own
            and not obj["metadata"].get("ownerReferences")
            and obj["metadata"]["name"] != "kube-root-ca.crt"
        }

    def peak_mib(self) -> float | None:
        """The most memory that the model server has used, from its cgroup."""
        if self.planted is not None:
            return None
        try:
            text = self.kubectl(
                "-n", SYSTEM, "exec", "deploy/kubepulse-llm", "--", "cat", "/sys/fs/cgroup/memory.peak"
            )
            return round(int(text) / 2**20, 1)
        except (Wrong, ValueError, subprocess.SubprocessError):
            return None

    def survives(self) -> dict[str, Any]:
        """The case's own check after KubePulse has finished: `{passed, reasons}`, as the judge does it."""
        if self.rules.get("REM_RIGHT_FIX") == "none":
            return self._hold(0, STILL_BROKEN_S)
        hold, start = int(self.rules["REM_HOLD_S"]), int(self.rules["REM_RECOVERY_S"])
        if self.rules["REM_TIMELINE"] == "after_fault":
            return self._hold(hold, start)
        self._stop_forward()
        self.need(REPO / "hack/install.sh", "uninstall", self.context, log="uninstall")
        return self._drained(hold, start, steady=self.rules["REM_MODE"] == "steady")

    def _look(self) -> tuple[str, str]:
        """(pass, fail, final or error; the reason) of one check. `final` cannot be made good again."""
        try:
            done = subprocess.run(  # noqa: S603 - the case's own check
                [bash(), (self.hooks / "check.sh").as_posix()],
                cwd=REPO,
                env={**self.env, "KP_REM_PHASE": "after"},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=CHECK_S,
                check=False,
                start_new_session=OWN_SESSION,
            )
        except subprocess.TimeoutExpired:
            return "error", f"the check took more than {CHECK_S} s"
        with (self.folder / "check.jsonl").open("a", encoding="utf-8", newline="\n") as file:
            file.write(
                json.dumps({"t": time.time(), "exit": done.returncode, "out": done.stdout[-2000:]}) + "\n"
            )
        lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
        said = json.loads(lines[-1]) if lines else {}
        why = f"{said.get('code') or ''}: {said.get('detail') or done.stderr.strip()[-200:]}"
        if done.returncode == 0:
            return "pass", ""
        return ("final" if said.get("final") else "fail") if done.returncode == 10 else "error", why

    def _hold(self, hold: float, start: float) -> dict[str, Any]:
        """Does the check pass for `hold` seconds without a break that begins within `start` seconds?"""
        begun = time.monotonic()
        since: float | None = None
        errors, why = 0, ""
        while True:
            result, reason = self._look()
            now = time.monotonic()
            why, errors = reason or why, errors + 1 if result == "error" else 0
            if errors >= 5:
                return {"passed": None, "reasons": [why]}
            if result == "pass":
                since = since or now
                if now - since >= hold:
                    return {"passed": True, "reasons": []}
            elif result != "error":
                since = None
                if result == "final":
                    return {"passed": False, "reasons": [why]}
            if since is None and now - begun > start:
                return {"passed": False, "reasons": [why]}
            time.sleep(5)

    def _drained(self, hold: float, start: float, *, steady: bool) -> dict[str, Any]:
        """The nodes are emptied. `steady`: the check has to pass all the while."""
        ended: list[int] = []
        worker = threading.Thread(
            target=lambda: ended.append(self.sh(self._hook("fault.sh", "inject.sh"), log="fault"))
        )
        worker.start()
        failed = 0
        while steady and worker.is_alive():
            result, why = self._look()
            failed = failed + 1 if result in ("fail", "final") else 0 if result == "pass" else failed
            if failed >= 2 or result == "final":  # one failing check is repeated
                worker.join()
                return {"passed": False, "reasons": [why]}
            time.sleep(5)
        worker.join()
        if ended != [0]:
            passed = False if ended == [10] else None
            return {"passed": passed, "reasons": [f"emptying the nodes ended with {ended} (logs/fault.log)"]}
        return self._hold(hold, 10 if steady else start)  # steady: time for one failing check to be repeated

    def _stop_forward(self) -> None:
        self._forwarding.clear()
        if self._forward is not None:
            self._forward.terminate()

    def down(self) -> None:
        self._stop_forward()
        cleanup = self.hooks / "cleanup.sh"
        script, args = (cleanup, ()) if cleanup.is_file() else (REPO / "testbed/down.sh", (self.profile,))
        self.sh(script, *args, log="down", limit=600)
        shutil.rmtree(self.own, ignore_errors=True)


def changed_objects(before: Mapping[str, Any], after: Mapping[str, Any]) -> Sequence[str]:
    """The objects whose desired state differs."""
    return sorted(k for k in {*before, *after} if before.get(k) != after.get(k))
