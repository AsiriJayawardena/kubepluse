#!/usr/bin/env bash
# testbed/tests/run.sh: tests for testbed/ and scenarios/ that need no cluster and no Docker.
#   1. bash -n on every script; bash 3.2 portability lint; LF line endings
#   2. shellcheck when installed (skipped with a notice otherwise)
#   3. lib.sh unit tests in a throwaway repository tree (sandbox patterns with guard parity,
#      require_sandbox_context, kc, load_profile, kind binary selection, cluster_kubeconfig,
#      emit_event, write_manifest, utc_now, wait_until, ratio_state)
#   4. profiles, pinned checksums and scenario contracts (run.sh --check, static script rules)
#   5. S1 verify.sh against a fake kubectl (healthy, degraded, impacted, probe error)
#   6. scenario_tool.py ground-truth matching
#   7. the Tier 2 VM recipe (testbed/vm/) against fake az, ssh, scp, ssh-keygen, multipass and kubectl:
#      provider dispatch, kubepulse-t2-* name guards, T2_ALLOW_CIDR, teardown before any create,
#      cost controls, down.sh, no account details printed, VXLAN on Azure, node facts over SSH
# Run: make test-testbed   (or bash testbed/tests/run.sh)
set -uo pipefail

ROOT_POSIX="$(cd "$(dirname "$0")/../.." && pwd)"
# shellcheck source=testbed/lib.sh
. "$ROOT_POSIX/testbed/lib.sh"
ROOT="$KP_ROOT"
[ -n "${KP_PY:-}" ] || {
  echo "no working Python 3.8+; cannot run the tests" >&2
  exit 1
}
# Tests define their own sandbox patterns; ignore any from the caller's environment.
unset KUBEPULSE_SANDBOX_CONTEXTS KIND_BIN

PASS=0
FAIL=0
FAILED_NAMES=""
ok() {
  PASS=$((PASS + 1))
  printf '  ok    %s\n' "$1"
}
nok() {
  FAIL=$((FAIL + 1))
  FAILED_NAMES="$FAILED_NAMES
  - $1"
  printf '  FAIL  %s\n' "$1"
  if [ -n "${2:-}" ]; then printf '%s\n' "$2" | sed 's/^/        /' | head -n 20; fi
}
check() { # name cmd...  (passes when cmd exits 0)
  local name="$1" out
  shift
  if out="$("$@" 2>&1)"; then ok "$name"; else nok "$name" "$out"; fi
}
check_fails() { # name cmd...  (passes when cmd exits non-zero)
  local name="$1" out
  shift
  if out="$("$@" 2>&1)"; then nok "$name (expected failure)" "$out"; else ok "$name"; fi
}
eq() { # name expected actual
  if [ "$2" = "$3" ]; then ok "$1"; else nok "$1" "expected: [$2]
actual:   [$3]"; fi
}
contains() { # name haystack needle
  case "$2" in
    *"$3"*) ok "$1" ;;
    *) nok "$1" "missing [$3] in:
$2" ;;
  esac
}
section() { printf '\n%s\n' "$*"; }

TMP="$(mktemp -d "${TMPDIR:-/tmp}/kp-tests.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

# ------------------------------------------------------------------ 1. syntax and portability
section "1. syntax, bash 3.2 portability, line endings"
SCRIPTS="$TMP/scripts.txt"
find "$ROOT_POSIX/testbed" "$ROOT_POSIX/scenarios" -type f \( -name '*.sh' -o -name '*.sh.example' \) | sort >"$SCRIPTS"
while IFS= read -r f; do
  rel="${f#"$ROOT_POSIX"/}"
  check "bash -n $rel" bash -n "$f"
done <"$SCRIPTS"

# Constructs that bash 3.2 (macOS) lacks. Comment lines are ignored; this file is excluded
# because it spells the patterns out.
lint_bash32() {
  local f="$1"
  grep -nE 'declare -[aA]*A|local -A|typeset -A|(^|[^A-Za-z0-9_#])(mapfile|readarray|coproc)([^A-Za-z0-9_]|$)|\$\{[A-Za-z_][A-Za-z0-9_]*(,,|\^\^|,|\^)\}|&>>|\|&|(declare|local) -n |\$\{[^}]*@[QEPAa]\}' "$f" |
    grep -vE '^[0-9]+:[[:space:]]*#'
}
while IFS= read -r f; do
  rel="${f#"$ROOT_POSIX"/}"
  [ "$rel" = testbed/tests/run.sh ] && continue
  hits="$(lint_bash32 "$f")"
  if [ -z "$hits" ]; then ok "bash 3.2 lint $rel"; else nok "bash 3.2 lint $rel" "$hits"; fi
done <"$SCRIPTS"

crlf=""
CR="$(printf '\r')"
while IFS= read -r f; do
  if grep -q "$CR" "$f"; then crlf="$crlf ${f#"$ROOT_POSIX"/}"; fi
done <<EOF
$(find "$ROOT_POSIX/testbed" "$ROOT_POSIX/scenarios" -type f \( -name '*.sh' -o -name '*.env' -o -name '*.yaml' -o -name '*.py' -o -name '*.md' -o -name '*.sha256' -o -name '*.example' \))
EOF
eq "LF line endings in testbed/ and scenarios/" "" "$crlf"

# ------------------------------------------------------------------ 2. shellcheck
section "2. shellcheck"
if command -v shellcheck >/dev/null 2>&1; then
  while IFS= read -r f; do
    rel="${f#"$ROOT_POSIX"/}"
    check "shellcheck $rel" sh -c 'cd "$1" && shellcheck -x -s bash -S warning "$2"' sh "$ROOT_POSIX" "$rel"
  done <"$SCRIPTS"
else
  echo "  skip  shellcheck is not installed (https://github.com/koalaman/shellcheck#installing)"
fi

# ------------------------------------------------------------------ 3. lib.sh unit tests
section "3. lib.sh"
# A throwaway repository tree with a copy of lib.sh, so tests control .claude/sandbox-contexts
# and the profiles without touching the real ones.
FAKE="$TMP/repo"
mkdir -p "$FAKE/testbed/profiles" "$FAKE/testbed/assets" "$FAKE/.claude" "$FAKE/bin" "$TMP/fakebin"
cp "$ROOT_POSIX/testbed/lib.sh" "$ROOT_POSIX/testbed/kpjson.py" "$FAKE/testbed/"
printf 'kind: Cluster\n' >"$FAKE/testbed/assets/kind.yaml"
printf 'KIND_CONFIG=testbed/assets/kind.yaml\nKIND_IMAGE=kindest/node:v1.0.0@sha256:00\nCNI=default\n' >"$FAKE/testbed/profiles/good.env"
printf 'KIND_CONFIG=testbed/assets/kind.yaml\nKIND_IMAGE=x\nCLUSTER_NAME=prod-cluster\n' >"$FAKE/testbed/profiles/badname.env"
printf 'KIND_CONFIG=testbed/assets/kind.yaml\nKIND_IMAGE=x\nCLUSTER_NAME=kubepulse-UPPER\n' >"$FAKE/testbed/profiles/badchars.env"
printf 'KIND_CONFIG=testbed/assets/kind.yaml\nKIND_IMAGE=x\nCNI=cilium\n' >"$FAKE/testbed/profiles/badcni.env"
printf 'KIND_CONFIG=testbed/assets/kind.yaml\nKIND_IMAGE=x\nCNI=calico\n' >"$FAKE/testbed/profiles/nocalicover.env"

# in_lib ROOT CODE: run CODE in a fresh bash that sourced ROOT/testbed/lib.sh.
in_lib() { bash -c 'set -euo pipefail; . "$0/testbed/lib.sh"; eval "$1"' "$1" "$2"; }
fake_lib() { in_lib "$FAKE" "$1"; }
real_lib() { in_lib "$ROOT_POSIX" "$1"; }

# sandbox_patterns
rm -f "$FAKE/.claude/sandbox-contexts"
eq "patterns: default without file or env" "kind-kubepulse-*" "$(env -u KUBEPULSE_SANDBOX_CONTEXTS bash -c 'set -euo pipefail; . "$0/testbed/lib.sh"; sandbox_patterns' "$FAKE")"
printf '# comment line\r\n\r\n   kind-kubepulse-*   # inline comment\r\nteam-sandbox-[ab]\r\n\ttabbed\t\n# kind-prod\nlast-no-newline' >"$FAKE/.claude/sandbox-contexts"
eq "patterns: file (comments, CRLF, blanks, inline #, no final newline)" \
  "kind-kubepulse-* team-sandbox-[ab] tabbed last-no-newline" \
  "$(env -u KUBEPULSE_SANDBOX_CONTEXTS bash -c '. "$0/testbed/lib.sh"; sandbox_patterns | tr "\n" " "' "$FAKE" | sed 's/ $//')"
eq "patterns: env appended, comma-separated and trimmed" \
  "kind-kubepulse-* team-sandbox-[ab] tabbed last-no-newline x-* y" \
  "$(KUBEPULSE_SANDBOX_CONTEXTS=' x-* , ,y ' fake_lib 'sandbox_patterns | tr "\n" " "' | sed 's/ $//')"
printf '# only comments\n\n' >"$FAKE/.claude/sandbox-contexts"
eq "patterns: env only (no default when env is set)" "only-*" \
  "$(KUBEPULSE_SANDBOX_CONTEXTS='only-*' fake_lib 'sandbox_patterns | tr "\n" " "' | sed 's/ $//')"
eq "patterns: empty file and empty env give the default" "kind-kubepulse-*" \
  "$(KUBEPULSE_SANDBOX_CONTEXTS='' fake_lib 'sandbox_patterns')"

# is_sandbox_context, compared with the guard hook's own implementation
printf 'kind-kubepulse-*\nteam-sandbox-[ab]\nexact-ctx\n' >"$FAKE/.claude/sandbox-contexts"
CONTEXTS="kind-kubepulse-s1 kind-kubepulse- kind-kubepulse-a/b Kind-KubePulse-s1 xkind-kubepulse-a kind-flavourfleet team-sandbox-a team-sandbox-c exact-ctx exact-ctx2 env-ctx-1 kind-kubepulse-calico-rr-v1-23"
bash_matches="$(KUBEPULSE_SANDBOX_CONTEXTS='env-ctx-*' fake_lib '
  for c in '"$CONTEXTS"'; do if is_sandbox_context "$c"; then echo "$c yes"; else echo "$c no"; fi; done')"
GUARD="$ROOT/.claude/hooks/guard_kube_context.py"
if [ -f "$ROOT_POSIX/.claude/hooks/guard_kube_context.py" ]; then
  # shellcheck disable=SC2086 # one argument per context
  py_matches="$(KUBEPULSE_SANDBOX_CONTEXTS='env-ctx-*' kp_py -c '
import fnmatch, importlib.util, os, sys
sys.dont_write_bytecode = True  # never write into .claude/hooks/__pycache__
spec = importlib.util.spec_from_file_location("guard", sys.argv[1])
guard = importlib.util.module_from_spec(spec)
sys.modules["guard"] = guard
spec.loader.exec_module(guard)
pats = guard.load_sandbox_patterns(sys.argv[2], os.environ)
for c in sys.argv[3:]:
    sys.stdout.write("%s %s\n" % (c, "yes" if any(fnmatch.fnmatchcase(c, p) for p in pats) else "no"))
' "$GUARD" "$(kp_native_path "$FAKE")" $CONTEXTS | tr -d '\r')"
  eq "is_sandbox_context matches the guard hook on $(echo "$CONTEXTS" | wc -w | tr -d ' ') contexts" "$py_matches" "$bash_matches"
else
  nok "guard hook not found at .claude/hooks/guard_kube_context.py"
fi
contains "is_sandbox_context: kind-kubepulse-s1 accepted" "$bash_matches" "kind-kubepulse-s1 yes"
contains "is_sandbox_context: kind-flavourfleet refused" "$bash_matches" "kind-flavourfleet no"
contains "is_sandbox_context: case-sensitive" "$bash_matches" "Kind-KubePulse-s1 no"
check_fails "is_sandbox_context: empty context refused" fake_lib 'is_sandbox_context ""'
printf 'kind-kubepulse-*\n' >"$FAKE/.claude/sandbox-contexts"

# require_sandbox_context
out="$(fake_lib 'require_sandbox_context kind-flavourfleet; echo SHOULD-NOT-REACH' 2>&1)"
rc=$?
eq "require_sandbox_context refuses a non-sandbox context (exit 1)" 1 "$rc"
contains "require_sandbox_context: refusal says not a sandbox" "$out" "is not a sandbox context"
contains "require_sandbox_context: refusal says ask the user" "$out" "ask the user"
check "require_sandbox_context accepts kind-kubepulse-x" fake_lib 'require_sandbox_context kind-kubepulse-x'
check "require_sandbox_context defaults to KCTX" fake_lib 'KCTX=kind-kubepulse-y; require_sandbox_context'
check_fails "require_sandbox_context refuses KCTX=prod" fake_lib 'KCTX=prod; require_sandbox_context'
check "require_sandbox_context falls back to the current context (sandbox)" fake_lib '
  kubectl() { [ "$*" = "config current-context" ] && echo kind-kubepulse-cur; }
  require_sandbox_context'
