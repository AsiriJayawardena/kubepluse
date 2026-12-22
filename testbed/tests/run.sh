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
  for f in "$d"/*.sh "$d"/*.sh.example; do
    [ -f "$f" ] || continue
    rel="$s/$(basename "$f")"
    case "$(basename "$f")" in
      lib-*.sh) ;; # sourced libraries: they act only through the kubectl function they are given
      *)
        missing=""
        grep -q 'testbed/lib.sh' "$f" || missing="$missing source-lib.sh"
        grep -q 'scenario.env' "$f" || missing="$missing source-scenario.env"
        grep -q '^load_profile ' "$f" || missing="$missing load_profile"
        grep -q '^require_sandbox_context ' "$f" || missing="$missing require_sandbox_context"
        eq "$rel: sources lib.sh, load_profile, require_sandbox_context" "" "$missing"
        ;;
    esac
    bare="$(grep -nE '(^|[;&|({[:space:]])kubectl[[:space:]]' "$f" | grep -vE '^[0-9]+:[[:space:]]*#')"
    eq "$rel: no bare kubectl (use kc)" "" "$bare"
  done
done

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
section "kpruntime.py: detection filters, recommendation attribution, rule counters (no cluster)"
KPRUNTIME="$ROOT/scenarios/lib/kpruntime.py"
check "kpruntime selftest" kp_py "$KPRUNTIME" selftest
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

# ------------------------------------------------------------------ summary
printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
if [ "$FAIL" -gt 0 ]; then
  printf 'failed:%s\n' "$FAILED_NAMES"
  exit 1
fi
