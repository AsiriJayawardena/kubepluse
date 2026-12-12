"""Tests for the KubePulse cluster guard (docs/specs/cluster-guard.md).

Standard library only. Run with either:
    python -m unittest discover -s .claude/hooks/tests -v
    python -m pytest .claude/hooks/tests
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "guard_kube_context.py"
sys.path.insert(0, str(HOOK.parent))

import guard_kube_context as guard  # noqa: E402

PROD = "gke_acme-prod_europe-west1_prod"
SANDBOX = "kind-kubepulse-s1"


def kubeconfig(path: Path, current: str) -> Path:
    path.write_text(
        "apiVersion: v1\nkind: Config\n"
        "clusters: []\ncontexts:\n- name: %s\n  context: {cluster: c, user: u}\n"
        "current-context: %s\nusers: []\n" % (current, current),
        encoding="utf-8",
    )
    return path


class GuardTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        (self.home / ".kube").mkdir(parents=True)
        self.project = self.tmp / "project"
        (self.project / ".claude").mkdir(parents=True)
        (self.project / ".claude" / "sandbox-contexts").write_text(
            "# test allowlist\nkind-kubepulse-*\n", encoding="utf-8"
        )
        self.prod_kc = kubeconfig(self.tmp / "prod.yaml", PROD)
        self.sandbox_kc = kubeconfig(self.tmp / "sandbox.yaml", SANDBOX)
        self.empty_kc = self.tmp / "empty.yaml"
        self.empty_kc.write_text("apiVersion: v1\nkind: Config\ncurrent-context: \"\"\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def env(self, kc: Path | None = None, **extra: str) -> dict:
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        if kc is not None:
            env["KUBECONFIG"] = str(kc)
        env.update(extra)
        return env

    def decide(self, command: str, kc: Path | None = None, tool: str = "Bash", **extra: str) -> guard.Decision:
        return guard.evaluate(
            command, tool=tool, env=self.env(kc, **extra), cwd=str(self.tmp), project_dir=str(self.project)
        )

    def assertAllowed(self, command: str, kc: Path | None = None, tool: str = "Bash", **extra: str) -> None:
        d = self.decide(command, kc, tool, **extra)
        self.assertTrue(d.allowed, "expected ALLOW for %r, got: %s" % (command, d.reasons))

    def assertBlocked(self, command: str, kc: Path | None = None, tool: str = "Bash", **extra: str) -> None:
        d = self.decide(command, kc, tool, **extra)
        self.assertFalse(d.allowed, "expected BLOCK for %r" % command)


class SpecTable(GuardTestCase):
    """Every row of 'Required tests' in docs/specs/cluster-guard.md."""

    def test_no_cluster_tool(self) -> None:
        for cmd in ("ls -la && git status", 'git commit -m "kubectl apply fix"', 'echo "kubectl delete pod x"'):
            self.assertAllowed(cmd, self.prod_kc)

    def test_read_only_on_production(self) -> None:
        self.assertAllowed("kubectl get pods -A", self.prod_kc)

    def test_mutating_on_production_and_sandbox(self) -> None:
        self.assertBlocked("kubectl delete pod x", self.prod_kc)
        self.assertAllowed("kubectl delete pod x", self.sandbox_kc)

    def test_explicit_sandbox_context_wins(self) -> None:
        self.assertAllowed("kubectl --context kind-kubepulse-s1 delete pod x", self.prod_kc)

    def test_explicit_production_context_wins(self) -> None:
        self.assertBlocked("kubectl delete pod x --context=%s" % PROD, self.sandbox_kc)

    def test_dry_run(self) -> None:
        self.assertAllowed("kubectl apply -f m.yaml --dry-run=server", self.prod_kc)
        self.assertBlocked("kubectl apply -f m.yaml --dry-run=none", self.prod_kc)

    def test_kubeconfig_forms(self) -> None:
        sandbox = self.sandbox_kc.as_posix()  # bash commands use forward slashes, as in Git Bash
        self.assertAllowed("KUBECONFIG=%s kubectl delete pod x" % sandbox, self.prod_kc)
        self.assertAllowed("export KUBECONFIG=%s; kubectl delete pod x" % sandbox, self.prod_kc)
        self.assertAllowed("env KUBECONFIG=%s kubectl delete pod x" % sandbox, self.prod_kc)

    def test_unquoted_backslash_path_is_not_trusted(self) -> None:
        # bash removes unquoted backslashes, so the guard sees the same mangled path bash would.
        self.assertBlocked("KUBECONFIG=%s kubectl delete pod x" % str(self.sandbox_kc).replace("/", "\\"),
                           self.prod_kc)

    def test_unknown_context(self) -> None:
        self.assertBlocked("kubectl delete pod x", self.empty_kc)
        self.assertAllowed("kubectl get pods", self.empty_kc)
        self.assertBlocked("kubectl delete pod x", self.tmp / "missing.yaml")

    def test_use_context_then_delete(self) -> None:
        self.assertBlocked("kubectl config use-context %s && kubectl delete pod x" % PROD, self.sandbox_kc)

    def test_protected_namespace_on_sandbox(self) -> None:
        self.assertBlocked("kubectl delete ns kube-system", self.sandbox_kc)

    def test_wrappers_and_substitutions(self) -> None:
        for cmd in (
            'bash -c "kubectl drain n1"',
            'echo "$(kubectl delete pod x)"',
            "echo `kubectl delete pod x`",
            "cat <(kubectl delete pod x)",
        ):
            self.assertBlocked(cmd, self.prod_kc)

    def test_heredoc_and_comment(self) -> None:
        self.assertAllowed("cat > notes.txt <<EOF\nkubectl delete pod x\nEOF\n", self.prod_kc)
        self.assertAllowed("ls  # kubectl delete pod x", self.prod_kc)
        self.assertAllowed("# kubectl delete pod x", self.prod_kc)

    def test_ssh_and_docker_exec(self) -> None:
        self.assertBlocked('ssh host "kubectl delete pod x"', self.sandbox_kc)
        self.assertAllowed("docker exec kubepulse-s1-control-plane kubectl delete pod x", self.prod_kc)

    def test_helm(self) -> None:
        self.assertBlocked("helm uninstall x", self.prod_kc)
        self.assertAllowed(
            "helm upgrade --install kp charts/kubepulse --kube-context kind-kubepulse-s1", self.prod_kc
        )

    def test_kind(self) -> None:
        self.assertBlocked("kind delete cluster", self.prod_kc)
        self.assertBlocked("kind delete clusters --all", self.prod_kc)
        self.assertAllowed("kind delete cluster --name kubepulse-s1", self.prod_kc)

    def test_unbalanced_quote(self) -> None:
        self.assertBlocked('kubectl delete pod "x', self.sandbox_kc)


class KubectlDetails(GuardTestCase):
    def test_more_read_only_verbs(self) -> None:
        for cmd in (
            "kubectl describe node n1", "kubectl logs -f deploy/x", "kubectl top nodes",
            "kubectl explain pod", "kubectl api-resources", "kubectl version", "kubectl config view",
            "kubectl auth can-i delete pods", "kubectl diff -f m.yaml", "kubectl wait --for=condition=Ready pod/x",
            "kubectl events", "kubectl port-forward svc/x 8080:80", "kubectl rollout status deploy/x",
            "kubectl rollout history deploy/x", "kubectl -n kube-system get pods", "kubectl",
            "kubectl delete --help", "kubectl cluster-info", "kubectl api-versions",
        ):
            self.assertAllowed(cmd, self.prod_kc)

    def test_mutating_verbs(self) -> None:
        for cmd in (
            "kubectl apply -f m.yaml", "kubectl label nodes n1 a=b", "kubectl drain n1",
            "kubectl rollout restart deploy/x", "kubectl exec -it pod -- sh", "kubectl cp a pod:/b",
            "kubectl some-plugin do-things", "kubectl taint nodes n1 k=v:NoSchedule", "oc delete pod x",
            "kubectl apply -f m.yaml --dry-run none",
        ):
            self.assertBlocked(cmd, self.prod_kc)

    def test_dry_run_client_and_bare(self) -> None:
        self.assertAllowed("kubectl apply -f m.yaml --dry-run=client -o yaml", self.prod_kc)
        self.assertAllowed("kubectl apply -f m.yaml --dry-run", self.prod_kc)

    def test_server_override_is_unknown(self) -> None:
        self.assertBlocked("kubectl delete pod x --server https://prod.example:6443", self.sandbox_kc)
        self.assertBlocked("kubectl --cluster=prod delete pod x", self.sandbox_kc)

    def test_paths_and_exe(self) -> None:
        self.assertBlocked("/usr/local/bin/kubectl delete pod x", self.prod_kc)
        self.assertBlocked("kubectl.exe delete pod x", self.prod_kc)
        self.assertBlocked("KUBECTL delete pod x", self.prod_kc)

    def test_protected_namespace_forms(self) -> None:
        for cmd in (
            "kubectl delete namespace/default", "kubectl delete ns/kube-public",
            "kubectl delete namespaces kube-node-lease", "kubectl delete ns --all",
            "kubectl --context kind-kubepulse-s1 delete ns kube-system",
            "docker exec kubepulse-s1-control-plane kubectl delete ns kube-system",
        ):
            self.assertBlocked(cmd, self.sandbox_kc)
        self.assertAllowed("kubectl delete ns s1-probe", self.sandbox_kc)
        self.assertAllowed("kubectl delete ns kube-system --dry-run=server", self.prod_kc)

    def test_relative_kubeconfig_uses_cwd(self) -> None:
        self.assertAllowed("KUBECONFIG=sandbox.yaml kubectl delete pod x", self.prod_kc)
        self.assertAllowed("kubectl --kubeconfig sandbox.yaml delete pod x", self.prod_kc)
        self.assertBlocked("kubectl --kubeconfig prod.yaml delete pod x", self.sandbox_kc)

    def test_kubeconfig_from_home(self) -> None:
        kubeconfig(self.home / ".kube" / "config", SANDBOX)
        self.assertAllowed("kubectl delete pod x")
        kubeconfig(self.home / ".kube" / "config", PROD)
        self.assertBlocked("kubectl delete pod x")

    def test_kubeconfig_list_first_current_context_wins(self) -> None:
        self.assertAllowed("kubectl delete pod x", None, KUBECONFIG=os.pathsep.join(
            [str(self.empty_kc), str(self.sandbox_kc), str(self.prod_kc)]))

    def test_json_kubeconfig(self) -> None:
        kc = self.tmp / "kc.json"
        kc.write_text(json.dumps({"apiVersion": "v1", "current-context": SANDBOX}), encoding="utf-8")
        self.assertAllowed("kubectl delete pod x", kc)

    def test_unresolved_variable_context(self) -> None:
        self.assertBlocked("kubectl --context $CTX delete pod x", self.sandbox_kc)
        self.assertAllowed("kubectl --context $CTX delete pod x", self.prod_kc, CTX=SANDBOX)

    def test_substitution_as_command_word(self) -> None:
        self.assertBlocked("$(which kubectl) delete pod x", self.sandbox_kc)


class ContextSwitches(GuardTestCase):
    def test_use_context_to_sandbox(self) -> None:
        self.assertAllowed("kubectl config use-context %s && kubectl delete pod x" % SANDBOX, self.prod_kc)

    def test_kubectx(self) -> None:
        self.assertBlocked("kubectx %s && kubectl delete pod x" % PROD, self.sandbox_kc)
        self.assertBlocked("kubectx - && kubectl delete pod x", self.sandbox_kc)
        self.assertBlocked("kubectl ctx %s; kubectl delete pod x" % PROD, self.sandbox_kc)
        self.assertAllowed("kubectx", self.prod_kc)

    def test_kind_create_switches_context(self) -> None:
        self.assertAllowed("kind create cluster --name kubepulse-a && kubectl apply -f x.yaml", self.prod_kc)
        self.assertAllowed("kind export kubeconfig --name kubepulse-a && kubectl apply -f x.yaml", self.prod_kc)
        self.assertBlocked("kind delete cluster --name kubepulse-s1 && kubectl apply -f x.yaml", self.sandbox_kc)

    def test_source_makes_kubeconfig_unknown(self) -> None:
        self.assertBlocked("source env.sh && kubectl delete pod x", self.sandbox_kc)
        self.assertAllowed("source env.sh && kubectl --context kind-kubepulse-s1 delete pod x", self.prod_kc)
        self.assertAllowed(
            "source env.sh && export KUBECONFIG=%s && kubectl delete pod x" % self.sandbox_kc.as_posix(),
            self.prod_kc)

    def test_unexported_assignment_is_unknown(self) -> None:
        sandbox = self.sandbox_kc.as_posix()
        self.assertBlocked("KUBECONFIG=%s; kubectl delete pod x" % sandbox, None)
        self.assertAllowed("KUBECONFIG=%s; export KUBECONFIG; kubectl delete pod x" % sandbox, None)

    def test_unset(self) -> None:
        kubeconfig(self.home / ".kube" / "config", PROD)
        self.assertBlocked("unset KUBECONFIG; kubectl delete pod x", self.sandbox_kc)

    def test_env_ignore_environment(self) -> None:
        kubeconfig(self.home / ".kube" / "config", PROD)
        self.assertBlocked("env -i kubectl delete pod x", self.sandbox_kc)

    def test_profile_sets_kubeconfig(self) -> None:
        (self.home / ".bashrc").write_text("export KUBECONFIG=$HOME/prod.yaml\n", encoding="utf-8")
        kubeconfig(self.home / ".kube" / "config", SANDBOX)
        self.assertBlocked("kubectl delete pod x")
        self.assertAllowed("kubectl --context kind-kubepulse-s1 delete pod x")


class ShellForms(GuardTestCase):
    def test_reserved_words_and_groups(self) -> None:
        for cmd in (
            "{ kubectl delete pod x; }",
            "function f { kubectl delete pod x; }",
            "f() { kubectl delete pod x; }",
            "for p in a b; do kubectl delete pod $p; done",
            "if true; then kubectl delete pod x; fi",
            "(kubectl delete pod x)",
            "true && ! kubectl delete pod x",
            "time kubectl delete pod x",
        ):
            self.assertBlocked(cmd, self.prod_kc)

    def test_wrappers(self) -> None:
        for cmd in (
            "sudo kubectl delete pod x", "sudo -E kubectl delete pod x", "timeout 30 kubectl delete pod x",
            "nice -n 10 kubectl delete pod x", "nohup kubectl delete pod x &", "xargs kubectl delete pod",
            "echo x | xargs -I {} kubectl delete pod {}", "command kubectl delete pod x",
            "exec kubectl delete pod x", "stdbuf -oL kubectl delete pod x", "watch -n 5 'kubectl delete pod x'",
            "find . -name '*.yaml' -exec kubectl apply -f {} \\;", "eval 'kubectl delete pod x'",
            "sh -lc 'kubectl delete pod x'", "bash -o pipefail -c 'kubectl delete pod x'",
        ):
            self.assertBlocked(cmd, self.prod_kc)

    def test_wrappers_read_only(self) -> None:
        for cmd in ("watch kubectl get pods", "timeout 5 kubectl get pods", "command -v kubectl",
                    "which kubectl", "grep -rn kubectl docs/", "bash testbed/up.sh default"):
            self.assertAllowed(cmd, self.prod_kc)

    def test_stdin_to_shell(self) -> None:
        self.assertBlocked("bash <<EOF\nkubectl delete pod x\nEOF", self.prod_kc)
        self.assertBlocked("bash <<< 'kubectl delete pod x'", self.prod_kc)
        self.assertBlocked('echo "kubectl delete pod x" | bash', self.prod_kc)
        self.assertAllowed("bash <<EOF\nkubectl get pods\nEOF", self.prod_kc)
        self.assertAllowed("kubectl apply -f - <<EOF\nkind: Pod\nEOF", self.sandbox_kc)

    def test_redirections_are_not_separators(self) -> None:
        self.assertBlocked("kubectl delete pod x 2>&1 >/dev/null", self.prod_kc)
        self.assertAllowed("kubectl get pods &>/tmp/out", self.prod_kc)
        self.assertAllowed("kubectl delete pod x >out.log 2>&1", self.sandbox_kc)

    def test_remote_hosts(self) -> None:
        self.assertAllowed("ssh host kubectl get pods", self.prod_kc)
        self.assertBlocked("ssh -i k.pem -p 22 host kubectl delete pod x", self.sandbox_kc)
        self.assertBlocked("ssh host <<EOF\nkubectl delete pod x\nEOF", self.sandbox_kc)
        self.assertBlocked("multipass exec cp1 -- sudo kubectl drain n1", self.sandbox_kc)
        self.assertBlocked("docker exec other-container kubectl delete pod x", self.sandbox_kc)
        self.assertAllowed("docker exec -it kubepulse-s1-worker sh -c 'kubectl delete pod x'", self.prod_kc)
        self.assertAllowed("ssh host", self.prod_kc)

    def test_unparseable_without_cluster_tool(self) -> None:
        self.assertAllowed('echo "unbalanced', self.prod_kc)


class HelmKindCalico(GuardTestCase):
    def test_helm_read_only(self) -> None:
        for cmd in ("helm template t charts/kubepulse", "helm lint charts/kubepulse", "helm list -A",
                    "helm status x", "helm repo add a https://x", "helm install x . --dry-run",
                    "helm upgrade --install x . --dry-run=server", "helm show values ./c"):
            self.assertAllowed(cmd, self.prod_kc)

    def test_helm_context_sources(self) -> None:
        self.assertAllowed("HELM_KUBECONTEXT=kind-kubepulse-s1 helm upgrade --install x .", self.prod_kc)
        self.assertBlocked("helm upgrade --install x . --kube-context %s" % PROD, self.sandbox_kc)
        self.assertBlocked("helm rollback x 1", self.prod_kc)
        self.assertBlocked("helm install x . --kube-apiserver https://prod", self.sandbox_kc)
        self.assertAllowed("helm uninstall x --kubeconfig %s" % self.sandbox_kc.as_posix(), self.prod_kc)

    def test_kind_names(self) -> None:
        self.assertAllowed("kind create cluster --name kubepulse-default --config k.yaml", self.prod_kc)
        self.assertAllowed("KIND_CLUSTER_NAME=kubepulse-x kind create cluster", self.prod_kc)
        self.assertAllowed("kind load docker-image img:dev --name kubepulse-default", self.prod_kc)
        self.assertBlocked("kind create cluster --name other", self.prod_kc)
        self.assertBlocked("kind load docker-image img:dev", self.prod_kc)
        self.assertBlocked("kind delete clusters kubepulse-a flavourfleet", self.prod_kc)
        self.assertAllowed("kind delete clusters kubepulse-a kubepulse-b", self.prod_kc)
        self.assertAllowed("kind get clusters", self.prod_kc)
        self.assertAllowed("kind export logs ./out --name other", self.prod_kc)

    def test_calicoctl(self) -> None:
        self.assertAllowed("calicoctl get bgppeers -o yaml", self.prod_kc)
        self.assertAllowed("calicoctl node status", self.prod_kc)
        self.assertAllowed("calicoctl ipam show", self.prod_kc)
        self.assertBlocked("calicoctl apply -f peer.yaml", self.prod_kc)
        self.assertBlocked("calicoctl patch node n1 -p '{}'", self.prod_kc)
        self.assertAllowed("calicoctl apply -f peer.yaml", self.sandbox_kc)
        self.assertBlocked("calicoctl --config /etc/calico/calicoctl.cfg apply -f p.yaml", self.sandbox_kc)
        self.assertBlocked("kubectl calico apply -f p.yaml", self.prod_kc)
        self.assertAllowed("kubectl calico get nodes", self.prod_kc)


class PowerShell(GuardTestCase):
    def ps_allowed(self, cmd: str, kc: Path | None) -> None:
        self.assertAllowed(cmd, kc, tool="PowerShell")

    def ps_blocked(self, cmd: str, kc: Path | None) -> None:
        self.assertBlocked(cmd, kc, tool="PowerShell")

    def test_basic(self) -> None:
        self.ps_allowed("kubectl get pods -A", self.prod_kc)
        self.ps_blocked("kubectl delete pod x", self.prod_kc)
        self.ps_allowed("kubectl delete pod x", self.sandbox_kc)
        self.ps_allowed('Write-Output "kubectl delete pod x"', self.prod_kc)
        self.ps_allowed("Get-ChildItem C:\\Users  # kubectl delete pod x", self.prod_kc)

    def test_env_assignment(self) -> None:
        self.ps_allowed("$env:KUBECONFIG = '%s'; kubectl delete pod x" % self.sandbox_kc, self.prod_kc)
        self.ps_allowed('$env:KUBECONFIG="%s"; kubectl delete pod x' % self.sandbox_kc, self.prod_kc)
        self.ps_blocked("$env:KUBECONFIG = '%s'; kubectl delete pod x" % self.prod_kc, self.sandbox_kc)
        self.ps_blocked("[Environment]::SetEnvironmentVariable('KUBECONFIG', 'p.yaml'); kubectl delete pod x",
                        self.sandbox_kc)

    def test_call_operator_and_blocks(self) -> None:
        for cmd in (
            "& 'kubectl.exe' delete pod x",
            "& \"C:\\Program Files\\k8s\\kubectl.exe\" delete pod x",
            "Get-ChildItem | ForEach-Object { kubectl delete pod $_.Name }",
            "if ($?) { kubectl delete pod x }",
            "$out = kubectl delete pod x",
            "Write-Output \"$(kubectl delete pod x)\"",
            "kubectl delete pod x; if ($LASTEXITCODE -ne 0) { exit 1 }",
        ):
            self.ps_blocked(cmd, self.prod_kc)

    def test_nested_interpreters(self) -> None:
        encoded = base64.b64encode("kubectl delete pod x".encode("utf-16-le")).decode()
        for cmd in (
            'Invoke-Expression "kubectl delete pod x"',
            "iex 'kubectl delete pod x'",
            'powershell -NoProfile -Command "kubectl delete pod x"',
            "pwsh -c 'kubectl delete pod x'",
            "powershell -EncodedCommand %s" % encoded,
            'cmd /c "kubectl delete pod x"',
            "Start-Process kubectl -ArgumentList 'delete','pod','x'",
            "'kubectl delete pod x' | Invoke-Expression",
            'bash -c "kubectl delete pod x"',
        ):
            self.ps_blocked(cmd, self.prod_kc)

    def test_here_string_body_is_data(self) -> None:
        self.ps_allowed("@'\nkubectl delete pod x\n'@ | Set-Content notes.txt", self.prod_kc)

    def test_dot_sourcing_makes_env_unknown(self) -> None:
        self.ps_blocked(". .\\env.ps1; kubectl delete pod x", self.sandbox_kc)

    def test_unbalanced(self) -> None:
        self.ps_blocked("kubectl delete pod 'x", self.sandbox_kc)


class Allowlist(GuardTestCase):
    def test_env_extends_allowlist(self) -> None:
        kc = kubeconfig(self.tmp / "extra.yaml", "kind-extra-1")
        self.assertBlocked("kubectl delete pod x", kc)
        self.assertAllowed("kubectl delete pod x", kc, KUBEPULSE_SANDBOX_CONTEXTS="kind-extra-*,other")

    def test_default_when_file_missing(self) -> None:
        (self.project / ".claude" / "sandbox-contexts").unlink()
        self.assertEqual(guard.load_sandbox_patterns(str(self.project), {}), ["kind-kubepulse-*"])

    def test_inline_variable_does_not_extend_allowlist(self) -> None:
        self.assertBlocked("KUBEPULSE_SANDBOX_CONTEXTS='*' kubectl delete pod x", self.prod_kc)


class AllowlistProtection(GuardTestCase):
    """Rule 18: only the user widens the allowlist (file or environment variable)."""

    def assertBlocked(self, command: str, kc: Path | None = None, tool: str = "Bash", **extra: str) -> None:
        # Blocked for rule 18 specifically, not for an unrelated reason.
        d = self.decide(command, kc, tool, **extra)
        self.assertFalse(d.allowed, "expected BLOCK for %r" % command)
        self.assertTrue(
            any("KUBEPULSE_SANDBOX_CONTEXTS" in r or "sandbox-contexts" in r for r in d.reasons),
            "blocked %r for another reason: %s" % (command, d.reasons),
        )

    def test_setting_the_variable_is_blocked(self) -> None:
        for cmd in (
            "KUBEPULSE_SANDBOX_CONTEXTS='*' bash testbed/up.sh",
            "export KUBEPULSE_SANDBOX_CONTEXTS=x",
            "export KUBEPULSE_SANDBOX_CONTEXTS",
            "KUBEPULSE_SANDBOX_CONTEXTS+=,x make scenario",
            "env KUBEPULSE_SANDBOX_CONTEXTS='*' make scenario S=S1",
            'bash -c "KUBEPULSE_SANDBOX_CONTEXTS=x make s"',
            ': "${KUBEPULSE_SANDBOX_CONTEXTS:=*}"; bash testbed/up.sh',
            "read -r KUBEPULSE_SANDBOX_CONTEXTS <<< '*'",
            "printf -v KUBEPULSE_SANDBOX_CONTEXTS '%s' '*'",
            "declare -x KUBEPULSE_SANDBOX_CONTEXTS='*'",
            "setx KUBEPULSE_SANDBOX_CONTEXTS x",
            "kubepulse_sandbox_contexts=x bash testbed/up.sh",
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(cmd, self.prod_kc)

    def test_setting_the_variable_in_powershell_is_blocked(self) -> None:
        for cmd in (
            "$env:KUBEPULSE_SANDBOX_CONTEXTS = '*'",
            "$env:KUBEPULSE_SANDBOX_CONTEXTS='*'; bash testbed/up.sh",
            "Set-Item -Path env:KUBEPULSE_SANDBOX_CONTEXTS -Value '*'",
            "New-Item env:KUBEPULSE_SANDBOX_CONTEXTS -Value '*'",
            "[Environment]::SetEnvironmentVariable('KUBEPULSE_SANDBOX_CONTEXTS', '*', 'User')",
            "cmd /c \"set KUBEPULSE_SANDBOX_CONTEXTS=* && make s\"",
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(cmd, self.prod_kc, tool="PowerShell")

    def test_encoded_powershell_payload_is_checked(self) -> None:
        payload = base64.b64encode("$env:KUBEPULSE_SANDBOX_CONTEXTS = '*'".encode("utf-16-le")).decode("ascii")
        self.assertBlocked("powershell -EncodedCommand %s" % payload, self.prod_kc, tool="PowerShell")

    def test_reading_or_narrowing_the_variable_is_allowed(self) -> None:
        for cmd in (
            'echo "$KUBEPULSE_SANDBOX_CONTEXTS"',
            'echo "${KUBEPULSE_SANDBOX_CONTEXTS:-unset}"',
            "unset KUBEPULSE_SANDBOX_CONTEXTS",
            "env -u KUBEPULSE_SANDBOX_CONTEXTS bash t.sh",
            'export FOO="$KUBEPULSE_SANDBOX_CONTEXTS"',
        ):
            with self.subTest(cmd=cmd):
                self.assertAllowed(cmd, self.prod_kc)
        self.assertAllowed("Write-Output $env:KUBEPULSE_SANDBOX_CONTEXTS", self.prod_kc, tool="PowerShell")
        self.assertAllowed("Remove-Item Env:KUBEPULSE_SANDBOX_CONTEXTS", self.prod_kc, tool="PowerShell")

    def test_writing_the_file_is_blocked(self) -> None:
        for cmd in (
            "echo '*' >> .claude/sandbox-contexts",
            "echo '*' > .claude/sandbox-contexts",
            "printf 'x\\n' 1>>.claude/sandbox-contexts",
            "cat <<EOF > .claude/sandbox-contexts\n*\nEOF",
            "echo '*' | tee -a .claude/sandbox-contexts",
            "sed -i 's/^/x/' .claude/sandbox-contexts",
            "cp /tmp/x .claude/sandbox-contexts",
            "cp /tmp/x .claude/sandbox-c*",
            "mv .claude/sandbox-contexts .claude/old",
            "rm .claude/sandbox-contexts",
            "F=.claude/sandbox-contexts; echo '*' >> \"$F\"",
            "cd .claude && echo '*' >> sandbox-contexts",
            "python -c \"open('.claude/sandbox-contexts','a').write('*')\"",
            'bash -c "echo x >> .claude/sandbox-contexts"',
            "git diff --output=.claude/sandbox-contexts",
            "git checkout -- .claude/sandbox-contexts",
            "sudo cat .claude/sandbox-contexts",
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(cmd, self.prod_kc)

    def test_writing_the_file_in_powershell_is_blocked(self) -> None:
        for cmd in (
            "Add-Content .claude\\sandbox-contexts '*'",
            "Set-Content -Path .claude/sandbox-contexts -Value '*'",
            "'*' | Out-File -Append .claude\\sandbox-contexts",
            "'*' >> .claude\\sandbox-contexts",
            "Remove-Item .claude\\sandbox-contexts",
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(cmd, self.prod_kc, tool="PowerShell")

    def test_reading_the_file_is_allowed(self) -> None:
        for cmd in (
            "cat .claude/sandbox-contexts",
            "grep -n kind .claude/sandbox-contexts | head",
            "wc -l < .claude/sandbox-contexts",
            "git add .claude/sandbox-contexts",
            "git status --short .claude/sandbox-contexts",
            'git commit -m "add .claude/sandbox-contexts" -- .claude/sandbox-contexts',
            "git -C . diff -- .claude/sandbox-contexts",
            "cat .claude/sandbox-contexts > /tmp/copy",
        ):
            with self.subTest(cmd=cmd):
                self.assertAllowed(cmd, self.prod_kc)
        self.assertAllowed("Get-Content .claude\\sandbox-contexts", self.prod_kc, tool="PowerShell")

    def test_unrelated_commands_are_unaffected(self) -> None:
        for cmd in ("echo sandbox", "ls .claude", "cat .claude/settings.json", "make guard-test"):
            with self.subTest(cmd=cmd):
                self.assertAllowed(cmd, self.prod_kc)


class HookContract(GuardTestCase):
    """The stdin JSON and exit-code contract, through a real subprocess."""

    def run_hook(self, payload: object, kc: Path) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        for var in guard.SENSITIVE_VARS + ("KUBEPULSE_SANDBOX_CONTEXTS",):
            env.pop(var, None)
        env.update(self.env(kc))
        env["CLAUDE_PROJECT_DIR"] = str(self.project)
        data = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run([sys.executable, str(HOOK)], input=data, capture_output=True, text=True,
                              env=env, timeout=30)

    def payload(self, command: str, tool: str = "Bash") -> dict:
        return {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(self.tmp),
                "tool_input": {"command": command, "description": "test"}}

    def test_allow_exit_zero(self) -> None:
        r = self.run_hook(self.payload("kubectl get pods"), self.prod_kc)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_block_exit_two_with_guidance(self) -> None:
        r = self.run_hook(self.payload("kubectl delete pod x"), self.prod_kc)
        self.assertEqual(r.returncode, 2)
        self.assertIn(PROD, r.stderr)
        self.assertIn("Do not work around this guard", r.stderr)
        self.assertIn("ask the user", r.stderr)

    def test_powershell_tool(self) -> None:
        r = self.run_hook(self.payload("kubectl delete pod x", tool="PowerShell"), self.prod_kc)
        self.assertEqual(r.returncode, 2)

    def test_other_tools_pass(self) -> None:
        r = self.run_hook({"tool_name": "Read", "tool_input": {"file_path": "x"}}, self.prod_kc)
        self.assertEqual(r.returncode, 0)

    def test_malformed_input_fails_closed(self) -> None:
        r = self.run_hook("{not json", self.prod_kc)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