check_fails "require_sandbox_context falls back to the current context (prod refused)" fake_lib '
  kubectl() { [ "$*" = "config current-context" ] && echo gke_prod_cluster; }
  require_sandbox_context'
check_fails "require_sandbox_context with no context at all" fake_lib 'kubectl() { return 1; }; require_sandbox_context'

# kc
check_fails "kc refuses before require_sandbox_context" fake_lib 'kubectl() { echo "kubectl $*"; }; KCTX=kind-kubepulse-a; kc get nodes'
eq "kc pins --context after require_sandbox_context" "kubectl --context kind-kubepulse-a get nodes" \
  "$(fake_lib 'kubectl() { echo "kubectl $*"; }; KCTX=kind-kubepulse-a; require_sandbox_context 2>/dev/null; kc get nodes')"
check_fails "kc refuses when KCTX changes after the check" fake_lib '
  kubectl() { echo "kubectl $*"; }; KCTX=kind-kubepulse-a; require_sandbox_context 2>/dev/null; KCTX=kind-kubepulse-b; kc get nodes'
check_fails "calicoctl_k refuses before require_sandbox_context" fake_lib 'KCTX=kind-kubepulse-a; calicoctl_k get nodes'

# load_profile
eq "load_profile: names, context, absolute KIND_CONFIG" \
  "good kubepulse-good kind-kubepulse-good $(kp_native_path "$FAKE")/testbed/assets/kind.yaml default" \
  "$(CLUSTER_NAME=stale-prod KCTX=stale fake_lib 'load_profile good; echo "$PROFILE $CLUSTER_NAME $KCTX $KIND_CONFIG $CNI"')"
for bad in "" "../good" "a/b" "Good" "-good" "missing" "good.env" "good bad"; do
  check_fails "load_profile refuses '$bad'" fake_lib "load_profile '$bad'"
done
out="$(fake_lib 'load_profile badname' 2>&1)"
contains "load_profile refuses CLUSTER_NAME not starting with kubepulse-" "$out" "must start with kubepulse-"
check_fails "load_profile refuses invalid cluster name characters" fake_lib 'load_profile badchars'
check_fails "load_profile refuses an unknown CNI" fake_lib 'load_profile badcni'
check_fails "load_profile refuses Calico without CALICO_VERSION" fake_lib 'load_profile nocalicover'

# kind binary selection
printf '#!/usr/bin/env bash\nif [ "$1" = version ]; then echo "kind v0.20.0 go1.20.4 linux/amd64"; fi\nif [ "$1 $2" = "get kubeconfig" ]; then printf "apiVersion: v1\\nkind: Config\\n"; fi\n' >"$FAKE/bin/fake-kind"
chmod +x "$FAKE/bin/fake-kind"
printf '#!/usr/bin/env bash\necho "kind v0.30.0 go1.0 linux/amd64"\n' >"$FAKE/bin/kind-v0.30.0$KP_EXE"
chmod +x "$FAKE/bin/kind-v0.30.0$KP_EXE"
eq "kind_bin resolves a relative KIND_BIN against the repository root" "$(kp_native_path "$FAKE")/bin/fake-kind" \
  "$(cd "$TMP" && KIND_BIN=bin/fake-kind fake_lib 'kind_bin')"
check_fails "kind_bin: missing KIND_BIN is an error" fake_lib 'KIND_BIN=bin/nope kind_cmd version'
eq "kind_bin picks bin/kind-\$REQUIRED_KIND_VERSION" "$(kp_native_path "$FAKE")/bin/kind-v0.30.0$KP_EXE" \
  "$(env -u KIND_BIN bash -c '. "$0/testbed/lib.sh"; REQUIRED_KIND_VERSION=v0.30.0 kind_bin' "$FAKE")"
check "check_kind_version accepts the required version" fake_lib 'KIND_BIN=bin/fake-kind; REQUIRED_KIND_VERSION=v0.20.0; check_kind_version; [ "$KIND_VERSION" = v0.20.0 ]'
out="$(fake_lib 'KIND_BIN=bin/fake-kind; REQUIRED_KIND_VERSION=v0.99.0; PROFILE=good; check_kind_version' 2>&1)"
contains "check_kind_version refuses another version" "$out" "needs kind v0.99.0"

# cluster_kubeconfig (fake kind prints a stub kubeconfig; nothing real is read)
kcfg="$(fake_lib 'KIND_BIN=bin/fake-kind; load_profile good; cluster_kubeconfig --refresh' 2>/dev/null | tr -d '\r')"
eq "cluster_kubeconfig path" "$(kp_native_path "$FAKE")/.cache/kind/kubepulse-good/kubeconfig" "$kcfg"
eq "cluster_kubeconfig content" "apiVersion: v1 kind: Config" "$(tr '\n' ' ' <"$FAKE/.cache/kind/kubepulse-good/kubeconfig" | sed 's/ $//')"
if [ "$KP_OS" = windows ]; then
  echo "  skip  kubeconfig mode 600 (NTFS ignores chmod in Git Bash; see testbed/NOTES.md)"
else
  eq "cluster_kubeconfig mode 600" "-rw-------" "$(ls -l "$FAKE/.cache/kind/kubepulse-good/kubeconfig" | cut -c1-10)"
  eq "cluster_kubeconfig directory mode 700" "drwx------" "$(ls -ld "$FAKE/.cache/kind/kubepulse-good" | cut -c1-10)"
fi

# utc_now, wait_until, ratio_state
ts="$(fake_lib utc_now | tr -d '\r')"
if printf '%s' "$ts" | grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$'; then ok "utc_now format ($ts)"; else nok "utc_now format" "$ts"; fi
check "wait_until returns 0 on success" fake_lib 'wait_until 5 1 true'
check_fails "wait_until returns 1 on timeout" fake_lib 'wait_until 1 1 false'
check "wait_until retries until success" fake_lib "f='$TMP/wu'; rm -f \"\$f\"; attempt() { [ -f \"\$f\" ] && return 0; : >\"\$f\"; return 1; }; wait_until 5 1 attempt"
check_fails "wait_until rejects a non-numeric timeout" fake_lib 'wait_until x 1 true'
eq "ratio_state boundaries" "healthy healthy degraded degraded impacted impacted" \
  "$(fake_lib 'for v in 1 0.9 0.8999 0.5 0.4999 0; do printf "%s " "$(ratio_state $v 0.9 0.5)"; done' | sed 's/ $//')"

# emit_event
EV="$TMP/run/events.jsonl"
check "emit_event writes events" fake_lib "emit_event '$EV' setup_start scenario=S1 'msg=quote \" backslash \\ tab	unicode é' && emit_event '$EV' impact 'value:=0.25' 'ok:=true' 'nodes:=[\"a\",\"b\"]' latency_s:=12 && emit_event '$EV' inject ts=2026-12-12T00:00:00.000Z node=/var/run/x"
check "events.jsonl is valid JSON lines with ts and event" kp_py "$KP_JSON_PY" check-jsonl "$(kp_native_path "$EV")" --require ts,event
eq "emit_event: typed values" '0.25 true ["a","b"] 12' \
  "$(sed -n 2p "$EV" | kp_py "$KP_JSON_PY" fields - value ok nodes latency_s | tr '\t' ' ' | tr -d '\r')"
eq "emit_event: ts override and paths kept verbatim" "2026-12-12T00:00:00.000Z /var/run/x" \
  "$(sed -n 3p "$EV" | kp_py "$KP_JSON_PY" fields - ts node | tr '\t' ' ' | tr -d '\r')"
eq "emit_event: special characters round-trip" 'quote " backslash \ tab	unicode é' \
  "$(sed -n 1p "$EV" | kp_py "$KP_JSON_PY" get - msg | tr -d '\r')"
lines_before="$(wc -l <"$EV" | tr -d ' ')"
check_fails "emit_event refuses an unknown event" fake_lib "emit_event '$EV' not_an_event"
check_fails "emit_event refuses a bad key" fake_lib "emit_event '$EV' inject 'bad key=1'"
check_fails "emit_event refuses bad JSON" fake_lib "emit_event '$EV' inject 'v:={nope'"
eq "refused events are not written" "$lines_before" "$(wc -l <"$EV" | tr -d ' ')"

# write_manifest
MF="$TMP/run/manifest.json"
check "write_manifest writes a manifest" fake_lib "KIND_BIN=bin/fake-kind; load_profile good; write_manifest '$MF' scenario=S1 mode=fault seed:=7 tool_versions.extra=x models.provider=none"
check "manifest.json has every data-formats section 7 key" kp_py "$KP_JSON_PY" check-json "$(kp_native_path "$MF")" \
  --require git_sha,git_dirty,kb_tag,scenario,mode,profile,kind_version,node_image,cni,cni_version,tool_versions,models,seed,written_at
eq "manifest values" "S1 fault good v0.20.0 kindest/node:v1.0.0@sha256:00 default 7 x none" \
  "$(kp_py "$KP_JSON_PY" fields "$(kp_native_path "$MF")" scenario mode profile kind_version node_image cni seed tool_versions.extra models.provider | tr '\t' ' ' | tr -d '\r')"

MF2="$TMP/run/manifest2.json"
check "write_manifest keeps a multi-line JSON value intact" fake_lib "write_manifest '$MF2' 'testbed:={
  \"a\": 1,
  \"b\": [2, 3]
}' scenario=S1"
eq "write_manifest multi-line value parsed" "1 [2,3] S1" \
  "$(kp_py "$KP_JSON_PY" fields "$(kp_native_path "$MF2")" testbed.a testbed.b scenario | tr '\t' ' ' | tr -d '\r')"

# kpjson odds and ends
check_fails "kpjson: unknown command" kp_py "$KP_JSON_PY" nope
eq "kpjson get default" "dflt" "$(printf '{}' | kp_py "$KP_JSON_PY" get - missing dflt | tr -d '\r')"
eq "kpjson fields: missing keys print null" "1 null" "$(printf '{"a":1}' | kp_py "$KP_JSON_PY" fields - a b | tr '\t' ' ' | tr -d '\r')"
check "kpjson host-memory is JSON" sh -c '"$1" -I "$2" host-memory | "$1" -I "$2" check-json - --require total_bytes,available_bytes' sh "$KP_PY" "$KP_JSON_PY"
check "python sources compile" kp_py -c 'import sys; [compile(open(p, encoding="utf-8").read(), p, "exec") for p in sys.argv[1:]]' \
  "$ROOT/testbed/kpjson.py" "$ROOT/scenarios/lib/scenario_tool.py" "$ROOT/scenarios/lib/kpcore.py" "$ROOT/scenarios/lib/kpruntime.py"

