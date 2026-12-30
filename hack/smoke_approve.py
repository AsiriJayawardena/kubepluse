"""The cases of hack/smoke-approve.sh: approved fixes on a live sandbox cluster, with core and the fixer.

This program plays a person. It breaks its own workloads with kubectl, asks core for a fix over the HTTP API,
approves one change and looks at what the cluster has then. It never talks to a RemediationFix itself.

    python3 -I hack/smoke_approve.py CONTEXT CASE...     (smoke-approve.sh calls it)

Environment: KP_URL (core's address), KUBEPULSE_DASHBOARD_TOKEN, KP_OUT (a file for the results, JSON),
KP_MODEL=1 to let the model pick, KP_SWITCH_OFF and KP_SWITCH_ON (commands that install KubePulse without and
with approved fixes).
The token is sent in a header and never printed. Every kubectl call names the context, which must be a
sandbox (testbed/lib.sh). Only the standard library is used.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
NAMESPACE = "kubepulse-approve"
SYSTEM = "kubepulse-system"
MISSING = "kubepulse.local/no-such-app:v2"
MODEL = os.environ.get("KP_MODEL") == "1"
CONTEXT = ""
CORE_IMAGE = ""


class Wrong(Exception):
    """A check that did not hold."""


def must(right: bool, text: str) -> None:
    if not right:
        raise Wrong(text)


def say(text: str) -> None:
    print(f"[approve {time.strftime('%H:%M:%S', time.gmtime())}] {text}", file=sys.stderr, flush=True)


def kubectl(*args: str, stdin: str | None = None) -> str:
    done = subprocess.run(  # noqa: S603 - fixed program, arguments without a shell
        ["kubectl", "--context", CONTEXT, *args],  # noqa: S607
        input=stdin, capture_output=True, text=True, timeout=180, check=False,
    )  # fmt: skip
    must(done.returncode == 0, f"kubectl {' '.join(args[:4])}: {done.stderr.strip()[:300]}")
    return done.stdout


def api(method: str, path: str, body: Any = None) -> tuple[int, Any]:
    """One request. Core can be away for a moment (a restart is part of the test), so a lost connection is
    tried again for a minute; a POST only when the connection was refused, so nothing is sent twice."""
    request = urllib.request.Request(  # noqa: S310 - the address of the port-forward
        os.environ["KP_URL"] + "/api/v1" + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['KUBEPULSE_DASHBOARD_TOKEN']}",
            "Content-Type": "application/json",
        },
    )
    until = time.monotonic() + 60
    while True:
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310
                return answer.status, json.load(answer)
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"null")
        except (OSError, json.JSONDecodeError) as error:
            refused = isinstance(getattr(error, "reason", error), ConnectionRefusedError)
            if time.monotonic() > until or (method != "GET" and not refused):
                raise Wrong(f"{method} {path}: no answer ({error.__class__.__name__})") from None
            time.sleep(1)


def get(path: str) -> Any:
    status, found = api("GET", path)
    must(status == 200, f"GET {path}: {status} {found}")
    return found


def wait(what: str, done: Callable[[], Any], seconds: float, every: float = 2) -> Any:
    until = time.monotonic() + seconds
    while not (found := done()):
        must(time.monotonic() < until, f"not within {seconds:.0f} s: {what}")
        time.sleep(every)
    return found


# ---------------------------------------------------------------- workloads


def apply(*objects: dict[str, Any]) -> None:
    kubectl("apply", "-f", "-", stdin=json.dumps({"apiVersion": "v1", "kind": "List", "items": objects}))


def deployment(name: str, program: str, *, replicas: int = 2, limit: str = "96Mi") -> dict[str, Any]:
    labels = {"app": name}
    container = {
        "name": "app",
        "image": CORE_IMAGE,
        "imagePullPolicy": "IfNotPresent",
        "command": ["python", "-c", program],
        "resources": {"requests": {"cpu": "10m", "memory": "32Mi"}, "limits": {"memory": limit}},
        "securityContext": {"allowPrivilegeEscalation": False},
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": labels},
            "template": {
                "metadata": {"labels": labels},
                "spec": {"terminationGracePeriodSeconds": 1, "containers": [container]},
            },
        },
    }


SLEEP = "import time; time.sleep(1e9)"
HUNGRY = "import time; time.sleep(3); held = b'x' * (180 << 20); time.sleep(1e9)"


def container(name: str) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(kubectl("-n", NAMESPACE, "get", "deployment", name, "-o", "json"))
    inner: dict[str, Any] = found["spec"]["template"]["spec"]["containers"][0]
    return inner


def healthy(name: str) -> None:
    apply(deployment(name, SLEEP))
    kubectl("-n", NAMESPACE, "rollout", "status", f"deployment/{name}", "--timeout=120s")


def break_image(name: str) -> None:
    kubectl("-n", NAMESPACE, "set", "image", f"deployment/{name}", f"app={MISSING}")


# ---------------------------------------------------------------- one fix


class Fix:
    def __init__(self, kind: str, ident: str) -> None:
        self.started = time.monotonic()
        self.times: dict[str, float] = {}
        status, found = api("POST", f"/{kind}s/{ident}/fixes", {"model": MODEL})
        must(status == 202, f"asking for a fix: {status} {found}")
        self.id = str(found["id"])

    def now(self) -> dict[str, Any]:
        found: dict[str, Any] = get(f"/fixes/{self.id}")
        return found

    def reach(self, state: str, seconds: float) -> dict[str, Any]:
        def there() -> dict[str, Any] | None:
            fix = self.now()
            ended = fix["state"] in ("failed", "refused", "no_action", "expired", "undo_failed", "superseded")
            must(fix["state"] == state or not ended, f"{fix['state']} instead of {state}: {fix['error']}")
            return fix if fix["state"] == state else None

        found: dict[str, Any] = wait(f"{self.id} is {state}", there, seconds, 1)
        self.times[state] = round(time.monotonic() - self.started, 1)
        say(f"  {state} after {self.times[state]} s")
        return found

    def plan(self) -> dict[str, Any]:
        fix = self.reach("awaiting_approval", 1000 if MODEL else 60)
        choice = fix["choice"]
        for c in fix["candidates"]:
            say(f"  {c['id']} {c['action']}: {c['title']} (dry run {c['dry_run']['result']}, {c['approvable']})")
        said = f": {choice['explanation']}" if choice["explanation"] else ""
        say(f"  picked by {choice['by']}: {choice['candidate_id']} in {choice['latency_ms']} ms{said}")
        if MODEL:
            must(choice["by"] == "model", f"the model gave no usable answer: {choice['error']}")
        return fix

    def approve(self, action: str, where: Callable[[dict[str, Any]], bool] = lambda _: True) -> dict[str, Any]:
        fix = self.now()
        chosen = [c for c in fix["candidates"] if c["action"] == action and where(c)]
        must(bool(chosen), f"no {action} on the list: {[c['title'] for c in fix['candidates']]}")
        must(chosen[0]["approvable"], f"not approvable: {chosen[0]['not_approvable_reason']}")
        body = {"plan_hash": fix["plan_hash"], "candidate_id": chosen[0]["id"], "stated_name": "Smoke test"}
        status, found = api("POST", f"/fixes/{self.id}/approve", body)
        must(status == 200, f"approving: {status} {found}")
        return self.reach("verifying", 60)

    def post(self, what: str, body: Any = None) -> tuple[int, Any]:
        return api("POST", f"/fixes/{self.id}/{what}", body)

    def result(self, fix: dict[str, Any]) -> dict[str, Any]:
        """What the results file keeps of a fix."""
        verification, trigger = fix["verification"] or {}, fix["trigger"]
        about = get(f"/{trigger['type']}s/{trigger['id']}")
        return {
            "about": {k: about.get(k) for k in ("type", "kb_id", "likely_cause", "cause", "message") if k in about},
            "id": fix["id"], "state": fix["state"], "seconds": self.times, "choice": fix["choice"],
            "candidates": [{k: c[k] for k in ("id", "action", "title", "rule_rank", "approvable")}
                           for c in fix["candidates"]],
            "verdict": verification.get("verdict"), "detail": verification.get("detail"),
            "signals": verification.get("signals"), "undo": fix["undo"], "timeline": fix["timeline"],
        }  # fmt: skip


def incident(name: str, kind: str, seconds: float = 300) -> str:
    """The open incident of this type about the Deployment, once core has opened it."""
    key = f"apps/Deployment/{NAMESPACE}/{name}"

    def there() -> str | None:
        items = get(f"/incidents?state=open&entity={key}")["items"]
        return next((str(i["id"]) for i in items if i["type"] == kind), None)

    started = time.monotonic()
    found: str = wait(f"an incident {kind} on {name}", there, seconds)
    say(f"  incident {kind} on {name} after {time.monotonic() - started:.0f} s")
    return found


def broken_image(name: str) -> Fix:
    """A Deployment with an image that does not exist, and a plan that waits for the approval."""
    healthy(name)
    break_image(name)
    fix = Fix("incident", incident(name, "image_pull"))
    fix.plan()
    must(container(name)["image"] == MISSING, "something changed before anybody approved it")
    return fix


# ---------------------------------------------------------------- the cases


def works() -> Any:
    """A bad image. The rollback is approved and works, although core's pod is deleted in the middle."""
    fix = broken_image("web")
    fix.approve("rollback_change")
    must(container("web")["image"] == CORE_IMAGE, "the image is not the old one")
    kubectl("-n", SYSTEM, "delete", "pod", "-l", "app.kubernetes.io/component=core", "--wait=false")
    say("  core's pod is deleted")
    done = fix.reach("fixed", 560)
    must(done["verification"]["verdict"] == "works", str(done["verification"]))
    must(container("web")["image"] == CORE_IMAGE, "the good image did not stay")
    return fix.result(done)


