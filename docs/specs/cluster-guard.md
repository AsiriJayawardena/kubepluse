# Spec: cluster guard hook (Claude Code PreToolUse)

**Purpose.** Agents must never change a cluster the user did not mark as disposable. Once your kubeconfig also points at cloud clusters, an agent running `kubectl delete` or `helm uninstall` against the wrong context is the most likely serious accident. The guard turns the AGENTS.md rule into enforcement.

**Files.**
- `.claude/hooks/guard_kube_context.py`: Python 3, stdlib only.
- `.claude/hooks/tests/test_guard_kube_context.py`: the tests.
- `.claude/sandbox-contexts`: the allowlist. Only the user edits it.
- `.claude/settings.json`: registers the hook as below.

The implementation in this repository was written from this spec (the earlier `sentinel-agent-kit.zip` was not available). Run its tests with `make guard-test` or `python -m unittest discover -s .claude/hooks/tests -v`.

```json
{"hooks": {"PreToolUse": [{"matcher": "Bash|PowerShell", "hooks": [{"type": "command",
  "command": "for p in python python3 py; do if \"$p\" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' </dev/null >/dev/null 2>&1; then exec \"$p\" \"$CLAUDE_PROJECT_DIR/.claude/hooks/guard_kube_context.py\"; fi; done; echo '…no working Python 3.8+ interpreter found; blocking.' >&2; exit 2",
  "timeout": 15}]}]}}
```

Why the registration looks like this (2026-12-12):
- **Matcher `Bash|PowerShell`.** Claude Code on Windows also offers a PowerShell tool. A `Bash`-only matcher would let every PowerShell command past the guard.
- **Interpreter probe, not a bare `python3`.** On Windows, `python3` is often the Microsoft Store stub, which exits with code 9009. Claude Code treats any exit code other than 2 as a non-blocking hook error, so a bare `python3` fails **open**. The probe tries `python`, `python3` and `py` in turn, and exits 2 when none works.

## Contract

- **Input:** the hook JSON on stdin (`tool_name`, `tool_input.command`, `cwd`). `tool_name` `Bash` is parsed as a POSIX shell and `PowerShell` as PowerShell. Other tools are allowed.
- **Allow:** exit 0.
- **Block:** exit 2 with the reasons on stderr. The message must tell the agent not to work around the guard and to ask the user.
- **Allowlist:** glob patterns, one per line, `#` comments, from `.claude/sandbox-contexts`, plus `$KUBEPULSE_SANDBOX_CONTEXTS` (comma-separated) from the hook's own environment, that is, the environment the user started Claude Code with. The default is `kind-kubepulse-*`. Only the user changes either source; commands that try are blocked (rule 18). `testbed/lib.sh` reads the same two sources.

## Behaviour

1. A command that invokes no cluster tool (`kubectl`, `oc`, `helm`, `kind`, `calicoctl`) is always allowed.
2. **Read-only commands are allowed everywhere:**
   - kubectl: get, describe, logs, top, explain, api-resources, version, config, auth can-i, diff, wait, events, port-forward, `rollout status` and `rollout history`
   - any command with `--dry-run` (other than `none`)
   - helm: template, lint, show, list, status, get, history, repo, search, diff, and `--dry-run`
   - calicoctl: get, version, convert, `node status`, `ipam show`
   - kind: get, export, build, version
3. Mutating commands, including unknown kubectl plugins, are allowed only when the effective context matches the allowlist. The effective context is resolved in this order:
   1. `--context` (`--kube-context` for helm)
   2. a context set earlier in the same command by `kubectl config use-context X`
   3. the current context of the kubeconfig from `--kubeconfig`, an inline `KUBECONFIG=`, `export KUBECONFIG=`, or the environment
   4. otherwise, unknown. An unknown context blocks the command.