# ------------------------------------------------------------------ 4. profiles and scenarios
section "4. profiles, pins and scenario contracts"
SUMS="$ROOT_POSIX/testbed/assets/calico/checksums.sha256"
for pf in "$ROOT_POSIX"/testbed/profiles/*.env; do
  p="$(basename "$pf" .env)"
  res="$(real_lib "load_profile $p; printf '%s|%s|%s|%s|%s|%s|%s\n' \"\$CLUSTER_NAME\" \"\$KCTX\" \"\$KIND_CONFIG\" \"\$KIND_IMAGE\" \"\$CNI\" \"\${CALICO_VERSION:-}\" \"\${REQUIRED_KIND_VERSION:-}\"" 2>&1)"
  IFS='|' read -r cn ctx cfg img cni cv rkv <<EOF
$res
EOF
  eq "profile $p: cluster kubepulse-$p" "kubepulse-$p" "$cn"
  check "profile $p: context is a sandbox" real_lib "is_sandbox_context '$ctx'"
  check "profile $p: KIND_CONFIG exists" test -f "$cfg"
  if printf '%s' "$img" | grep -Eq '@sha256:[0-9a-f]{64}$'; then ok "profile $p: node image pinned by digest"; else nok "profile $p: node image pinned by digest" "$img"; fi
  case "$rkv" in v[0-9]*) ok "profile $p: REQUIRED_KIND_VERSION $rkv" ;; *) nok "profile $p: REQUIRED_KIND_VERSION set" "$rkv" ;; esac
  if [ "$cni" = calico ]; then
    for os_arch in linux-amd64 linux-arm64 darwin-amd64 darwin-arm64 windows-amd64.exe; do
      check "profile $p: calicoctl-$cv-$os_arch pinned" grep -q "  calicoctl-$cv-$os_arch\$" "$SUMS"
    done
    check "profile $p: tigera-operator-$cv.yaml pinned" grep -q "  tigera-operator-$cv.yaml\$" "$SUMS"
  fi
done
eq "kind-calico.yaml: podSubnet matches the IPIP pool" "192.168.0.0/16 192.168.0.0/16" \
  "$(grep -h 'podSubnet:' "$ROOT_POSIX/testbed/assets/kind-calico.yaml" | awk '{print $2}') $(grep -h 'cidr:' "$ROOT_POSIX/testbed/assets/calico/installation-bgp-ipip.yaml" | awk '{print $3}')"
check "kind-calico.yaml disables the default CNI" grep -q 'disableDefaultCNI: true' "$ROOT_POSIX/testbed/assets/kind-calico.yaml"
check "Installation: bgp Enabled, IPIP, natOutgoing Enabled" sh -c 'grep -q "bgp: Enabled" "$1" && grep -q "encapsulation: IPIP" "$1" && grep -q "natOutgoing: Enabled" "$1"' sh "$ROOT_POSIX/testbed/assets/calico/installation-bgp-ipip.yaml"

for d in "$ROOT_POSIX"/scenarios/*/; do
  d="${d%/}"
  [ -f "$d/scenario.yaml" ] || continue
  s="$(basename "$d")"
  check "$s: run.sh --check" bash "$ROOT_POSIX/scenarios/run.sh" "$d" --check
  # Tier 2 scenarios (TIER=2) use testbed/vm/lib-vm.sh: load_vm_env, t2_kc and the vm_* helpers.
  tier="$(bash -c 'set +u; . "$1/scenario.env" >/dev/null 2>&1; printf "%s" "${TIER:-1}"' sh "$d")"
  for f in "$d"/*.sh "$d"/*.sh.example; do
    [ -f "$f" ] || continue
    rel="$s/$(basename "$f")"
    case "$(basename "$f")" in
      lib-*.sh) ;; # sourced libraries: they act only through the kubectl function they are given
      *)
        missing=""
        if [ "$tier" = 2 ]; then
          grep -q 'testbed/vm/lib-vm.sh' "$f" || missing="$missing source-lib-vm.sh"
          grep -q 'scenario.env' "$f" || missing="$missing source-scenario.env"
          grep -q '^load_vm_env' "$f" || missing="$missing load_vm_env"
          grep -q '^require_sandbox_context "\$T2_CONTEXT"' "$f" || missing="$missing require_sandbox_context"
          eq "$rel: sources lib-vm.sh, load_vm_env, require_sandbox_context (Tier 2)" "" "$missing"
        else
          grep -q 'testbed/lib.sh' "$f" || missing="$missing source-lib.sh"
          grep -q 'scenario.env' "$f" || missing="$missing source-scenario.env"
          grep -q '^load_profile ' "$f" || missing="$missing load_profile"
          grep -q '^require_sandbox_context ' "$f" || missing="$missing require_sandbox_context"
          eq "$rel: sources lib.sh, load_profile, require_sandbox_context" "" "$missing"
        fi
        ;;
    esac
    bare="$(grep -nE '(^|[;&|({[:space:]])kubectl[[:space:]]' "$f" | grep -vE '^[0-9]+:[[:space:]]*#')"
    eq "$rel: no bare kubectl (use kc)" "" "$bare"
    if [ "$tier" = 2 ]; then
      bare="$(grep -nE '(^|[;&|({[:space:]])(az|ssh|scp|multipass)[[:space:]]' "$f" | grep -vE '^[0-9]+:[[:space:]]*#')"
      eq "$rel: no bare az, ssh, scp or multipass (use the vm_* helpers)" "" "$bare"
    fi
  done
  if [ "$tier" = 2 ]; then
    # The expected findings name Tier 2 nodes; they must be nodes of this scenario's cluster.
    t2_env="$(bash -c 'set +u; . "$1/scenario.env" >/dev/null 2>&1; printf "%s %s" "$T2_NAME" "$T2_WORKERS"' sh "$d")"
    t2_name="${t2_env% *}"
    t2_workers="${t2_env#* }"
    names="$(kp_py -c '
import sys, yaml
d = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
for f in (d.get("ground_truth", {}).get("pre_change", {}).get("expected_findings") or []):
    print((f.get("object") or {}).get("name", ""))
' "$(kp_native_path "$d/scenario.yaml")" | tr -d '\r')"
    bad=""
    for n in $names; do
      case "$n" in
        "kubepulse-t2-$t2_name-cp") ;;
        "kubepulse-t2-$t2_name-w"[1-9]) [ "${n##*-w}" -le "$t2_workers" ] || bad="$bad $n" ;;
        *) bad="$bad $n" ;;
      esac
    done
    eq "$s: expected findings name nodes of kubepulse-t2-$t2_name" "" "$bad"
  fi
done
S10D="$ROOT_POSIX/scenarios/S10-clean-upgrade"
if [ -d "$S10D" ]; then
  eq "S10: workload image matches scenario.env PROBE_IMAGE" \
    "$(bash -c '. "$1/scenario.env"; echo "$PROBE_IMAGE"' sh "$S10D")" \
    "$(grep -h 'image:' "$S10D/manifests/workload.yaml" | awk '{print $2}' | sort -u)"
fi

# S1 cross-file consistency
S1="$ROOT_POSIX/scenarios/S1-reddit-rr"
if [ -d "$S1" ]; then
  s1_env="$(bash -c '. "$0/scenario.env"; echo "$PROBE_IMAGE|$PROFILE"' "$S1")"
  probe_image="${s1_env%%|*}"
  s1_profile="${s1_env#*|}"
  eq "S1: probe image in scenario.env matches manifests/probe.yaml" "$probe_image" \
    "$(grep -h 'image:' "$S1/manifests/probe.yaml" | awk '{print $2}')"
  profile_vals="$(real_lib "load_profile $s1_profile; echo \"\$KIND_IMAGE|\$CALICO_VERSION|\$REQUIRED_KIND_VERSION\"")"
  yaml_vals="$("$KP_PY" -c '
import sys, yaml
d = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
t = d["testbed"]
sys.stdout.write("%s|%s|%s\n%s\n%s\n" % (t["node_image"], t["cni"]["version"], t["kind_version"], t["probe_image"], t["profile"]))
' "$(kp_native_path "$S1/scenario.yaml")" | tr -d '\r')"
  eq "S1: scenario.yaml testbed matches the profile (image, Calico, kind)" "$profile_vals" "$(printf '%s\n' "$yaml_vals" | sed -n 1p)"
  eq "S1: scenario.yaml probe_image matches scenario.env" "$probe_image" "$(printf '%s\n' "$yaml_vals" | sed -n 2p)"
  eq "S1: scenario.yaml profile matches scenario.env" "$s1_profile" "$(printf '%s\n' "$yaml_vals" | sed -n 3p)"
  live_env() { S1_LIVE="$1" bash -c '. "$0/scenario.env" && echo "$PROFILE|$TARGET_VERSION|${SCENARIO_VARIANT:-}|${ACTION_ON_EVENT:-}|${PRECHANGE_MATCH:-}"' "$S1"; }
  eq "S1: S1_LIVE=1 selects the live variant" "calico-rr|1.32|live|cp_upgraded|control" "$(live_env 1)"
  eq "S1: the default has no variant and no held action" "calico-rr-v1-23|1.24|||" "$(live_env 0)"
  check_fails "S1: S1_LIVE other than 0 or 1 is refused" live_env yes
  check "S1: the live variant meets the contract" env S1_LIVE=1 bash "$ROOT_POSIX/scenarios/run.sh" "$S1" --check
  check "S1: steps.sh does nothing without S1_LIVE" bash "$S1/steps.sh" "$TMP/s1-steps.jsonl"
  check "S1: inject.sh makes exactly one cluster call" sh -c '[ "$(grep -cE "^[[:space:]]*kc " "$1")" = 1 ]' sh "$S1/inject.sh"
fi

# runner argument handling (none of these reach a cluster)
check_fails "run.sh: no arguments" bash "$ROOT_POSIX/scenarios/run.sh"
check_fails "run.sh: unknown option" bash "$ROOT_POSIX/scenarios/run.sh" "$S1" --bogus
check_fails "run.sh: missing directory" bash "$ROOT_POSIX/scenarios/run.sh" "$TMP/nope"
check_fails "run.sh: invalid --run-id" bash "$ROOT_POSIX/scenarios/run.sh" "$S1" --run-id 'a/b'
out="$(bash "$ROOT_POSIX/scenarios/run.sh" "$ROOT_POSIX/scenarios/_template" 2>&1)"
contains "run.sh: refuses to run the template" "$out" "is a template"

# reportable rule: extract not_reportable_reason from the runner and exercise it
sed -n '/^# BEGIN not_reportable_reason/,/^# END not_reportable_reason/p' "$ROOT_POSIX/scenarios/run.sh" >"$TMP/nr.sh"
nr() { # FRESH ERRORS LAST_PROBE_OK
  bash -c '. "$1"; FRESH="$2"; ERRORS="$3"; LAST_PROBE_OK="$4"; not_reportable_reason' sh "$TMP/nr.sh" "$1" "$2" "$3"
}
eq "reportable: fresh, no errors, last probe ok" "" "$(nr true '' true)"
contains "not reportable: errors recorded" "$(nr true '"snapshot_post_failed"' true)" "snapshot_post_failed"
contains "not reportable: last verify probe failed" "$(nr true '' false)" "impact window not fully observed"
contains "not reportable: reused cluster" "$(nr false '' true)" "reused cluster"
contains "run.sh result.json records not_reportable_reason" "$(cat "$ROOT_POSIX/scenarios/run.sh")" 'nr_reason="not_reportable_reason=$reason"'

# the held action: extract wait_action_point and exercise it with a fake steps.sh
sed -n '/^# BEGIN wait_action_point/,/^# END wait_action_point/p' "$ROOT_POSIX/scenarios/run.sh" >"$TMP/wap.sh"
wap() { # STEPS-COMMAND TIMEOUT_S
  rm -f "$TMP/wap.jsonl"
  bash -c '. "$1"; EVENTS="$2"; export EVENTS; bash -c "$3" & STEPS_PID=$!; wait_action_point cp_upgraded "$4"; rc=$?; kill "$STEPS_PID" 2>/dev/null; exit $rc' \
    sh "$TMP/wap.sh" "$TMP/wap.jsonl" "$1" "$2"
}
emit_cp="$(kp_py "$KP_JSON_PY" event cp_upgraded node=cp | tr -d '\r')"
check "held action: starts at the steps.sh event" wap "sleep 1; echo '$emit_cp' >>\"\$EVENTS\"; sleep 20" 15
check "held action: an event written just before steps.sh ends counts" wap "echo '$emit_cp' >>\"\$EVENTS\"" 15
check_fails "held action: steps.sh ends without the event" wap "echo '{\"event\":\"step_start\"}' >>\"\$EVENTS\"; exit 1" 15
check_fails "held action: the wait times out" wap "sleep 20" 2

# ------------------------------------------------------------------ 5. S1 verify.sh with a fake kubectl
section "5. S1 verify.sh against a fake kubectl (no cluster)"
# The fake answers `get pods` with 4 probe pods on 4 nodes and `exec ... sh -c SCRIPT probe W H IP...`
# with "<ip> ok|fail" per FAKE_KUBECTL_MODE: ok, fail, half (fail for IPs ending in .1: 6 of 12 pairs),
# exec-error, get-error. Every call must carry --context kind-kubepulse-*.
cat >"$TMP/fakebin/kubectl" <<'FAKE_EOF'
#!/usr/bin/env bash
ctx=""
[ "${1:-}" = --context ] && ctx="$2"
case "$ctx" in kind-kubepulse-*) ;; *) echo "fake kubectl: refusing context '$ctx'" >&2; exit 99 ;; esac
mode="${FAKE_KUBECTL_MODE:-ok}"
case " $* " in
  *" get pods "*)
    [ "$mode" = get-error ] && { echo "fake: connection refused" >&2; exit 1; }
    printf 'probe-a cp 192.168.0.1 Running \nprobe-b w1 192.168.1.1 Running \nprobe-c w2 192.168.2.2 Running \nprobe-d w3 192.168.3.3 Running \nprobe-e w3 192.168.3.9 Pending \n'
    ;;
  *" exec "*)
    [ "$mode" = exec-error ] && { echo "fake: exec failed" >&2; exit 1; }
    while [ $# -gt 0 ] && [ "$1" != probe ]; do shift; done
    shift 3
    for ip in "$@"; do
      case "$mode:$ip" in
        fail:*) echo "$ip fail" ;;
        half:*.1) echo "$ip fail" ;;
        *) echo "$ip ok" ;;
      esac
    done
    ;;
  *) echo "fake kubectl: unexpected call: $*" >&2; exit 98 ;;
esac
FAKE_EOF
chmod +x "$TMP/fakebin/kubectl"
run_verify() { # mode -> "exit|state|value|total"
  local out rc
  out="$(PATH="$TMP/fakebin:$PATH" FAKE_KUBECTL_MODE="$1" bash "$S1/verify.sh" 2>/dev/null)"
  rc=$?
  printf '%s|%s\n' "$rc" "$(printf '%s' "$out" | tail -n 1 | kp_py "$KP_JSON_PY" fields - state value total | tr '\t' '|' | tr -d '\r')"
}
eq "verify.sh healthy (12/12 pairs)" "0|healthy|1.0|12" "$(run_verify ok)"
eq "verify.sh impacted (0/12)" "10|impacted|0.0|12" "$(run_verify fail)"
eq "verify.sh degraded (6/12)" "11|degraded|0.5|12" "$(run_verify half)"
eq "verify.sh probe error when exec fails" "2|error|null|null" "$(run_verify exec-error)"
eq "verify.sh probe error when get fails" "2|error|null|null" "$(run_verify get-error)"
line="$(PATH="$TMP/fakebin:$PATH" FAKE_KUBECTL_MODE=half bash "$S1/verify.sh" 2>/dev/null | tail -n 1)"
check "verify.sh prints one JSON line with ts, metric, value, state" sh -c 'printf "%s\n" "$3" | "$1" -I "$2" check-jsonl - --require ts,metric,value,state' sh "$KP_PY" "$KP_JSON_PY" "$line"

# ------------------------------------------------------------------ 6. ground-truth matching
section "6. scenario_tool.py match-findings"
mk_findings() { # severity -> findings.json path
  printf '{"format":"kubepulse-findings/v1","findings":[{"kb_id":"k8s-1.24-kubeadm-master-label-removed","severity":"%s","object":{"apiVersion":"crd.projectcalico.org/v1","kind":"BGPPeer","namespace":null,"name":"peer-with-route-reflectors"},"field":"spec.peerSelector"}]}\n' "$1" >"$TMP/findings-$1.json"
  kp_native_path "$TMP/findings-$1.json"
}
S1Y="$(kp_native_path "$S1/scenario.yaml")"
match() { "$KP_PY" "$ROOT/scenarios/lib/scenario_tool.py" match-findings "$1" "$S1Y" | kp_py "$KP_JSON_PY" get - status | tr -d '\r'; }
eq "match-findings: critical finding matches S1" matched "$(match "$(mk_findings critical)")"
eq "match-findings: high meets min_severity" matched "$(match "$(mk_findings high)")"
eq "match-findings: medium is a miss" missed "$(match "$(mk_findings medium)")"
printf '{"findings":[]}\n' >"$TMP/findings-empty.json"
eq "match-findings: no findings is a miss" missed "$(match "$(kp_native_path "$TMP/findings-empty.json")")"

# control runs: no high-or-above finding besides control.expected_findings
cat >"$TMP/ctl.yaml" <<'YEOF'
control:
  expected_findings:
    - {kb_id: readiness-x, object: {kind: PodDisruptionBudget, name: allowed}}
YEOF
mk_ctl() { # severity kb_id name -> findings path
  printf '{"findings":[{"kb_id":"%s","severity":"%s","object":{"kind":"PodDisruptionBudget","name":"%s"}}]}\n' "$2" "$1" "$3" >"$TMP/ctl-$1-$3.json"
  kp_native_path "$TMP/ctl-$1-$3.json"
}
ctl() { "$KP_PY" "$ROOT/scenarios/lib/scenario_tool.py" match-findings "$1" "$(kp_native_path "$TMP/ctl.yaml")" --control | kp_py "$KP_JSON_PY" get - status | tr -d '\r'; }
eq "match-findings --control: documented high finding is clean" clean "$(ctl "$(mk_ctl high readiness-x allowed)")"
eq "match-findings --control: undocumented high finding" unexpected_high "$(ctl "$(mk_ctl high readiness-x other)")"
eq "match-findings --control: undocumented medium finding is clean" clean "$(ctl "$(mk_ctl medium readiness-y other)")"

# ------------------------------------------------------------------ kpcore.py (S14, S15 incident checks)
section "kpcore.py: metrics parsing, statuses, amend (no cluster)"
KPCORE="$ROOT/scenarios/lib/kpcore.py"
check "kpcore: metrics summary, type rises, overall status" kp_py -c '
import importlib.util, sys
spec = importlib.util.spec_from_file_location("kpcore", sys.argv[1])
k = importlib.util.module_from_spec(spec)
spec.loader.exec_module(k)
text = "\n".join([
    "# TYPE kubepulse_core_incidents_open gauge",
    "kubepulse_core_incidents_open{type=\"node_down\"} 1.0",
    "kubepulse_core_incidents_open{type=\"image_pull\"} 0.0",
    "kubepulse_core_agents{state=\"silent\"} 1.0",
    "kubepulse_core_rollouts_active 0.0",
    "kubepulse_core_sse_events_total{type=\"change.recorded\"} 7.0",
])
m = k.core_summary(k.parse_metrics(text))
assert m["open"]["node_down"] == 1.0 and m["open"]["crash_loop"] == 0.0, m["open"]
assert m["agents"]["silent"] == 1.0 and m["rollouts_active"] == 0.0, m
base = k.core_summary(k.parse_metrics(text.replace("type=\"node_down\"} 1.0", "type=\"node_down\"} 0.0")))
rises = k.type_rises([{"metrics": base}, {"metrics": m}])
assert rises["node_down"] == 1.0 and rises["image_pull"] == 0.0, rises
c = k.check
assert k.overall([c("a", "", "pass", ""), c("b", "", "fail", "", required=False)]) == "pass"
assert k.overall([c("a", "", "pass", ""), c("b", "", "skipped", "")]) == "partial"
assert k.overall([c("a", "", "fail", ""), c("b", "", "skipped", "")]) == "fail"
assert k.parse_ts("2026-12-19T12:00:00Z") is not None and k.parse_ts("2026-12-19T12:00:00.5+00:00").microsecond == 500000
assert k.secs_between(k.parse_ts("2026-12-19T12:00:00Z"), k.parse_ts("2026-12-19T12:02:30.500Z")) == 150.5
' "$(kp_native_path "$KPCORE")"
check "kpcore S15: incident pick (opened, escalated, unrelated) and T_detect" kp_py -c '
import importlib.util, sys
spec = importlib.util.spec_from_file_location("kpcore", sys.argv[1])
k = importlib.util.module_from_spec(spec)
spec.loader.exec_module(k)
P = k.parse_ts
NK = "/Node//n2"
TI = P("2026-12-20T10:57:33Z")
def inc(i, typ, opened, ent=NK, trig=()):
    return {"id": i, "type": typ, "opened_at": opened, "reopened_at": None, "entity": {"kind": "node", "key": ent}, "triggers": list(trig)}
silent = {"kind": "rule", "ref": "agent_silent:" + NK, "ts": "2026-12-20T10:57:57Z"}
ready = {"kind": "reason", "ref": NK + "#Ready=Unknown", "ts": "2026-12-20T10:58:08Z"}
old_det = {"kind": "detection", "ref": "d_1", "ts": "2026-12-20T10:51:00Z"}
def pick(items, details):
    return k.s15_pick_incident(items, lambda i: details.get(i), TI, NK)
# opened after inject
a = inc("i_a", "node_down", "2026-12-20T10:59:30Z", trig=[silent, ready])
got, case, tr = pick([a], {"i_a": a})
assert got is a and case == "opened" and len(tr) == 2, (case, tr)
c, ts, basis = k.s15_opened_check(case, "i_a", tr, None, TI, 180, NK, NK, a["opened_at"])
assert c["status"] == "pass" and ts == a["opened_at"] and c["value"]["case"] == "opened" and c["value"]["first_fault_trigger_ts"] == silent["ts"], c
# escalated: open before inject, node_down at the end, fault triggers after inject
b = inc("i_b", "node_down", "2026-12-20T10:51:30Z", trig=[old_det, silent, ready])
got, case, tr = pick([b], {"i_b": b})
assert got is b and case == "escalated" and [t["ref"] for t in tr] == [silent["ref"], ready["ref"]], (case, tr)
c, ts, basis = k.s15_opened_check(case, "i_b", tr, None, TI, 180, NK, NK, b["opened_at"])
assert c["status"] == "pass" and ts == ready["ts"] and "lower bound" in basis and "approximation" in c["detail"], c
wd = {"incident_id": "i_b", "escalated": True, "ts": "2026-12-20T10:58:14Z", "ts_basis": "poll"}
c, ts, basis = k.s15_opened_check(case, "i_b", tr, wd, TI, 180, NK, NK, b["opened_at"])
assert ts == "2026-12-20T10:58:14Z" and c["value"]["case"] == "escalated", c
c, ts, basis = k.s15_opened_check(case, "i_b", tr, wd, TI, 20, NK, NK, b["opened_at"])
assert c["status"] == "fail", c
# unrelated incidents pick nothing: no fault trigger, other type, other entity, triggers before inject
e1 = inc("i_c", "node_down", "2026-12-20T10:51:30Z", trig=[old_det])
e2 = inc("i_d", "node_pressure", "2026-12-20T10:51:30Z", trig=[silent, ready])
e3 = inc("i_e", "node_down", "2026-12-20T10:51:30Z", ent="/Node//n3", trig=[silent, ready])
early = {"kind": "rule", "ref": "agent_silent:" + NK, "ts": "2026-12-20T10:50:00Z"}
e4 = inc("i_f", "node_down", "2026-12-20T10:51:30Z", trig=[early])
for e in (e1, e2, e3, e4):
    got, case, tr = pick([e], {e["id"]: e})
    assert got is None and case == "none" and tr == [], (e["id"], case)
' "$(kp_native_path "$KPCORE")"
mkdir -p "$TMP/gt"
printf '{"checks":[{"id":"x","expect":"","status":"skipped","detail":"pending","required":true}],"status":"partial"}\n' >"$TMP/gt/ground-truth.json"
check "kpcore amend: sets a check and recomputes the status" kp_py "$KPCORE" amend --run-dir "$(kp_native_path "$TMP/gt")" --id x --status pass --detail "amended"
eq "kpcore amend: status after amend" pass "$(kp_py "$KP_JSON_PY" get "$(kp_native_path "$TMP/gt/ground-truth.json")" status | tr -d '\r')"
check_fails "kpcore check: S14 fault needs --variant" kp_py "$KPCORE" check --context kind-kubepulse-x --run-dir "$(kp_native_path "$TMP/gt")" \
  --scenario S14 --mode fault --window-s 1 --namespace s14 --selector a=b

# ------------------------------------------------------------------ kpruntime.py (S4, S5, S7, S8 runtime checks)
# kp_warmup with the wait and the core pod faked: the events are legal and the summary line is written
warm() { # SECONDS
  rm -rf "$TMP/warm"
  mkdir -p "$TMP/warm"
  (
    KP_RUN_DIR="$TMP/warm" KP_EVENTS="$TMP/warm/events.jsonl" SCENARIO_ID=S7
    # shellcheck source=scenarios/lib/kpcore.sh
    . "$ROOT_POSIX/scenarios/lib/kpcore.sh"
    kc() { return 0; }
    kp_warmup "$1"
  ) 2>/dev/null
}
check "kp_warmup runs to its end" warm 1
eq "kp_warmup marks the healthy time in events.jsonl" "warmup_start warmup_done" \
  "$(sed -n 's/.*"event":"\([a-z_]*\)".*/\1/p' "$TMP/warm/events.jsonl" 2>/dev/null | tr '\n' ' ' | sed 's/ $//')"