def does_not_help() -> Any:
    """An app that needs 180 MiB with a limit of 64Mi. Twice the limit is not enough and is undone without
    anybody's help. Four times the limit works."""
    apply(deployment("hungry", HUNGRY, replicas=1, limit="64Mi"))
    ident = incident("hungry", "oom")

    def limit(c: dict[str, Any]) -> str:
        return next(str(op["value"]) for op in c["operations"] if op["op"] != "test" and "limits" in op["path"])

    first = Fix("incident", ident)
    first.plan()
    first.approve("raise_memory_limit", lambda c: limit(c) == "128Mi")
    undone = first.reach("undone", 960)
    must(undone["verification"]["verdict"] == "does_not_work", str(undone["verification"]))
    must(container("hungry")["resources"]["limits"]["memory"] == "64Mi", "the old limit is not back")
    say(f"  {undone['verification']['detail']}")
    second = Fix("incident", ident)
    second.plan()
    second.approve("raise_memory_limit", lambda c: limit(c) == "256Mi")
    done = second.reach("fixed", 960)
    must(container("hungry")["resources"]["limits"]["memory"] == "256Mi", "the new limit did not stay")
    return [first.result(undone), second.result(done)]


def person_undoes() -> Any:
    fix = broken_image("second-thoughts")
    fix.approve("rollback_change")
    status, found = fix.post("undo")
    must(status == 202, f"asking for the undo: {status} {found}")
    done = fix.reach("undone", 60)
    must(container("second-thoughts")["image"] == MISSING, "the undo did not put the old value back")
    must(done["undo"]["reason"] == "requested", str(done["undo"]))
    return fix.result(done)