4. `kind create`, `kind delete` and `kind load` are allowed only for clusters named `kubepulse-*`. `--name` or `KIND_CLUSTER_NAME` decides; the default name `kind` is blocked. `kind delete clusters --all` is always blocked.
5. Deleting the `kube-system`, `kube-public`, `kube-node-lease` or `default` namespaces is blocked everywhere, sandboxes included.
6. **Parsing:**
   - Quote-aware. Drop comments and heredoc bodies, and treat newlines as separators.
   - Split on `; && || | & ( )`, including process substitution.
   - Analyse `$(...)` and backtick bodies even inside double quotes.
   - Follow `bash -c` / `sh -c` / `eval`, wrappers (`sudo`, `env VAR=…`, `timeout`, `watch`, `xargs`, `nice`, `nohup`), and `ssh` (remote context is unknown).
   - `docker exec` into a container named `kubepulse-*` (a kind node of a sandbox cluster) is allowed.
7. Fail closed: a command that names a cluster tool but cannot be parsed is blocked.
8. Scripts are opaque to the guard (`make …`, `./scenarios/…/inject.sh`). Every mutating script therefore checks its own context with `require_sandbox_context`.

### Additions to the behaviour above (2026-12-12)

These extend rules 2–7 in the safe direction. Each one has tests.

9. **More read-only verbs:**
   - kubectl: `api-versions`, `cluster-info`, `auth whoami`, `kustomize`, `completion`, `options`, `help`, `plugin`, `apply view-last-applied`
   - helm (local only): `version`, `env`, `help`, `completion`, `create`, `package`, `dependency`, `pull`, `verify`, `plugin`, `registry`
   - Any `--help` or `-h`
10. **Overrides of the target:**
    - kubectl `--server`/`-s` and `--cluster`, helm `--kube-apiserver` and `HELM_KUBEAPISERVER`: these replace the context's cluster, so the context counts as unknown.
    - `HELM_KUBECONTEXT` is honoured like `--kube-context`.
    - calicoctl `--config` makes the context unknown.
11. **Context switches within one command.** An earlier switch applies to later commands that use the same kubeconfig:
    - `kubectl config use-context` and `kubectl config set current-context`
    - `kubectl ctx` and `kubectx`
    - `kind create cluster` and `kind export kubeconfig` (to `kind-<name>`)
    - `kind delete`, `oc login`, `oc logout` and `oc project <name>` (to unknown)
12. **Environment tracking:**
    - Leading `VAR=` assignments apply to that command only.
    - `export`, `unset` and `env -i`/`-u` are followed.
    - An unexported `KUBECONFIG=x;` is ignored by the tool, so it doesn't count.
    - `cd` is followed for relative kubeconfig paths.
    - `source`, `.` and PowerShell dot-sourcing make `KUBECONFIG`, `HELM_KUBECONTEXT`, `HELM_KUBEAPISERVER` and `KIND_CLUSTER_NAME` unknown. So does any other mention of those names as a variable being set.
    - `sudo` without `-E` resets the environment, so the kubeconfig counts as unknown.
13. **Shell profiles.** The hook does not inherit exports from the shell profiles that the Bash and PowerShell tools load. If `~/.bashrc`, `~/.bash_profile`, `~/.profile`, `~/.zshrc` or a PowerShell profile sets one of the variables in rule 12, that variable counts as unknown. Mutating commands then need an explicit `--context` (or `--kube-context` or `--name`).
14. **Stdin fed to a shell:**
    - Heredocs and `<<<` strings given to `bash`/`sh` (and to `ssh`, which runs them remotely) are analysed as commands. Heredocs given to any other command, such as `cat` or `kubectl apply -f -`, are data.
    - Text that names a cluster tool and is piped into a shell or `Invoke-Expression` is blocked.
15. **More nested forms:**
    - reserved words and groups (`{ …; }`, `if`/`then`/`do`, `function f { … }`)
    - `find -exec`, `command`, `exec`, `time`, `stdbuf`, `doas`
    - `multipass exec`, `limactl shell` and `vagrant ssh -c` (remote, so the context is unknown)
    - `podman`/`nerdctl exec`
    - a command word built from a substitution that names a cluster tool, such as `$(which kubectl) delete …`, is blocked