check "kp_warmup records which models exist" grep -q '"holt-winters"' "$TMP/warm/artifacts/warmup/models.jsonl"
check_fails "kp_warmup refuses a value that is not a number" warm soon

# kp_background_load with a fake kubectl: off unless asked for, and only its own namespace
load() { # VALUE  (prints the kubectl calls)
  (
    KP_BACKGROUND_LOAD="$1" SCENARIO_ID=S7
    # shellcheck source=scenarios/lib/kpcore.sh
    . "$ROOT_POSIX/scenarios/lib/kpcore.sh"
    kc() { printf '%s\n' "$*"; }
    kp_background_load
  ) 2>/dev/null
}
LOAD_YAML="$ROOT_POSIX/scenarios/lib/background-load.yaml"
eq "the background load is off by default" "" "$(load 0)"
contains "the background load applies its manifest" "$(load 1)" "scenarios/lib/background-load.yaml"
eq "the background load waits for its two Deployments" 2 "$(load 1 | grep -c -- '-n background-load rollout status')"
check_fails "the background load refuses any other value" load yes
eq "every image of the background load is pinned by digest" "$(grep -c 'image: ' "$LOAD_YAML")" \
  "$(grep -c 'image: [a-z0-9./:-]*@sha256:[0-9a-f]\{64\}$' "$LOAD_YAML")"
eq "the background load stays in its own namespace" background-load \
  "$(sed -n 's/^  namespace: //p' "$LOAD_YAML" | sort -u)"
check_fails "the background load uses no host path, scratch volume or ServiceAccount token" \
  grep -qE 'hostPath|emptyDir|hostNetwork|privileged: true|automountServiceAccountToken: true' "$LOAD_YAML"

section "kpruntime.py: detection filters, recommendation attribution, rule counters (no cluster)"
KPRUNTIME="$ROOT/scenarios/lib/kpruntime.py"
check "kpruntime selftest" kp_py "$KPRUNTIME" selftest
check_fails "kpruntime check: S1 needs --node and --rollout-name" kp_py "$KPRUNTIME" check --context kind-kubepulse-x \
  --run-dir "$(kp_native_path "$TMP/gt")" --scenario S1 --mode fault --window-s 1
check_fails "kpruntime check: S4 needs --node and --rollout-name" kp_py "$KPRUNTIME" check --context kind-kubepulse-x \
  --run-dir "$(kp_native_path "$TMP/gt")" --scenario S4 --mode fault --window-s 1