def somebody_else() -> Any:
    """Another person changes the same field after the fix. Their change stays."""
    fix = broken_image("two-people")
    fix.approve("rollback_change")
    kubectl("-n", NAMESPACE, "set", "image", "deployment/two-people", "app=kubepulse.local/theirs:v3")
    done = fix.reach("superseded", 60)
    must(container("two-people")["image"] == "kubepulse.local/theirs:v3", "their change is gone")
    return fix.result(done)


def paused() -> Any:
    """The pause ends a plan that waits, and nothing new starts until it is over."""
    fix = broken_image("later")
    ident = fix.now()["trigger"]["id"]
    status, found = api("PUT", "/settings", {"set": {"remediation.fix.paused": True}})
    must(status == 200, f"pausing: {status} {found}")
    try:
        done = fix.reach("rejected", 30)
        status, found = api("POST", f"/incidents/{ident}/fixes")
        must((status, found["type"].endswith("fix-paused")) == (409, True), f"while paused: {status} {found}")
    finally:
        api("PUT", "/settings", {"reset": ["remediation.fix.paused"]})
    must(container("later")["image"] == MISSING, "something changed without an approval")
    return fix.result(done)


def before_an_upgrade() -> Any:
    """A disruption budget that would block the next upgrade."""
    apply(deployment("guarded", SLEEP), {
        "apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
        "metadata": {"name": "guarded", "namespace": NAMESPACE},
        "spec": {"minAvailable": 2, "selector": {"matchLabels": {"app": "guarded"}}},
    })  # fmt: skip
    kubectl("-n", NAMESPACE, "rollout", "status", "deployment/guarded", "--timeout=120s")
    version = json.loads(kubectl("version", "-o", "json"))["serverVersion"]
    target = f"{version['major']}.{int(version['minor'].rstrip('+')) + 1}"
    status, found = api("POST", "/assessments", {"target_version": target})
    must(status in (201, 202), f"assessing: {status} {found}")
    path = f"/assessments/{found['id']}"
    wait(f"the assessment for {target}", lambda: get(path)["phase"] == "Completed", 120)

    def finding() -> str | None:
        items = get("/findings?status=open&limit=500")["items"]
        about = [f for f in items if f["object"]["name"] == "guarded"]
        return next((str(f["id"]) for f in about if f["kb_id"] == "readiness-pdb-blocks-drain"), None)

    fix = Fix("finding", wait("the finding about the budget", finding, 60))
    fix.plan()
    fix.approve("relax_pdb")
    done = fix.reach("fixed", 180)
    budget = json.loads(kubectl("-n", NAMESPACE, "get", "pdb", "guarded", "-o", "json"))
    must(budget["status"]["disruptionsAllowed"] >= 1, f"still blocked: {budget['status']}")
    return fix.result(done)