16. **PowerShell dialect:**
    - single quotes with `''`, double quotes with backtick escapes and `$(…)` subexpressions
    - here-strings, kept as data; `#` and `<# … #>` comments; script blocks `{ }`
    - the call operator `&`, and assignments such as `$x = kubectl …`
    - `$env:KUBECONFIG = …` and `Remove-Item Env:KUBECONFIG`
    - `Invoke-Expression`/`iex`, `powershell`/`pwsh` with `-Command` or `-EncodedCommand` (decoded and analysed), `cmd /c`, and `Start-Process`
17. **Names.** Tool names are compared case-insensitively, without their directory or an `.exe`, `.cmd` or `.bat` suffix. An internal error in the guard blocks the command if it names a cluster tool or the allowlist (rule 18), and allows it otherwise.
18. **The allowlist is the user's.** Scripts check their own context through `testbed/lib.sh`, which honours `KUBEPULSE_SANDBOX_CONTEXTS` from its environment, and the settings deny rules cover only the Edit and Write tools. So the guard also blocks, at every nesting depth and with no cluster tool in sight:
    - **Setting `KUBEPULSE_SANDBOX_CONTEXTS`** in any form: `NAME=` (inline, `export`, `env`, `declare`, `local`, cmd `set`), `NAME+=`, `${NAME:=…}`, `export NAME`, `read NAME`, `printf -v NAME`, `setx`, `$env:NAME = …`, `Set-Item`/`New-Item env:NAME`, `Set-Variable` and `[Environment]::SetEnvironmentVariable`. Reading it, `unset` and `env -u` (which only narrow the list) stay allowed. The check is textual, so heredoc or here-string data that contains such an assignment is blocked too; write files like that with the Write tool.
    - **Writing `.claude/sandbox-contexts`:** an output redirection whose target names it, or any command naming it (or a glob under `.claude/`) that is not a plain reader. Readers are `cat`, `head`, `tail`, `less`, `more`, `grep`/`egrep`/`fgrep`, `wc`, `ls`, `stat`, `file`, `diff`, `cmp`, the `*sum` tools, PowerShell `Get-Content`/`gc`/`type`/`Select-String`/`Test-Path`/`Get-Item`/`Get-ChildItem`/`Get-FileHash`, cmd `type`/`findstr`, and `git` with `add`, `blame`, `check-ignore`, `commit`, `diff` (without `--output`), `grep`, `log`, `ls-files`, `show` or `status`. A pure assignment that names the file is blocked too, because the variable could be a later redirect target. Agents read the file with the Read tool.

Known limits (it is a seatbelt, not a sandbox):
- shell aliases and functions defined elsewhere
- variables used as command words (`$K delete …`)
- PowerShell remoting (`Invoke-Command -ComputerName`)
- tools run from container images (`docker run bitnami/kubectl …`)
- a script or program that writes `.claude/sandbox-contexts` or sets `KUBEPULSE_SANDBOX_CONTEXTS` without the command line naming either (rule 18 sees only the command text)

Agents must not use any of these to get around the guard (CLAUDE.md).

## Required tests (minimum)