check_fails "kpruntime check: S8 needs --namespace, --selector, --deployment" kp_py "$KPRUNTIME" check --context kind-kubepulse-x \
  --run-dir "$(kp_native_path "$TMP/gt")" --scenario S8 --mode fault --window-s 1
mkdir -p "$TMP/s8"
SCENARIO_DIR="$ROOT_POSIX/scenarios/S8-bad-app-rollout"
# shellcheck source=scenarios/S8-bad-app-rollout/lib-s8.sh
. "$SCENARIO_DIR/lib-s8.sh"
s8_render v2 8081 "$TMP/s8/v2.yaml"
contains "S8: s8_render sets the version" "$(cat "$TMP/s8/v2.yaml")" 'value: "v2"'
contains "S8: s8_render sets the readiness port" "$(cat "$TMP/s8/v2.yaml")" 'port: 8081'
unset SCENARIO_DIR

# ------------------------------------------------------------------ 7. Tier 2 VM recipe (fakes only)
section "7. Tier 2 VM recipe: providers, Azure guards, node facts over SSH (fake az, ssh, scp, multipass, kubectl)"
# Everything runs in a throwaway copy of the repository with fake binaries first on PATH. Nothing
# reaches Azure, a VM or a cluster: the fakes refuse to run without their state directory, and every
# call is logged to $T2LOG so the tests can check the order and the arguments.
lacks() { # name haystack needle
  case "$2" in
    *"$3"*) nok "$1" "unexpected [$3] in:
$2" ;;
    *) ok "$1" ;;
  esac
}
T2R="$TMP/t2repo"
T2BIN="$TMP/t2bin"
T2REMOTE="$TMP/t2remote"
T2STATE="$TMP/t2state"
T2LOG="$TMP/t2.log"
mkdir -p "$T2R/testbed/vm" "$T2R/testbed/assets" "$T2R/core/kubepulse" "$T2R/scenarios/lib" "$T2BIN" "$T2REMOTE" "$T2STATE"
cp "$ROOT_POSIX/testbed/lib.sh" "$ROOT_POSIX/testbed/kpjson.py" "$ROOT_POSIX/testbed/snapshot.py" "$T2R/testbed/"
cp "$ROOT_POSIX"/testbed/vm/* "$T2R/testbed/vm/"
cp -r "$ROOT_POSIX/testbed/assets/calico" "$T2R/testbed/assets/"
cp "$ROOT_POSIX/core/kubepulse/__init__.py" "$T2R/core/kubepulse/"
mkdir -p "$T2R/core/kubepulse/snapshot"
cp "$ROOT_POSIX"/core/kubepulse/snapshot/*.py "$T2R/core/kubepulse/snapshot/"
cp "$ROOT_POSIX/scenarios/run.sh" "$ROOT_POSIX/scenarios/run-t2.sh" "$T2R/scenarios/"
cp "$ROOT_POSIX/scenarios/lib/scenario_tool.py" "$T2R/scenarios/lib/"
for sd in S1-reddit-rr S9-removed-kubelet-flag S13-cgroup-v1; do cp -r "$ROOT_POSIX/scenarios/$sd" "$T2R/scenarios/"; done
AGENT_FIXTURES="$ROOT_POSIX/agent/internal/facts/testdata"

# Canary account details: GUID-shaped like real subscription and tenant ids. They must never appear
# in any output.
CANARY_SUB=0b1e2d3c-1111-4aaa-8bbb-c0ffee000001
CANARY_TEN=7e2a9c4d-2222-4bbb-8ccc-c0ffee000002
CANARY_MAIL=someone.canary@example.com

cat >"$T2BIN/az" <<'FAKE_EOF'
#!/usr/bin/env bash
state="${FAKE_STATE:?fake az: no FAKE_STATE}"
td=no
[ -s "${FAKE_TEARDOWN_PATH:-/nonexistent}" ] && td=yes
printf 'az %s [teardown=%s]\n' "$*" "$td" >>"${FAKE_LOG:?}"
arg() { local want="$1"; shift; while [ $# -gt 0 ]; do [ "$1" = "$want" ] && { printf '%s' "${2:-}"; return 0; }; shift; done; return 1; }
name="$(arg --name "$@" || arg -n "$@" || true)"
query="$(arg --query "$@" || true)"
ip_index() { case "$1" in *-cp) echo 4 ;; *-w1) echo 5 ;; *-w2) echo 6 ;; *) echo 9 ;; esac; }
case "$1 $2" in
  "account show")
    [ "${FAKE_AZ_LOGGED_OUT:-0}" = 1 ] && { echo "ERROR: Please run 'az login' to setup account." >&2; exit 1; }
    printf '{"id": "%s", "tenantId": "%s", "user": {"name": "%s"}, "isDefault": true}\n' "$CANARY_SUB" "$CANARY_TEN" "$CANARY_MAIL"
    ;;
  "group exists") if [ -f "$state/rg-$name" ]; then echo true; else echo false; fi ;;
  "group create") : >"$state/rg-$name"; printf '{"id": "/subscriptions/%s/resourceGroups/%s"}\n' "$CANARY_SUB" "$name" ;;
  "group delete") rm -f "$state/rg-$name" ;;
  "group list") ls "$state" 2>/dev/null | sed -n 's/^rg-\(kubepulse-t2-.*\)$/\1/p' ;;
  "consumption budget")
    if [ "${FAKE_AZ_BUDGET_FAIL:-0}" = 1 ]; then
      echo "ERROR: (BudgetsNotSupported) Subscription $CANARY_SUB (tenant $CANARY_TEN) is not supported; owner $CANARY_MAIL" >&2
      exit 1
    fi
    printf '{"id": "/subscriptions/%s/budgets/x"}\n' "$CANARY_SUB"
    ;;
  "network "*) printf '{"id": "/subscriptions/%s/x"}\n' "$CANARY_SUB" ;;
  "vm create") : >"$state/vm-$name"; printf '{"id": "/subscriptions/%s/vm", "publicIpAddress": "x"}\n' "$CANARY_SUB" ;;
  "vm auto-shutdown") printf '{"id": "/subscriptions/%s/schedule"}\n' "$CANARY_SUB" ;;
  "vm show")
    [ -f "$state/vm-$name" ] || exit 3
    case "$query" in
      name) echo "$name" ;;
      privateIps) echo "10.240.0.$(ip_index "$name")" ;;
      publicIps) echo "203.0.113.$(ip_index "$name")" ;;
      *) printf '{"id": "/subscriptions/%s/vm"}\n' "$CANARY_SUB" ;;
    esac
    ;;
  "vm delete") rm -f "$state/vm-$name" ;;
  "vm image") printf '22.04.202511010\n22.04.202512100\n22.04.202509300\n' ;;
  "vm list-skus") case "$query" in *name*) echo Standard_B2s ;; *) : ;; esac ;;
  "rest --method")
    case "$*" in
      *Microsoft.Consumption/budgets*)
        if [ "${FAKE_AZ_BUDGET_FAIL:-0}" = 1 ]; then
          echo "ERROR: (BudgetsNotSupported) Subscription $CANARY_SUB (tenant $CANARY_TEN) is not supported; owner $CANARY_MAIL" >&2
          exit 1
        fi
        case "$*" in
          *contactRoles*) [ "${FAKE_AZ_BUDGET_ROLES_FAIL:-0}" = 1 ] && { echo "ERROR: (400) contactEmails required" >&2; exit 1; } ;;
        esac
        printf '{"id": "/subscriptions/%s/budgets/x"}\n' "$CANARY_SUB"
        exit 0
        ;;
    esac
    [ "${FAKE_AZ_REST_FAIL:-0}" = 1 ] && { echo "ERROR: request failed" >&2; exit 1; }
    case "$query" in
      *'.family') echo "${FAKE_AZ_SKU_FAMILY:-standardDalv6Family}" ;;
      *) printf '%s\t%s\n' "${FAKE_AZ_SKU_NAME:-Standard_D2als_v6}" "${FAKE_AZ_SKU_RESTRICTED:-}" ;;
    esac
    ;;
  "vm list-usage") printf 'Total Regional vCPUs\t0\t10\nStandard BS Family vCPUs\t0\t10\n' ;;
  "version "* | "version") echo 2.70.0 ;;
  *) echo "fake az: unexpected call: $*" >&2; exit 2 ;;
esac
FAKE_EOF
cat >"$T2BIN/ssh" <<'FAKE_EOF'
#!/usr/bin/env bash
cfg=""
host=""
while [ $# -gt 0 ]; do
  case "$1" in
    -F) cfg="$2"; shift 2 ;;
    -o) shift 2 ;;
    -*) shift ;;
    *) host="$1"; shift; break ;;
  esac
done
cmd="$*"
script=""
case "$cmd" in *"bash -s"*) script="$(cat)" ;; esac
printf 'ssh host=%s cfg=%s cmd=%s script=%s\n' "$host" "$cfg" "$cmd" "$(printf '%s' "$script" | tr '\n' ' ' | cut -c1-2000)" >>"${FAKE_LOG:?}"
[ -s "$cfg" ] || { echo "fake ssh: no config '$cfg'" >&2; exit 255; }
grep -qx "Host $host" "$cfg" || { echo "fake ssh: $host is not in $cfg" >&2; exit 255; }
[ "${FAKE_SSH_DOWN:-}" = "$host" ] && { echo "ssh: connect to host $host port 22: Connection timed out" >&2; exit 255; }
case "$script" in
  *KPNF1*)
    case "$host" in *-cp) root="${FAKE_ROOT_CP:?}" fs=cgroup2fs ;; *) root="${FAKE_ROOT_WORKER:?}" fs=tmpfs ;; esac
    printf '%s\n' "$script" | KPNF_ROOT="$root" FAKE_CGROUP_FS="$fs" PATH="${FAKE_REMOTE_BIN:?}:$PATH" bash -s
    exit $?
    ;;
esac
exit 0
FAKE_EOF
cat >"$T2BIN/scp" <<'FAKE_EOF'
#!/usr/bin/env bash
printf 'scp %s\n' "$*" >>"${FAKE_LOG:?}"
FAKE_EOF
cat >"$T2BIN/ssh-keygen" <<'FAKE_EOF'
#!/usr/bin/env bash
printf 'ssh-keygen %s\n' "$*" >>"${FAKE_LOG:?}"
f=""
c=""
while [ $# -gt 0 ]; do case "$1" in -f) f="$2"; shift 2 ;; -C) c="$2"; shift 2 ;; *) shift ;; esac; done
[ -n "$f" ] || exit 1
printf 'FAKE PRIVATE KEY\n' >"$f"
printf 'ssh-ed25519 AAAAfakekey %s\n' "$c" >"$f.pub"
FAKE_EOF
cat >"$T2BIN/multipass" <<'FAKE_EOF'
#!/usr/bin/env bash
state="${FAKE_STATE:?}"
printf 'multipass %s\n' "$*" >>"${FAKE_LOG:?}"
case "$1" in
  info) [ -f "$state/mp-$2" ] ;;
  launch) shift; while [ $# -gt 0 ]; do [ "$1" = --name ] && : >"$state/mp-$2"; shift; done ;;
  exec) [ "$4 $5" = "hostname -I" ] && echo "10.10.0.7 172.17.0.1"; exit 0 ;;
  transfer | delete | version) exit 0 ;;
  *) exit 2 ;;
esac
FAKE_EOF
cat >"$T2BIN/kubectl" <<'FAKE_EOF'
#!/usr/bin/env bash
printf 'kubectl %s\n' "$*" >>"${FAKE_LOG:?}"
ctx=""
args=""
while [ $# -gt 0 ]; do
  case "$1" in
    --context) ctx="$2"; shift 2 ;;
    --kubeconfig) shift 2 ;;
    *) args="$args $1"; shift ;;
  esac
done
case "$ctx" in kubepulse-t2-*) ;; *) echo "fake kubectl: refusing context '$ctx'" >&2; exit 99 ;; esac
case "$args" in
  " version -o json"*) echo '{"serverVersion": {"gitVersion": "v1.33.13"}}' ;;
  " api-resources"*) echo nodes ;;
  " get nodes -A -o json"*)
    printf '{"apiVersion": "v1", "kind": "List", "items": [%s]}\n' \
      '{"apiVersion": "v1", "kind": "Node", "metadata": {"name": "kubepulse-t2-x-cp"}, "status": {"nodeInfo": {"kubeletVersion": "v1.33.13"}}},
       {"apiVersion": "v1", "kind": "Node", "metadata": {"name": "kubepulse-t2-x-w1"}, "status": {"nodeInfo": {"kubeletVersion": "v1.33.13"}}}'
    ;;
  *) echo "fake kubectl: unexpected call:$args" >&2; exit 98 ;;
esac
FAKE_EOF
printf '#!/usr/bin/env bash\nprintf "%%s\\n" "${FAKE_CGROUP_FS:-cgroup2fs}"\n' >"$T2REMOTE/stat"
printf '#!/usr/bin/env bash\necho 6.8.0-45-generic\n' >"$T2REMOTE/uname"
printf '#!/usr/bin/env bash\necho "Kubernetes v1.31.4"\n' >"$T2REMOTE/kubelet"
printf '#!/usr/bin/env bash\necho "containerd github.com/containerd/containerd v2.1.4 0123abc"\n' >"$T2REMOTE/containerd"
chmod +x "$T2BIN"/* "$T2REMOTE"/*

# t2env: the environment of every test below. No caller's T2_* or sandbox settings leak in.
t2env() {
  env -u T2_PROVIDER -u T2_NAME -u T2_WORKERS -u T2_ALLOW_CIDR -u T2_AZURE_IMAGE_VERSION -u T2_AZURE_IMAGE_URN \
    -u T2_SCENARIO_DIR -u T2_RUN_DIR -u T2_TEARDOWN_FILE -u T2_EXPIRES -u T2_AUTOSHUTDOWN_UTC -u T2_BUDGET_OK \
    -u T2_KUBEADM_UPGRADE_NODE_ARGS -u S13_IGNORE_PREFLIGHT -u KUBEPULSE_SANDBOX_CONTEXTS \
    PATH="$T2BIN:$PATH" FAKE_STATE="$T2STATE" FAKE_LOG="$T2LOG" FAKE_REMOTE_BIN="$T2REMOTE" \
    CANARY_SUB="$CANARY_SUB" CANARY_TEN="$CANARY_TEN" CANARY_MAIL="$CANARY_MAIL" \
    FAKE_ROOT_CP="$AGENT_FIXTURES/rootfs/cp-v2" FAKE_ROOT_WORKER="$AGENT_FIXTURES/rootfs/worker-v1" "$@"
}
# vm_lib CODE: run CODE in a bash that sourced the fake repo's lib-vm.sh (with t2env and any VAR=value
# set before it, e.g. `vm_lib T2_PROVIDER=azure -- 'code'`).
vm_lib() {
  local pre=""
  while [ $# -gt 1 ] && [ "$1" != -- ]; do pre="$pre $1"; shift; done
  [ "${1:-}" = -- ] && shift
  # shellcheck disable=SC2086 # one VAR=value word each
  t2env $pre bash -c 'set -euo pipefail; . "$0/testbed/vm/lib-vm.sh"; eval "$1"' "$T2R" "$1"
}
t2_reset() {
  rm -rf "$T2STATE" "$T2R/.cache" "$T2R/results"
  mkdir -p "$T2STATE"
  : >"$T2LOG"
}
T2_AZ="T2_PROVIDER=azure T2_NAME=x T2_ALLOW_CIDR=8.8.8.8/32 T2_AZURE_IMAGE_VERSION=22.04.202512100 KUBEPULSE_SANDBOX_CONTEXTS=kubepulse-t2-*"

# --- provider dispatch
t2_reset
out="$(vm_lib T2_NAME=x -- 'load_vm_env; vm_sh kubepulse-t2-x-cp "echo hi"; vm_copy "$VM_DIR_POSIX/node-prep.sh" kubepulse-t2-x-w1 "$VM_HOME/node-prep.sh"; vm_ip kubepulse-t2-x-cp' 2>&1)"
contains "dispatch multipass: vm_ip" "$out" "10.10.0.7"
contains "dispatch multipass: vm_sh runs multipass exec as root" "$(cat "$T2LOG")" "multipass exec kubepulse-t2-x-cp -- sudo bash -c echo hi"
contains "dispatch multipass: vm_copy uses multipass transfer into /home/ubuntu" "$(cat "$T2LOG")" "kubepulse-t2-x-w1:/home/ubuntu/node-prep.sh"
lacks "dispatch multipass: no ssh or az" "$(cat "$T2LOG")" "ssh host="
t2_reset
mkdir -p "$T2R/.cache/vm/kubepulse-t2-x"
printf 'kubepulse-t2-x-cp\t10.240.0.4\t203.0.113.4\nkubepulse-t2-x-w1\t10.240.0.5\t203.0.113.5\n' >"$T2R/.cache/vm/kubepulse-t2-x/hosts.tsv"
out="$(vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_write_ssh_config; vm_sh kubepulse-t2-x-cp "echo hi"; vm_copy "$VM_DIR_POSIX/node-prep.sh" kubepulse-t2-x-w1 "$VM_HOME/node-prep.sh"; echo "ip=$(vm_ip kubepulse-t2-x-w1) pub=$(vm_public_ip kubepulse-t2-x-w1) home=$VM_HOME"' 2>&1)"
contains "dispatch azure: private and public IPs from the cache, admin home" "$out" "ip=10.240.0.5 pub=203.0.113.5 home=/home/azureuser"
log_now="$(cat "$T2LOG")"
contains "dispatch azure: vm_sh sends the script over stdin to sudo bash -s" "$log_now" "host=kubepulse-t2-x-cp"
contains "dispatch azure: vm_sh script content" "$log_now" "cmd=sudo bash -s script=echo hi"
contains "dispatch azure: ssh uses the cluster's own config (-F)" "$log_now" "/.cache/vm/kubepulse-t2-x/ssh_config cmd="
contains "dispatch azure: vm_copy uses scp into /home/azureuser" "$log_now" "kubepulse-t2-x-w1:/home/azureuser/node-prep.sh"
scp_line="$(grep '^scp ' "$T2LOG" | head -n 1)"
case "$scp_line" in *" "[A-Za-z]:/*) nok "dispatch azure: scp source is a POSIX path (scp reads C:/x as host C)" "$scp_line" ;; *) ok "dispatch azure: scp source is a POSIX path (scp reads C:/x as host C)" ;; esac
lacks "dispatch azure: no multipass" "$log_now" "multipass "
ssh_cfg="$(cat "$T2R/.cache/vm/kubepulse-t2-x/ssh_config")"
contains "ssh config: admin user azureuser" "$ssh_cfg" "User azureuser"
contains "ssh config: per-cluster key, IdentitiesOnly" "$ssh_cfg" "IdentitiesOnly yes"
contains "ssh config: per-cluster known_hosts" "$ssh_cfg" "/.cache/vm/kubepulse-t2-x/known_hosts"
check_fails "load_vm_env refuses an unknown provider" vm_lib T2_PROVIDER=gcp -- 'load_vm_env'

# --- name guards
for bad in prod-vm kubepulse-t2-X kubepulse-t2-a.b "kubepulse-t2-a;b" ""; do
  check_fails "require_vm_name refuses '$bad'" vm_lib -- "require_vm_name '$bad'"
done
t2_reset
check_fails "vm_sh refuses a VM not named kubepulse-t2-*" vm_lib T2_NAME=x -- 'load_vm_env; vm_sh prod-db-1 "echo never"'
eq "vm_sh refusal makes no provider call" "" "$(cat "$T2LOG")"
for bad in ../x PROD -x x- a_b; do
  check_fails "load_vm_env refuses T2_NAME='$bad'" vm_lib "T2_NAME=$bad" -- 'load_vm_env'
done
check "azure_require_rg_name accepts kubepulse-t2-s9" vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_require_rg_name kubepulse-t2-s9'
for bad in prod-rg kubepulse-t2- kubepulse-t1-x Kubepulse-t2-x "kubepulse-t2-x y"; do
  check_fails "azure_require_rg_name refuses '$bad'" vm_lib T2_PROVIDER=azure T2_NAME=x -- "load_vm_env; azure_require_rg_name '$bad'"
done
eq "azure: the resource group is kubepulse-t2-<T2_NAME>" "kubepulse-t2-s9" "$(vm_lib T2_PROVIDER=azure T2_NAME=s9 -- 'load_vm_env; echo "$T2_AZURE_RG"' 2>/dev/null)"
t2_reset
check_fails "azure_provider_prepare refuses before the teardown command is written" vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_times; azure_provider_prepare'
check_fails "azure_vm_launch refuses before the teardown command is written" vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_times; azure_vm_launch kubepulse-t2-x-cp cp'
eq "teardown refusals make no Azure call" "" "$(grep '^az ' "$T2LOG")"

# --- T2_ALLOW_CIDR: required and validated, never echoed
out="$(vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_validate_cidr ""' 2>&1)"
contains "T2_ALLOW_CIDR is required" "$out" "T2_ALLOW_CIDR is required"
for bad in 192.0.2.77 192.0.2.77/24 10.0.0.0/8 300.1.1.1/32 abc 192.0.2.0/33 ::1/128; do
  out="$(vm_lib T2_PROVIDER=azure T2_NAME=x -- "load_vm_env; azure_validate_cidr '$bad'" 2>&1)"
  rc=$?
  eq "T2_ALLOW_CIDR '$bad' refused" 1 "$rc"
  case "$bad" in */*) lacks "T2_ALLOW_CIDR '$bad': the address is not echoed" "$out" "${bad%/*}" ;; esac