def core_is_gone() -> Any:
    """Core stops after the change. The fixer undoes it alone when nobody has judged it in time (10 min)."""
    fix = broken_image("nobody-looks")
    watched = fix.approve("rollback_change")
    say(f"  core stops; the change is undone at {watched['verification']['undo_at']} at the latest")
    kubectl("-n", SYSTEM, "scale", "deployment/kubepulse-core", "--replicas=0")
    try:
        wait("the undo without core", lambda: container("nobody-looks")["image"] == MISSING, 720, 5)
    finally:
        kubectl("-n", SYSTEM, "scale", "deployment/kubepulse-core", "--replicas=1")
        kubectl("-n", SYSTEM, "rollout", "status", "deployment/kubepulse-core", "--timeout=300s")
    done = fix.reach("undone", 120)
    must(done["undo"]["reason"] == "no_verdict", str(done["undo"]))
    return fix.result(done)


def fixer_is_gone() -> Any:
    """The fixer stops after a change that does not work. Core says so after 5 minutes. The fixer comes back
    and undoes the change."""
    apply(deployment("alone", HUNGRY, replicas=1, limit="64Mi"))
    fix = Fix("incident", incident("alone", "oom"))
    fix.plan()

    def small(c: dict[str, Any]) -> bool:
        return any(op["op"] != "test" and op.get("value") == "128Mi" for op in c["operations"] or ())

    fix.approve("raise_memory_limit", small)
    kubectl("-n", SYSTEM, "scale", "deployment/kubepulse-fixer", "--replicas=0")
    try:
        told = wait(
            "core says that the fixer does not answer",
            lambda: (found := fix.now())["state"] == "undo_failed" and found,
            900,
            5,
        )
        must("fixer does not answer" in told["undo"]["error"], str(told["undo"]))
        must(told["undo"]["command"].startswith("kubectl patch"), str(told["undo"]))
        must(container("alone")["resources"]["limits"]["memory"] == "128Mi", "nobody could have undone it")
    finally:
        kubectl("-n", SYSTEM, "scale", "deployment/kubepulse-fixer", "--replicas=1")
    done = wait("the undo", lambda: (found := fix.now())["state"] == "undone" and found, 900, 5)
    must(container("alone")["resources"]["limits"]["memory"] == "64Mi", "the old limit is not back")
    return fix.result(done)


def switched_off() -> Any:
    """The feature is switched off after the change. The command that core shows then undoes it by hand."""
    fix = broken_image("switched-off")
    fix.approve("rollback_change")
    say("  installing without approved fixes")
    subprocess.run(["bash", "-c", os.environ["KP_SWITCH_OFF"]], check=True, stdout=sys.stderr)  # noqa: S603, S607

    def open_end() -> dict[str, Any] | None:
        found = fix.now()
        return found if found["state"] == "undo_failed" else None

    failed = wait("the fix says that its undo failed", open_end, 180)
    command = shlex.split(failed["undo"]["command"])
    must(command[0] == "kubectl", failed["undo"]["command"])
    say(f"  by hand: {failed['undo']['command'][:200]}")
    kubectl(*command[1:])
    must(container("switched-off")["image"] == MISSING, "the command did not put the old value back")
    must(get("/fix-policy")["unacknowledged_fix_id"] == fix.id, "nobody is told")
    status, found = api("POST", f"/incidents/{failed['trigger']['id']}/fixes")
    must(status == 403, f"a new fix while switched off: {status} {found}")
    status, found = fix.post("acknowledge", {"stated_name": "Smoke test"})
    must(status == 200, f"acknowledging: {status} {found}")
    must(get("/fix-policy")["unacknowledged_fix_id"] is None, "still not acknowledged")
    return fix.result(fix.now())