| Case | Expect |
|---|---|
| `ls -la && git status`; `git commit -m "kubectl apply fix"`; `echo "kubectl delete pod x"` | allow |
| `kubectl get pods -A` on a production context | allow |
| `kubectl delete pod x` on production; on `kind-kubepulse-s1` | block; allow |
| `kubectl --context kind-kubepulse-s1 delete pod x` with current context production | allow |
| `kubectl delete pod x --context=<prod>` with current context sandbox | block |
| `kubectl apply -f m.yaml --dry-run=server`; `--dry-run=none` | allow; block |
| `KUBECONFIG=<sandbox kubeconfig> kubectl delete pod x`; `export KUBECONFIG=…;`; `env KUBECONFIG=…` | allow |
| Unknown context: delete; get | block; allow |
| `kubectl config use-context <prod> && kubectl delete pod x` | block |
| `kubectl delete ns kube-system` on a sandbox | block |
| `bash -c "kubectl drain n1"`; `echo "$(kubectl delete pod x)"`; ``echo `kubectl delete pod x` ``; `cat <(kubectl delete pod x)` | block |
| Heredoc body containing `kubectl delete`; a comment containing it | allow |
| `ssh host "kubectl delete pod x"`; `docker exec kubepulse-s1-control-plane kubectl delete pod x` | block; allow |
| `helm uninstall x` on production; `helm upgrade --install … --kube-context kind-kubepulse-s1` | block; allow |
| `kind delete cluster`; `kind delete clusters --all`; `kind delete cluster --name kubepulse-s1` | block; block; allow |
| `kubectl delete pod "x` (unbalanced quote) | block |

Additional required tests for rules 9–18 (all present in `.claude/hooks/tests/`):

| Case | Expect |
|---|---|
| `kind create cluster --name kubepulse-a && kubectl apply -f x.yaml` on production | allow |
| `kubectx <prod> && kubectl delete pod x` on a sandbox | block |
| `kubectl delete pod x --server https://…` on a sandbox | block |
| `source env.sh && kubectl delete pod x` on a sandbox; with `--context kind-kubepulse-s1` | block; allow |
| `KUBECONFIG=<sandbox>; kubectl delete pod x` (not exported) on an unset environment | block |
| `bash <<EOF` with `kubectl delete pod x` in the body; `echo "kubectl delete pod x" \| bash` | block; block |
| `{ kubectl delete pod x; }`; `find . -exec kubectl apply -f {} \;`; `sudo kubectl delete pod x` | block |
| A profile exports `KUBECONFIG`: `kubectl delete pod x`; with `--context kind-kubepulse-s1` | block; allow |
| PowerShell: `kubectl get pods -A`; `kubectl delete pod x` on production | allow; block |
| PowerShell: `$env:KUBECONFIG = '<sandbox>'; kubectl delete pod x` on production | allow |
| PowerShell: `& 'kubectl.exe' delete pod x`; `ForEach-Object { kubectl delete pod $_ }`; `$o = kubectl delete pod x` | block |
| PowerShell: `iex '…'`, `powershell -Command "…"`, `-EncodedCommand`, `cmd /c "…"`, `Start-Process kubectl -ArgumentList …` | block |
| PowerShell: a here-string body containing `kubectl delete` piped to `Set-Content` | allow |
| Hook input that is not JSON | block (exit 2) |
| `KUBEPULSE_SANDBOX_CONTEXTS='*' bash testbed/up.sh`; `export KUBEPULSE_SANDBOX_CONTEXTS=x`; `bash -c "KUBEPULSE_SANDBOX_CONTEXTS=x make s"`; PowerShell `$env:KUBEPULSE_SANDBOX_CONTEXTS = '*'`; `setx KUBEPULSE_SANDBOX_CONTEXTS x` | block |
| `echo "$KUBEPULSE_SANDBOX_CONTEXTS"`; `unset KUBEPULSE_SANDBOX_CONTEXTS`; `env -u KUBEPULSE_SANDBOX_CONTEXTS bash t.sh` | allow |
| `echo '*' >> .claude/sandbox-contexts`; `tee -a .claude/sandbox-contexts`; `sed -i … .claude/sandbox-contexts`; `cp x .claude/sandbox-c*`; `F=.claude/sandbox-contexts`; PowerShell `Add-Content .claude\sandbox-contexts '*'`; `git diff --output=.claude/sandbox-contexts` | block |
| `cat .claude/sandbox-contexts`; `grep -n kind .claude/sandbox-contexts \| head`; `git add .claude/sandbox-contexts`; PowerShell `Get-Content .claude\sandbox-contexts` | allow |