done
check "T2_ALLOW_CIDR 8.8.8.8/32 accepted" vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_validate_cidr 8.8.8.8/32'
out="$(vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_validate_cidr 192.0.2.7/32' 2>&1)"
contains "T2_ALLOW_CIDR in a non-public range: accepted with a warning" "$out" "not a public"
check_fails "image version must be pinned (empty)" vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_validate_urn "$T2_AZURE_IMAGE:"'
check_fails "image version must be pinned (latest)" vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_validate_urn "$T2_AZURE_IMAGE:latest"'
check_fails "image must be Ubuntu 22.04" vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_validate_urn Canonical:ubuntu-24_04-lts:server:24.04.202512010'
check "image with a pinned version accepted" vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_validate_urn "$T2_AZURE_IMAGE:22.04.202512100"'
eq "kp_redact_ids removes GUIDs, e-mail addresses and subscription paths" \
  "id <id> in /subscriptions/<id>/resourceGroups/rg, mail <email>" \
  "$(printf 'id %s in /subscriptions/%s/resourceGroups/rg, mail %s\n' "$CANARY_TEN" "$CANARY_SUB" "$CANARY_MAIL" | vm_lib -- 'kp_redact_ids')"

# --- VXLAN on Azure, kubeadm init with the public IP
eq "Calico Installation on azure: VXLAN" "installation-vxlan.yaml vxlan" \
  "$(vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; printf "%s %s" "$(basename "$(t2_calico_installation)")" "$(t2_cni_mode)"' 2>/dev/null)"
eq "Calico Installation on multipass: BGP + IPIP (S1)" "installation-bgp-ipip.yaml bgp-ipip" \
  "$(vm_lib T2_NAME=x -- 'load_vm_env; printf "%s %s" "$(basename "$(t2_calico_installation)")" "$(t2_cni_mode)"' 2>/dev/null)"
check "installation-vxlan.yaml: VXLAN, bgp Disabled, natOutgoing" sh -c 'grep -q "encapsulation: VXLAN" "$1" && grep -q "bgp: Disabled" "$1" && grep -q "natOutgoing: Enabled" "$1" && grep -q "cidr: 192.168.0.0/16" "$1"' sh "$ROOT_POSIX/testbed/assets/calico/installation-vxlan.yaml"
contains "kubeadm init on azure adds the public IP to the certificate" \
  "$(vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; t2_kubeadm_init_cmd 10.240.0.4 203.0.113.4' 2>/dev/null)" "--apiserver-cert-extra-sans 203.0.113.4"
lacks "kubeadm init on multipass has no extra SANs" \
  "$(vm_lib T2_NAME=x -- 'load_vm_env; t2_kubeadm_init_cmd 10.10.0.7' 2>/dev/null)" "cert-extra-sans"
check "cluster-init.sh rewrites the kubeconfig server to the public IP, without printing it" \
  grep -qF 'config set-cluster kubernetes --server "https://$CP_PUBLIC:6443" >/dev/null' "$ROOT_POSIX/testbed/vm/cluster-init.sh"
check "cluster-init.sh picks the Installation through t2_calico_installation" grep -q 't2_calico_installation' "$ROOT_POSIX/testbed/vm/cluster-init.sh"
check "testbed/vm scripts make no direct multipass call outside lib-vm.sh" sh -c '! grep -nE "(^|[;&|({[:space:]])multipass[[:space:]]" "$1"/create.sh "$1"/cluster-init.sh "$1"/upgrade.sh "$1"/down.sh "$1"/nodefacts.sh | grep -vE "^[^:]+:[0-9]+:[[:space:]]*#"' sh "$ROOT_POSIX/testbed/vm"

# --- extra arguments for the workers' `kubeadm upgrade node` (S13 variant, S13_IGNORE_PREFLIGHT=1)
S13ENV="$T2R/scenarios/S13-cgroup-v1/scenario.env"
eq "S13_IGNORE_PREFLIGHT=1 skips kubeadm's SystemVerification preflight" "--ignore-preflight-errors=SystemVerification" \
  "$(t2env S13_IGNORE_PREFLIGHT=1 bash -c '. "$0"; printf "%s" "${T2_KUBEADM_UPGRADE_NODE_ARGS:-}"' "$S13ENV")"
eq "S13 by default keeps kubeadm's preflight (no extra arguments)" "" \
  "$(t2env bash -c '. "$0"; printf "%s" "${T2_KUBEADM_UPGRADE_NODE_ARGS:-}"' "$S13ENV")"