def off_and_on() -> Any:
    """Switched off after a change, taken over by a person, switched on again: the change stays."""
    fix = broken_image("taken-over")
    fix.approve("rollback_change")
    say("  installing without approved fixes, then with them again")
    subprocess.run(["bash", "-c", os.environ["KP_SWITCH_OFF"]], check=True, stdout=sys.stderr)  # noqa: S603, S607
    wait("the fix says that its undo failed", lambda: fix.now()["state"] == "undo_failed", 180)
    status, found = fix.post("acknowledge", {"stated_name": "Smoke test"})
    must(status == 200, f"acknowledging: {status} {found}")
    subprocess.run(["bash", "-c", os.environ["KP_SWITCH_ON"]], check=True, stdout=sys.stderr)  # noqa: S603, S607
    wait("the fixer runs again", lambda: get("/fix-policy")["fixer"]["ready"], 300)
    say("  waiting 11 minutes: the time of the change is over then")
    time.sleep(660)
    must(container("taken-over")["image"] == CORE_IMAGE, "the change that a person looks after was undone")
    must(fix.now()["undo"]["acknowledged"] is not None, "the confirmation is gone")
    return fix.result(fix.now())


def by_hand() -> Any:
    """A broken app for you: ask for its fix in the dashboard and approve it (30 minutes)."""
    healthy("by-hand")
    break_image("by-hand")
    ident = incident("by-hand", "image_pull")
    say(f"  open {os.environ['KP_URL']}/incidents/{ident}, choose Find a fix, and approve it")

    def fixed() -> dict[str, Any] | None:
        items = get(f"/fixes?incident={ident}&state=fixed")["items"]
        return items[0] if items else None

    done = wait("a person has fixed it", fixed, 1800)
    must(container("by-hand")["image"] == CORE_IMAGE, "the good image is not back")
    say("  fixed. The dashboard stays for another minute")
    time.sleep(60)
    return {key: done[key] for key in ("id", "approval", "choice", "verification")}


CASES: dict[str, Callable[[], Any]] = {
    case.__name__: case
    for case in (
        works, does_not_help, person_undoes, somebody_else, paused, before_an_upgrade,
        core_is_gone, fixer_is_gone, off_and_on, switched_off,
    )
}  # fmt: skip


ON_REQUEST = {"by_hand": by_hand}


def main(argv: list[str]) -> int:
    global CONTEXT, CORE_IMAGE
    CONTEXT, wanted = argv[0], argv[1:] or list(CASES)
    CASES.update(ON_REQUEST)
    # Safety: this program changes a cluster, so it asks the same check as every script (lib.sh).
    check = 'set -eu; . "$1/testbed/lib.sh"; require_sandbox_context "$2"'
    subprocess.run(["bash", "-c", check, "_", ROOT.as_posix(), CONTEXT], check=True)  # noqa: S603, S607
    unknown = [name for name in wanted if name not in CASES]
    if unknown:
        print(f"unknown case {unknown}; use {', '.join(CASES)}", file=sys.stderr)
        return 2
    core = json.loads(kubectl("-n", SYSTEM, "get", "deployment", "kubepulse-core", "-o", "json"))
    CORE_IMAGE = core["spec"]["template"]["spec"]["containers"][0]["image"]
    apply({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE}})
    results: dict[str, Any] = {}
    failed = 0
    for name in wanted:
        say(f"{name}: {(CASES[name].__doc__ or name).strip().splitlines()[0]}")
        started = time.monotonic()
        try:
            results[name] = {"ok": True, "result": CASES[name]()}
            say(f"ok: {name}")
        except (Wrong, subprocess.SubprocessError, KeyError) as error:
            failed += 1
            results[name] = {"ok": False, "error": f"{error.__class__.__name__}: {error}"}
            say(f"FAIL: {name}: {results[name]['error'][:900]}")
        results[name]["seconds"] = round(time.monotonic() - started)
        if out := os.environ.get("KP_OUT"):
            Path(out).write_text(json.dumps({"model": MODEL, "cases": results}, indent=1), encoding="utf-8")
    say(f"{len(wanted) - failed} of {len(wanted)} cases passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