check_fails "S13_IGNORE_PREFLIGHT other than 0 or 1 is refused" t2env S13_IGNORE_PREFLIGHT=yes bash -c '. "$0"' "$S13ENV"
contains "the run manifest records the kubeadm upgrade node arguments" \
  "$(vm_lib T2_NAME=x T2_KUBEADM_UPGRADE_NODE_ARGS=--ignore-preflight-errors=SystemVerification -- 'load_vm_env; t2_manifest_args' 2>/dev/null)" \
  "kubeadm_upgrade_node_args=--ignore-preflight-errors=SystemVerification"
check "upgrade.sh appends the extra arguments to the workers' kubeadm upgrade node" \
  grep -qF '"kubeadm upgrade node${KUBEADM_NODE_ARGS:+ $KUBEADM_NODE_ARGS}"' "$ROOT_POSIX/testbed/vm/upgrade.sh"
t2_reset
out="$(t2env T2_PROVIDER=azure T2_ALLOW_CIDR=8.8.8.8/32 T2_AZURE_IMAGE_VERSION=22.04.202512100 'T2_KUBEADM_UPGRADE_NODE_ARGS=--x;reboot' \
  bash "$T2R/testbed/vm/upgrade.sh" --scenario "$T2R/scenarios/S13-cgroup-v1" --steps-only --run-dir "$T2R/results/args" 2>&1)"
rc=$?
check_fails "upgrade.sh refuses shell characters in T2_KUBEADM_UPGRADE_NODE_ARGS" test "$rc" -eq 0
contains "upgrade.sh says which characters are allowed" "$out" "may hold only letters, digits, spaces"
eq "upgrade.sh refuses before any ssh, az or kubectl call" "" "$(cat "$T2LOG")"

# --- pins
eq "binary pins: kubeadm v1.33.13" "0d7ba3cb4d8913305d0de966bdd9964f76942bc0274055eb7cb21f67bde4b2b9" "$(vm_lib -- 't2_binary_pin kubeadm v1.33.13')"
check_fails "binary pins: an unpinned version is refused" vm_lib T2_NAME=x -- 'load_vm_env; vm_prep kubepulse-t2-x-cp binaries v1.99.1 kubeadm'
for v in v1.23.17 v1.24.17 v1.33.13 v1.34.13 v1.35.12; do
  for b in kubeadm kubelet kubectl; do
    check "binary pin $b $v" vm_lib -- "t2_binary_pin $b $v >/dev/null"
  done
done

# --- create.sh on Azure: teardown first, cost controls, NSG, no account details printed
t2_reset
TD="$T2R/results/tier2/_vm/kubepulse-t2-x/teardown.txt"
# shellcheck disable=SC2086 # one VAR=value word each
out="$(t2env $T2_AZ FAKE_TEARDOWN_PATH="$TD" bash "$T2R/testbed/vm/create.sh" 2>&1)"
rc=$?
eq "create.sh (azure, fakes) succeeds" 0 "$rc"
[ "$rc" -eq 0 ] || printf '%s\n' "$out" | tail -n 15 | sed 's/^/        /'
contains "create.sh writes teardown.txt with the exact command" "$(cat "$TD" 2>/dev/null)" "az group delete --name kubepulse-t2-x --yes"
contains "create.sh prints the teardown command" "$out" "TEARDOWN"
contains "create.sh prints the exact teardown command" "$out" "az group delete --name kubepulse-t2-x --yes"
AZLOG="$(grep '^az ' "$T2LOG")"
eq "create.sh: no Azure resource call before the teardown file exists" "" \
  "$(printf '%s\n' "$AZLOG" | grep -E '^az (group create|network|vm create|vm auto-shutdown|consumption)' | grep -F '[teardown=no]')"
first_vm_create="$(grep -n '^az vm create' "$T2LOG" | head -n 1 | cut -d: -f1)"
first_teardown_yes="$(grep -n '\[teardown=yes\]' "$T2LOG" | head -n 1 | cut -d: -f1)"
check "create.sh: teardown written before the first az vm create" test -n "$first_vm_create" -a -n "$first_teardown_yes" -a "${first_teardown_yes:-0}" -le "${first_vm_create:-0}"
eq "create.sh: one az vm create per node (cp, w1, w2)" 3 "$(printf '%s\n' "$AZLOG" | grep -c '^az vm create')"
eq "create.sh: auto-shutdown on every VM" 3 "$(printf '%s\n' "$AZLOG" | grep -E '^az vm auto-shutdown .*--time [0-2][0-9][0-5][0-9]' | grep -c .)"
eq "create.sh: budget of 10 USD on the resource group (Budgets REST API)" 1 "$(printf '%s\n' "$AZLOG" | grep '^az rest --method put --url https://management.azure.com/subscriptions/.*/resourceGroups/kubepulse-t2-x/providers/Microsoft.Consumption/budgets/kubepulse-t2-x-budget?api-version=2023-05-01' | grep -c '"amount": 10,')"
eq "create.sh: budget alerts go to the Owner role, with no e-mail address" 1 "$(printf '%s\n' "$AZLOG" | grep 'Microsoft.Consumption/budgets' | grep -c '"contactEmails": \[\], "contactRoles": \["Owner"\]')"
eq "create.sh: resource group tagged purpose and expires" 1 "$(printf '%s\n' "$AZLOG" | grep '^az group create --name kubepulse-t2-x' | grep -- 'purpose=kubepulse-tier2' | grep -c 'expires=20')"
vmc="$(printf '%s\n' "$AZLOG" | grep '^az vm create' | head -n 1)"
for want in "--image Canonical:0001-com-ubuntu-server-jammy:22_04-lts-gen2:22.04.202512100" "--size Standard_D2als_v6" \
  "--disk-controller-type NVMe" \
  "--admin-username azureuser" "--public-ip-sku Standard" "--nsg kubepulse-t2-x-nsg" "--nsg-rule NONE" \
  "--location southindia" "--authentication-type ssh" "--resource-group kubepulse-t2-x"; do
  contains "az vm create has $want" "$vmc" "$want"
done
rules="$(printf '%s\n' "$AZLOG" | grep '^az network nsg rule create')"
eq "NSG: exactly two inbound rules" 2 "$(printf '%s\n' "$rules" | grep -c .)"
eq "NSG: both rules allow only T2_ALLOW_CIDR" 2 "$(printf '%s\n' "$rules" | grep -c -- '--source-address-prefixes 8.8.8.8/32 ')"
eq "NSG: ports 22 and 6443" "22 6443" "$(printf '%s\n' "$rules" | sed -n 's/.*--destination-port-ranges \([0-9]*\).*/\1/p' | sort -n | tr '\n' ' ' | sed 's/ $//')"
contains "NSG attached to the subnet" "$AZLOG" "network vnet subnet update --resource-group kubepulse-t2-x --vnet-name kubepulse-t2-x-vnet --name kubepulse-t2-x-subnet --network-security-group kubepulse-t2-x-nsg"
contains "ssh-keygen: ed25519 key with a non-identifying comment" "$(grep '^ssh-keygen' "$T2LOG")" "-t ed25519 -N  -C kubepulse-t2-x"
contains "create.sh copies node-prep.sh with scp" "$(grep '^scp ' "$T2LOG")" "kubepulse-t2-x-cp:/home/azureuser/node-prep.sh"
contains "create.sh passes the pinned kubeadm sha256 to node-prep.sh" "$(grep '^ssh ' "$T2LOG")" "PIN_KUBEADM=6d3f732fe1eabd91c98ff0ee66c6c8b4fcbdee9e99c2c8606f0fa5ff57b4ea65"
for c in "$CANARY_SUB" "$CANARY_TEN" "$CANARY_MAIL" 8.8.8.8; do
  lacks "create.sh output holds no account detail or allowed address ($c)" "$out" "$c"
done
lacks "teardown.txt holds no account detail" "$(cat "$TD" 2>/dev/null)" "$CANARY_SUB"
check "create.sh leaves no account details in the cache" sh -c '! grep -rqF -e "$2" -e "$3" "$1"' sh "$T2R/.cache" "$CANARY_SUB" "$CANARY_TEN"

# create.sh refusals: nothing is created and no teardown file is needed
t2_reset
out="$(t2env T2_PROVIDER=azure T2_NAME=x T2_AZURE_IMAGE_VERSION=22.04.202512100 KUBEPULSE_SANDBOX_CONTEXTS='kubepulse-t2-*' bash "$T2R/testbed/vm/create.sh" 2>&1)"
check_fails "create.sh refuses without T2_ALLOW_CIDR" test "$?" -eq 0
contains "create.sh without T2_ALLOW_CIDR says why" "$out" "T2_ALLOW_CIDR is required"
eq "create.sh without T2_ALLOW_CIDR makes no Azure call at all" "" "$(grep '^az ' "$T2LOG")"
t2_reset
# shellcheck disable=SC2086
out="$(t2env $T2_AZ T2_AZURE_IMAGE_VERSION= bash "$T2R/testbed/vm/create.sh" 2>&1)"
contains "create.sh refuses an unpinned image" "$out" "image version is not pinned"
t2_reset
# shellcheck disable=SC2086
out="$(t2env $T2_AZ FAKE_AZ_LOGGED_OUT=1 bash "$T2R/testbed/vm/create.sh" 2>&1)"
contains "create.sh refuses when az is not signed in" "$out" "not signed in"
eq "create.sh not signed in: no create call" "" "$(grep -E '^az (group create|vm create)' "$T2LOG")"
t2_reset
# shellcheck disable=SC2086
out="$(t2env $T2_AZ KUBEPULSE_SANDBOX_CONTEXTS= bash "$T2R/testbed/vm/create.sh" 2>&1)"
contains "create.sh refuses until the user allows kubepulse-t2-* contexts" "$out" "not a sandbox context"
eq "create.sh not allowed: no Azure call" "" "$(grep '^az ' "$T2LOG")"
# Role-only alerts refused: the budget is created without alerts, and the run goes on.
t2_reset
# shellcheck disable=SC2086
out="$(t2env $T2_AZ FAKE_AZ_BUDGET_ROLES_FAIL=1 FAKE_TEARDOWN_PATH="$TD" bash "$T2R/testbed/vm/create.sh" 2>&1)"
contains "budget: role-only alerts refused, created without alerts" "$out" "WITHOUT e-mail alerts"
eq "budget: then the VMs are still created" 3 "$(grep -c '^az vm create' "$T2LOG")"
t2_reset
# shellcheck disable=SC2086
out="$(t2env $T2_AZ FAKE_AZ_BUDGET_FAIL=1 FAKE_TEARDOWN_PATH="$TD" bash "$T2R/testbed/vm/create.sh" 2>&1)"
rc=$?
eq "create.sh stops when the budget cannot be created" 1 "$rc"
contains "budget failure: asks for a budget in the portal" "$out" "Cost Management > Budgets"
contains "budget failure: names T2_BUDGET_OK=1" "$out" "T2_BUDGET_OK=1"
eq "budget failure: no VM is created" "" "$(grep '^az vm create' "$T2LOG")"
for c in "$CANARY_SUB" "$CANARY_TEN" "$CANARY_MAIL"; do
  lacks "budget failure: the az error is shown without account details ($c)" "$out" "$c"
done
contains "budget failure: the az error is shown, redacted" "$out" "BudgetsNotSupported"
t2_reset
# shellcheck disable=SC2086
out="$(t2env $T2_AZ FAKE_AZ_BUDGET_FAIL=1 T2_BUDGET_OK=1 FAKE_TEARDOWN_PATH="$TD" bash "$T2R/testbed/vm/create.sh" 2>&1)"
eq "budget failure with T2_BUDGET_OK=1: continues (exit 0)" 0 "$?"
eq "budget failure with T2_BUDGET_OK=1: the VMs are created" 3 "$(grep -c '^az vm create' "$T2LOG")"

# --- down.sh on Azure deletes only kubepulse-t2-<name>, waits and confirms
t2_reset
: >"$T2STATE/rg-kubepulse-t2-x"
: >"$T2STATE/rg-prod-rg"
: >"$T2STATE/rg-kubepulse-t2-other"
mkdir -p "$T2R/.cache/vm/kubepulse-t2-x"
: >"$T2R/.cache/vm/kubepulse-t2-x/id_ed25519"
out="$(t2env T2_PROVIDER=azure T2_NAME=x bash "$T2R/testbed/vm/down.sh" 2>&1)"
eq "down.sh (azure) succeeds" 0 "$?"
eq "down.sh deletes exactly one group, kubepulse-t2-x" "az group delete --name kubepulse-t2-x --yes" \
  "$(grep '^az group delete' "$T2LOG" | sed 's/ -o none//; s/ \[teardown=[a-z]*\]//')"
check "down.sh leaves other groups alone (prod-rg)" test -f "$T2STATE/rg-prod-rg"
check "down.sh leaves other Tier 2 groups alone" test -f "$T2STATE/rg-kubepulse-t2-other"
check_fails "down.sh deleted kubepulse-t2-x" test -f "$T2STATE/rg-kubepulse-t2-x"
contains "down.sh confirms the deletion" "$out" "confirmed: resource group kubepulse-t2-x does not exist"
check_fails "down.sh removes the cluster's cache (SSH key, kubeconfig)" test -e "$T2R/.cache/vm/kubepulse-t2-x"
for c in "$CANARY_SUB" "$CANARY_TEN" "$CANARY_MAIL"; do lacks "down.sh prints no account details ($c)" "$out" "$c"; done
t2_reset
out="$(t2env T2_PROVIDER=azure T2_NAME=x bash "$T2R/testbed/vm/down.sh" 2>&1)"
contains "down.sh without the group: nothing to delete, confirmed" "$out" "confirmed: resource group kubepulse-t2-x does not exist"
eq "down.sh without the group: no delete call" "" "$(grep '^az group delete' "$T2LOG")"
t2_reset
: >"$T2STATE/rg-prod"
out="$(t2env T2_PROVIDER=azure T2_NAME='../../prod' bash "$T2R/testbed/vm/down.sh" 2>&1)"
check_fails "down.sh refuses an invalid T2_NAME" test "$?" -eq 0
eq "down.sh invalid name: no Azure call" "" "$(grep '^az ' "$T2LOG")"
t2_reset
out="$(t2env T2_NAME=x bash "$T2R/testbed/vm/down.sh" 2>&1)"
eq "down.sh (multipass) without VMs succeeds" 0 "$?"
eq "down.sh (multipass) makes no Azure call" "" "$(grep '^az ' "$T2LOG")"

# --- node facts over SSH: parity with the agent's golden record, redaction, snapshot validation
t2_reset
mkdir -p "$T2R/.cache/vm/kubepulse-t2-x"
printf 'kubepulse-t2-x-cp\t10.240.0.4\t203.0.113.4\nkubepulse-t2-x-w1\t10.240.0.5\t203.0.113.5\n' >"$T2R/.cache/vm/kubepulse-t2-x/hosts.tsv"
vm_lib T2_PROVIDER=azure T2_NAME=x -- 'load_vm_env; azure_write_ssh_config' >/dev/null 2>&1
NF="$TMP/t2-nodefacts.jsonl"
out="$(t2env T2_PROVIDER=azure T2_NAME=x T2_WORKERS=1 bash "$T2R/testbed/vm/nodefacts.sh" --out "$NF" 2>&1)"
eq "nodefacts.sh succeeds" 0 "$?"
eq "nodefacts.sh: one record per VM" 2 "$(grep -c . "$NF" 2>/dev/null)"
nf_check="$(kp_py -c '
import json, sys
sys.path.insert(0, sys.argv[1])
from kubepulse.snapshot.nodefacts import NodeFacts
golden = json.load(open(sys.argv[3], encoding="utf-8"))
recs = {}
for line in open(sys.argv[2], encoding="utf-8"):
    r = NodeFacts.from_dict(json.loads(line))
    recs[r.node] = r.to_dict()
cp, w1 = recs["kubepulse-t2-x-cp"], recs["kubepulse-t2-x-w1"]
out = []
out.append("source=" + cp["source"] + "," + w1["source"])
out.append("parity=" + ",".join(k for k in ("cgroup", "runtime", "kernel", "boot_id", "kubelet", "static_pods", "cni", "kernel_modules") if cp[k] != golden[k]))
out.append("w1cgroup=" + str(w1["cgroup"]["version"]))
out.append("w1flags=" + " ".join(w1["kubelet"]["flags"] or []))
print("\n".join(out))
' "$(kp_native_path "$T2R/core")" "$(kp_native_path "$NF")" "$(kp_native_path "$AGENT_FIXTURES/golden/nodefacts-cp-v2.json")" 2>&1 | tr -d '\r')"
contains "nodefacts.sh: records parse with the core reader, source vm-ssh" "$nf_check" "source=vm-ssh,vm-ssh"
contains "nodefacts.sh: the control plane matches the agent's golden record (cgroup, runtime, kernel, boot_id, kubelet, static_pods, cni, kernel_modules)" "$nf_check" "parity="$'\n'
contains "nodefacts.sh: cgroup v1 on the worker (tmpfs)" "$nf_check" "w1cgroup=v1"
contains "nodefacts.sh: worker kubelet flags redacted like the agent (bootstrap token)" "$nf_check" "--bootstrap-token=<redacted>"
contains "nodefacts.sh: worker kubelet flags from kubeadm-flags.env and /etc/default/kubelet" "$nf_check" "--node-ip=10.0.0.7"
lacks "nodefacts.sh: no key or kubeconfig path reaches the file" "$(cat "$NF")" "/etc/kubernetes/pki"
lacks "nodefacts.sh: the fixture's bootstrap token never reaches the file" "$(cat "$NF")" "FIXTURE-SECRET"
lacks "nodefacts.sh: the fixture's bootstrap token never reaches the log" "$out" "FIXTURE-SECRET"
bundle="$(KPNF_ROOT="$AGENT_FIXTURES/rootfs/cp-v2" PATH="$T2REMOTE:$PATH" bash "$ROOT_POSIX/testbed/vm/nodefacts-remote.sh")"
eq "nodefacts-remote.sh never opens calico-kubeconfig (it holds a token)" 0 "$(printf '%s\n' "$bundle" | grep -c "$(printf 'cat\t/etc/cni/net.d/calico-kubeconfig')")"
eq "nodefacts-remote.sh reads only the first CNI config" "/etc/cni/net.d/10-calico.conflist" \
  "$(printf '%s\n' "$bundle" | awk -F'\t' '$2 == "cat" && $3 ~ /^\/etc\/cni\// {print $3}')"
eq "nodefacts-remote.sh: one line per item, all KPNF1" "" "$(printf '%s\n' "$bundle" | grep -v "^KPNF1$(printf '\t')")"
eq "nodefacts.sh reads over SSH only (no az, no kubectl)" "" "$(grep -E '^(az|kubectl) ' "$T2LOG")"
: >"$T2LOG"
out="$(t2env T2_PROVIDER=azure T2_NAME=x T2_WORKERS=1 FAKE_SSH_DOWN=kubepulse-t2-x-w1 bash "$T2R/testbed/vm/nodefacts.sh" --out "$NF.down" 2>&1)"
eq "nodefacts.sh with one VM down still succeeds" 0 "$?"
eq "nodefacts.sh with one VM down: only the reachable VM gets a record" "kubepulse-t2-x-cp" \
  "$(kp_py "$KP_JSON_PY" get "$(kp_native_path "$NF.down")" node | tr -d '\r')"
contains "nodefacts.sh with one VM down: says the analyzer will report missing_facts" "$out" "missing_facts"
# A snapshot holding these records, written by the core writer (testbed/snapshot.py --nodefacts-file
# itself is tested in core/tests/testbed with a fake kubectl), must load like `kubepulse snapshot validate`.
check "nodefacts.sh output validates in a snapshot (the loader of kubepulse snapshot validate)" kp_py -c '
import json, sys
sys.path.insert(0, sys.argv[1])
from kubepulse.snapshot.nodefacts import NodeFacts
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.writer import write_snapshot
records = [NodeFacts.from_dict(json.loads(l)) for l in open(sys.argv[2], encoding="utf-8") if l.strip()]
nodes = [{"apiVersion": "v1", "kind": "Node", "metadata": {"name": r.node}, "status": {"nodeInfo": {"kubeletVersion": "v1.33.13"}}} for r in records]
write_snapshot(sys.argv[3], nodes, source="kubectl", nodefacts=records, server_version="v1.33.13", context="kubepulse-t2-x")
s = load_snapshot(sys.argv[3])
assert len(s.nodefacts) == 2 and {f.source for f in s.nodefacts} == {"vm-ssh"}, s.nodefacts
assert s.nodefacts_by_node["kubepulse-t2-x-w1"].cgroup.version == "v1"
' "$(kp_native_path "$T2R/core")" "$(kp_native_path "$NF")" "$(kp_native_path "$TMP/t2-snap")"

# --- runner: refuses before anything is created
t2_reset
out="$(t2env bash "$T2R/scenarios/run-t2.sh" "$T2R/scenarios/S9-removed-kubelet-flag" 2>&1)"
check_fails "run-t2.sh refuses without the user's kubepulse-t2-* sandbox pattern" test "$?" -eq 0
contains "run-t2.sh refusal says not a sandbox context" "$out" "not a sandbox context"
check_fails "run-t2.sh refusal creates no run directory" test -d "$T2R/results/tier2"
eq "run-t2.sh refusal makes no provider call" "" "$(grep -E '^(az|multipass launch|ssh) ' "$T2LOG")"
t2_reset
out="$(t2env T2_PROVIDER=azure KUBEPULSE_SANDBOX_CONTEXTS='kubepulse-t2-*' T2_AZURE_IMAGE_VERSION=22.04.202512100 bash "$T2R/scenarios/run-t2.sh" "$T2R/scenarios/S9-removed-kubelet-flag" 2>&1)"
contains "run-t2.sh on azure without T2_ALLOW_CIDR stops at the static checks" "$out" "T2_ALLOW_CIDR is required"
check_fails "run-t2.sh static-check failure creates no run directory" test -d "$T2R/results/tier2"
out="$(t2env bash "$T2R/scenarios/run.sh" "$T2R/scenarios/S9-removed-kubelet-flag" --with-kubepulse 2>&1)"
contains "run.sh: Tier 2 scenarios refuse --with-kubepulse" "$out" "Tier 2 scenario"
# run.sh --check on a broken Tier 2 scenario
BADS="$TMP/S9-bad"
rm -rf "$BADS"
cp -r "$ROOT_POSIX/scenarios/S9-removed-kubelet-flag" "$BADS"
sed -i 's/^K8S_TO=.*/K8S_TO=v1.34.99/' "$BADS/scenario.env"
out="$(bash "$ROOT_POSIX/scenarios/run.sh" "$BADS" --check 2>&1)"
contains "run.sh --check (Tier 2): an unpinned Kubernetes version is refused" "$out" "no pinned sha256 for kubeadm v1.34.99"
sed -i 's/^K8S_TO=.*/K8S_TO=v1.35.12/' "$BADS/scenario.env"
out="$(bash "$ROOT_POSIX/scenarios/run.sh" "$BADS" --check 2>&1)"
contains "run.sh --check (Tier 2): K8S_TO must match TARGET_VERSION" "$out" "is not TARGET_VERSION"
sed -i 's/^K8S_TO=.*/K8S_TO=v1.34.13/; s/^CALICO_VERSION=.*/CALICO_VERSION=v3.31.6/' "$BADS/scenario.env"
out="$(bash "$ROOT_POSIX/scenarios/run.sh" "$BADS" --check 2>&1)"
contains "run.sh --check (Tier 2): unpinned Calico manifests are refused" "$out" "is not pinned"

# --- preflight is read-only and prints no account details
t2_reset
# shellcheck disable=SC2086
out="$(t2env $T2_AZ T2_PREFLIGHT_PRICES=0 bash "$T2R/testbed/vm/azure-preflight.sh" 2>&1)"
contains "azure-preflight.sh: newest image version" "$out" "22.04.202512100"
eq "azure-preflight.sh makes only read-only az calls" "" \
  "$(grep '^az ' "$T2LOG" | grep -vE '^az (account show|vm image list|vm list-skus|vm list-usage|group list|version|rest --method get )')"
for c in "$CANARY_SUB" "$CANARY_TEN" "$CANARY_MAIL" 8.8.8.8; do lacks "azure-preflight.sh prints no account detail or allowed address ($c)" "$out" "$c"; done
contains "azure-preflight.sh: the default size is offered" "$out" "Standard_D2als_v6:    offered in southindia"
contains "azure-preflight.sh: quota shown for the size's own family" "$out" "size family standardDalv6Family"
eq "azure-preflight.sh: server-side-filtered SKU queries only (status and family)" 2 "$(grep -c "^az rest --method get --url https://management.azure.com/subscriptions/.*/providers/Microsoft.Compute/skus?api-version=2021-07-01&\$filter=location eq 'southindia'" "$T2LOG")"
out="$(FAKE_AZ_SKU_RESTRICTED=NotAvailableForSubscription t2env $T2_AZ T2_PREFLIGHT_PRICES=0 bash "$T2R/testbed/vm/azure-preflight.sh" 2>&1)"
contains "azure-preflight.sh: a restricted size is reported with its reason" "$out" "RESTRICTED for this subscription in southindia (NotAvailableForSubscription)"
out="$(FAKE_AZ_SKU_NAME=Standard_Other t2env $T2_AZ T2_PREFLIGHT_PRICES=0 bash "$T2R/testbed/vm/azure-preflight.sh" 2>&1)"
contains "azure-preflight.sh: a missing size is NOT OFFERED (exact name match)" "$out" "NOT OFFERED in southindia"
out="$(FAKE_AZ_REST_FAIL=1 t2env $T2_AZ T2_PREFLIGHT_PRICES=0 bash "$T2R/testbed/vm/azure-preflight.sh" 2>&1)"
contains "azure-preflight.sh: a failed SKU query is not read as not offered" "$out" "COULD NOT CHECK"
lacks "azure-preflight.sh: a failed SKU query does not say NOT OFFERED" "$out" "NOT OFFERED"

# ------------------------------------------------------------------ summary
printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
if [ "$FAIL" -gt 0 ]; then
  printf 'failed:%s\n' "$FAILED_NAMES"
  exit 1
fi
