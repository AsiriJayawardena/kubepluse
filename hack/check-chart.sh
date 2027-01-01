#!/usr/bin/env bash
# Offline checks for charts/kubepulse (make test-chart). No cluster access: helm lint, helm
# template and kubeconform only, with an empty KUBECONFIG so nothing can reach a cluster.
#
#   bash hack/check-chart.sh
#
# 1. CRD structural lint and freshness of charts/kubepulse/schemas/ (hack/gen-crd-schemas.py)
# 2. values.yaml mirrors docs/specs/config.md; values.schema.json covers every key and rejects
#    unknown keys at every level (hack/chart_checks.py)
# 3. helm lint --strict with the defaults and with every ci/*.yaml
# 4. helm template (defaults, every ci/*.yaml, extra variants) | kubeconform -strict, with the
#    default schemas (pinned commit) and our CRD schemas; CRDs included
# 5. rendered RBAC: no secrets, no wildcards, no escalation; core config contract
# 6. every render guard fails as intended (negative tests) and passes when satisfied
# 7. the values schema rejects unknown keys and bad values
# 8. CR examples pass and broken CRs/CRDs fail against the generated schemas
#
# Tools: bin/helm and bin/kubeconform (bash hack/tools.sh helm kubeconform) or PATH; Python 3.10+
# with PyYAML (falls back to `uv run --python 3.12 --with pyyaml`).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
CHART="charts/kubepulse"
RELEASE="kubepulse"
RELEASE_NS="default"

# kubeconform: Kubernetes versions to validate against. 1.37.0 is the current stable release,
# 1.31.0 the testbed's default node image (kind v0.25.0, also the CI smoke cluster), and 1.23.0
# the chart's minimum (Chart.yaml kubeVersion; profile calico-rr-v1-23).
KUBE_VERSIONS="${KUBECONFORM_KUBERNETES_VERSIONS:-1.37.0 1.31.0 1.23.0}"
# The default kubeconform catalogue (yannh/kubernetes-json-schema), pinned to a commit.
SCHEMA_COMMIT="8f3a9bddccbbf525cf0ec3580f752659011e1fa8"
# (Assigned separately: a '}' inside ${VAR:-default} would end the expansion early.)
PINNED_LOCATION="https://raw.githubusercontent.com/yannh/kubernetes-json-schema/$SCHEMA_COMMIT/{{.NormalizedKubernetesVersion}}-standalone{{.StrictSuffix}}/{{.ResourceKind}}{{.KindSuffix}}.json"
DEFAULT_LOCATION="${KUBECONFORM_DEFAULT_LOCATION:-$PINNED_LOCATION}"
CRD_LOCATION="$CHART/schemas/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json"
VAP_API="admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy"

passes=0
failures=0
pass() {
  passes=$((passes + 1))
  printf '  ok    %s\n' "$*"
}
fail() {
  failures=$((failures + 1))
  printf '  FAIL  %s\n' "$*"
}
section() { printf '\n== %s\n' "$*"; }
die() {
  printf 'check-chart: ERROR: %s\n' "$*" >&2
  exit 1
}

EXE=""
case "$(uname -s)" in MINGW* | MSYS* | CYGWIN*) EXE=".exe" ;; esac

# native PATH: a path native Windows programs understand; unchanged elsewhere.
native() {
  if [ -n "$EXE" ] && command -v cygpath >/dev/null 2>&1; then cygpath -m -- "$1"; else printf '%s\n' "$1"; fi
}

find_tool() { # name -> path (bin/ first, then PATH)
  if [ -x "$ROOT/bin/$1$EXE" ]; then
    printf '%s\n' "$ROOT/bin/$1$EXE"
  elif command -v "$1" >/dev/null 2>&1; then
    command -v "$1"
  else
    return 1
  fi
}
HELM="$(find_tool helm)" || die "helm not found in bin/ or PATH: run 'bash hack/tools.sh helm kubeconform'"
KUBECONFORM="$(find_tool kubeconform)" || die "kubeconform not found in bin/ or PATH: run 'bash hack/tools.sh helm kubeconform'"

# Python 3.10+ with PyYAML (python3 may be the Microsoft Store stub on Windows; probe each).
PY=()
for p in python3 python py; do
  if "$p" -c 'import sys, yaml; sys.exit(0 if sys.version_info >= (3, 10) else 1)' </dev/null >/dev/null 2>&1; then
    PY=("$p" -I)
    break
  fi
done
if [ ${#PY[@]} -eq 0 ]; then
  command -v uv >/dev/null 2>&1 || die "need Python 3.10+ with PyYAML (pip install pyyaml==6.0.3) or uv"
  PY=(uv run --quiet --no-project --python 3.12 --with pyyaml==6.0.3 python -I)
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
# Hermetic: no kubeconfig, no context or API server overrides, no namespace from the environment.
: >"$TMP/kubeconfig"
export KUBECONFIG
KUBECONFIG="$(native "$TMP/kubeconfig")"
unset HELM_KUBECONTEXT HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBEASUSER HELM_KUBEASGROUPS \
  HELM_KUBECAFILE HELM_KUBEINSECURE_SKIP_TLS_VERIFY HELM_KUBETLS_SERVER_NAME HELM_NAMESPACE
mkdir -p .cache/kubeconform

render() { # out-file helm-template-args... ; returns helm's exit status, stderr in out-file.err
  local out="$1"
  shift
  "$HELM" template "$RELEASE" "$CHART" --namespace "$RELEASE_NS" "$@" >"$out" 2>"$out.err"
}

kubeconform_run() { # label kube-version files...
  local label="$1" kv="$2" out
  shift 2
  if out="$("$KUBECONFORM" -strict -summary -output text -cache .cache/kubeconform \
    -kubernetes-version "$kv" -schema-location "$DEFAULT_LOCATION" -schema-location "$CRD_LOCATION" "$@" 2>&1)"; then
    pass "kubeconform $label (Kubernetes $kv): $(printf '%s\n' "$out" | tail -n 1)"
  else
    fail "kubeconform $label (Kubernetes $kv)"
    printf '%s\n' "$out" | sed 's/^/        /'
  fi
}

py_check() { # label args...
  local label="$1" out
  shift
  if out="$("${PY[@]}" "$@" 2>&1)"; then
    pass "$label"
  else
    fail "$label"
    printf '%s\n' "$out" | sed 's/^/        /'
  fi
}

printf 'check-chart: %s; kubeconform %s; python: %s\n' "$("$HELM" version --short)" "$("$KUBECONFORM" -v)" "${PY[*]}"

# ------------------------------------------------------------------ 1. CRDs and their schemas
section "CRDs: structural lint and generated schemas (hack/gen-crd-schemas.py --check)"
py_check "CRD lint and charts/kubepulse/schemas up to date" hack/gen-crd-schemas.py --check

# ------------------------------------------------------------------ 2. values vs spec and schema
section "values.yaml vs docs/specs/config.md, values.schema.json coverage"
py_check "values.yaml mirrors every key and default in docs/specs/config.md" \
  hack/chart_checks.py values-spec docs/specs/config.md "$CHART/values.yaml"
py_check "values.schema.json types every key and sets additionalProperties: false everywhere" \
  hack/chart_checks.py schema-coverage "$CHART/values.schema.json" "$CHART/values.yaml"

# ------------------------------------------------------------------ 3. helm lint
section "helm lint --strict"
lint() { # label args...
  local label="$1" out
  shift
  if out="$("$HELM" lint --strict "$CHART" --namespace "$RELEASE_NS" "$@" 2>&1)"; then
    pass "helm lint $label"
  else
    fail "helm lint $label"
    printf '%s\n' "$out" | sed 's/^/        /'
  fi
}
lint "defaults"
for f in "$CHART"/ci/*.yaml; do
  lint "-f $f" -f "$f"
done

# ------------------------------------------------------------------ 4 + 5. render, kubeconform, RBAC
section "helm template | kubeconform -strict; rendered RBAC; core config contract"
RENDERS=()
render_and_validate() { # label file helm-args...
  local label="$1" file="$2"
  shift 2
  if render "$file" "$@"; then
    pass "helm template $label"
    RENDERS+=("$file")
  else
    fail "helm template $label"
    sed 's/^/        /' "$file.err"
    return 0
  fi
  local kv
  for kv in $KUBE_VERSIONS; do
    # The chart renders an admission policy only for an API server that has ValidatingAdmissionPolicy v1.
    if grep -q '^kind: ValidatingAdmissionPolicy' "$file" &&
      [ "$(printf '%s\n' 1.30.0 "$kv" | sort -V | head -n 1)" != 1.30.0 ]; then
      continue
    fi
    kubeconform_run "$label" "$kv" "$file"
  done
}
render_and_validate "defaults" "$TMP/defaults.yaml" --include-crds
for f in "$CHART"/ci/*.yaml; do
  b="$(basename "$f" -values.yaml)"
  render_and_validate "-f $f" "$TMP/ci-$b.yaml" --include-crds -f "$f"
done
# Variants that switch templates on or off.
render_and_validate "API-only (agent and canary disabled)" "$TMP/api-only.yaml" \
  --set agent.enabled=false --set canary.enabled=false
render_and_validate "agent without otelcol, canary disabled" "$TMP/agent-only.yaml" \
  --set agent.otelcol.enabled=false --set canary.enabled=false
render_and_validate "core.hostNetwork=true (token auth)" "$TMP/core-hostnet.yaml" --set core.hostNetwork=true \
  --set dashboard.auth.mode=token --set dashboard.auth.tokenSecret=kubepulse-dashboard
render_and_validate "networkPolicies off" "$TMP/no-netpol.yaml" --set security.networkPolicies=false
render_and_validate "agent.otelcol.enabled and agent.logTemplates.enabled" "$TMP/mining.yaml" \
  --set agent.otelcol.enabled=true --set agent.logTemplates.enabled=true \
  --set-json 'platform.nodeCidrs=["10.0.0.0/8"]'
render_and_validate "agent.logTemplates.enabled and remediation.grounding.logPatterns" "$TMP/patterns.yaml" \
  --set agent.otelcol.enabled=true --set agent.logTemplates.enabled=true \
  --set remediation.grounding.logPatterns=true --set-json 'platform.nodeCidrs=["10.0.0.0/8"]'
render_and_validate "bundled VictoriaMetrics basic auth (defaults: metricsAuth on, otelcol on, no nodeCidrs)" "$TMP/vm-auth.yaml"
render_and_validate "metricsAuth off with nodeCidrs" "$TMP/vm-noauth.yaml" \
  --set platform.metricsAuth.enabled=false --set-json 'platform.nodeCidrs=["10.0.0.0/8"]'
render_and_validate "cpuLimit and memoryLimit on every resources block" "$TMP/cpu-limit.yaml" \
  --set agent.otelcol.enabled=true --set-json 'platform.nodeCidrs=["10.0.0.0/8"]' \
  --set agent.resources.cpuLimit=777m --set agent.otelcol.resources.cpuLimit=777m \
  --set core.resources.cpuLimit=777m --set canary.resources.cpuLimit=777m \
  --set collection.bundled.victoriametrics.resources.cpuLimit=777m \
  --set agent.resources.memoryLimit=777Mi --set agent.otelcol.resources.memoryLimit=777Mi \
  --set core.resources.memoryLimit=777Mi --set canary.resources.memoryLimit=777Mi \
  --set collection.bundled.victoriametrics.resources.memoryLimit=777Mi
render_and_validate "dryRun with ValidatingAdmissionPolicy served" "$TMP/dryrun.yaml" \
  --set remediation.validation.dryRun=true --api-versions "$VAP_API"
render_and_validate "ingress with token auth, pull-request mode, postgres, pull secrets" "$TMP/full.yaml" \
  --set dashboard.ingress.enabled=true --set dashboard.auth.mode=token --set dashboard.auth.tokenSecret=kubepulse-dashboard \
  --set remediation.mode=pull-request --set remediation.gitops.repo=example/gitops --set remediation.gitops.tokenSecret=kubepulse-git \
  --set core.storage.type=postgres --set core.storage.postgres.dsnSecret=kubepulse-pg \
  --set-json 'global.imagePullSecrets=["regcred",{"name":"other"}]'
render_and_validate "pull-request mode with a GitLab repository URL" "$TMP/pr-gitlab.yaml" \
  --set remediation.mode=pull-request --set remediation.gitops.provider=gitlab \
  --set remediation.gitops.repo=https://gitlab.example.com/platform/clusters/gitops \
  --set remediation.gitops.tokenSecret=kubepulse-gitlab
render_and_validate "pull-request mode with a Git host on port 8443" "$TMP/pr-port.yaml" \
  --set remediation.mode=pull-request --set remediation.gitops.provider=gitlab \
  --set remediation.gitops.repo=https://git.example.com:8443/platform/gitops \
  --set remediation.gitops.tokenSecret=kubepulse-gitlab
render_and_validate "canary.peersTokenSecret (token for PUT /peers in agent and canary)" "$TMP/peers-token.yaml" \
  --set canary.peersTokenSecret=kubepulse-peers
render_and_validate "existing-prometheus without remoteWriteUrl (otelcol scrape fallback)" "$TMP/scrape-fallback.yaml" \
  -f "$CHART/ci/existing-prometheus-values.yaml" --set collection.remoteWriteUrl=
render_and_validate "hosted LLM provider with apiKeySecret" "$TMP/llm-key.yaml" \
  --set remediation.provider.apiKeySecret=kubepulse-llm --set remediation.provider.baseUrl=https://api.openai.com/v1
render_and_validate "bundled without kube-state-metrics" "$TMP/no-ksm.yaml" \
  --set collection.bundled.kubeStateMetrics.enabled=false
render_and_validate "bundled with collection.storeAddress.mode=dns (agents remote-write by DNS name)" "$TMP/store-dns.yaml" \
  --set collection.storeAddress.mode=dns
LM_ON=(--set remediation.localModel.enabled=true)
render_and_validate "in-cluster model (remediation.localModel, preset default)" "$TMP/lm-default.yaml" "${LM_ON[@]}"
render_and_validate "in-cluster model, preset tiny" "$TMP/lm-tiny.yaml" "${LM_ON[@]}" --set remediation.localModel.preset=tiny
render_and_validate "in-cluster model, preset better" "$TMP/lm-better.yaml" "${LM_ON[@]}" --set remediation.localModel.preset=better
LM_LARGE=("${LM_ON[@]}" --set remediation.localModel.preset=large)
render_and_validate "in-cluster model, preset large" "$TMP/lm-large.yaml" "${LM_LARGE[@]}"
LM_SHA="$(printf 'a%.0s' $(seq 1 64))"
render_and_validate "in-cluster model, custom url with sha256, memory and cpuLimit" "$TMP/lm-custom.yaml" "${LM_ON[@]}" \
  --set remediation.localModel.custom.url=https://example.org/models/custom.gguf \
  --set remediation.localModel.custom.sha256="$LM_SHA" \
  --set remediation.localModel.resources.memory=7Gi \
  --set remediation.localModel.resources.cpuLimit=4 --set remediation.localModel.threads=4
render_and_validate "in-cluster model with networkPolicies off" "$TMP/lm-nonetpol.yaml" "${LM_ON[@]}" \
  --set security.networkPolicies=false
# The model server prefers core's node with an existing Prometheus too, where core prefers nobody's.
render_and_validate "in-cluster model with an existing Prometheus, provider reached by DNS only" "$TMP/lm-existing.yaml" \
  "${LM_ON[@]}" -f "$CHART/ci/existing-prometheus-values.yaml" \
  --set remediation.provider.address.mode=dns --set remediation.provider.address.maxStaleMinutes=5
# Approved fixes (remediation.fix, ADR-0011). FIX_NAMESPACES and FIX_OBJECTS in hack/chart_checks.py are these lists.
FIX_LISTS=(--set-json 'remediation.fix.namespaces=["shop","web"]' --set remediation.fix.maxPerHour=7
  --set-json 'remediation.fix.objects=[
    {"apiVersion":"v1","kind":"ConfigMap","namespace":"kube-system","name":"coredns"},
    {"apiVersion":"apps/v1","kind":"Deployment","namespace":"kube-system","name":"coredns"},
    {"apiVersion":"crd.projectcalico.org/v1","kind":"BGPPeer","name":"my-peer"},
    {"apiVersion":"example.com/v1","kind":"Widget","namespace":"shop","name":"blue","resource":"widgets"}]')
render_and_validate "approved fixes off, with everything else under remediation.fix filled in" "$TMP/fixes-off.yaml" "${FIX_LISTS[@]}"
OFF_RENDERS=("${RENDERS[@]}")
FIX=(--set remediation.fix.enabled=true --set dashboard.auth.mode=token --set dashboard.auth.tokenSecret=dash
  --api-versions "$VAP_API")
render_and_validate "approved fixes on" "$TMP/fixes-on.yaml" "${FIX[@]}" "${FIX_LISTS[@]}"
render_and_validate "approved fixes on, with an existing Prometheus" "$TMP/fixes-existing.yaml" "${FIX[@]}" "${FIX_LISTS[@]}" \
  -f "$CHART/ci/existing-prometheus-values.yaml"
render_and_validate "approved fixes on for one namespace, networkPolicies off" "$TMP/fixes-namespace.yaml" "${FIX[@]}" \
  --set-json 'remediation.fix.namespaces=["shop"]' --set security.networkPolicies=false
render_and_validate "approved fixes on for one cluster-scoped object" "$TMP/fixes-object.yaml" "${FIX[@]}" \
  --set-json 'remediation.fix.objects=[{"apiVersion":"crd.projectcalico.org/v1","kind":"BGPPeer","name":"my-peer"}]'

native_renders=()
for r in "${RENDERS[@]}"; do native_renders+=("$(native "$r")"); done
native_off=()
for r in "${OFF_RENDERS[@]}"; do native_off+=("$(native "$r")"); done
py_check "approved fixes off, ${#OFF_RENDERS[@]} renders: every permission to write is on the fixed list (KubePulse's own resources and Leases), nothing of the feature is there" \
  hack/chart_checks.py write-rules off "${native_off[@]}"
py_check "approved fixes on: every permission to write is on the fixed list for the listed namespaces and objects" \
  hack/chart_checks.py write-rules on "$(native "$TMP/fixes-on.yaml")" "$(native "$TMP/fixes-existing.yaml")"
py_check "approved fixes off: the other keys under remediation.fix change core's configuration only" \
  hack/chart_checks.py same-but-config "$(native "$TMP/vm-auth.yaml")" "$(native "$TMP/fixes-off.yaml")"
py_check "approved fixes on: one restricted fixer pod with exactly its permissions, the API server as its only peer, scraped" \
  hack/chart_checks.py fixer "$(native "$TMP/fixes-on.yaml")"
py_check "approved fixes on, existing Prometheus: the same, and nobody may connect to the fixer" \
  hack/chart_checks.py fixer "$(native "$TMP/fixes-existing.yaml")"
py_check "approved fixes on: two admission policies that deny, dry runs included" \
  hack/chart_checks.py fix-policies "$(native "$TMP/fixes-on.yaml")"
py_check "approved fixes: the render guards and the fixer refuse the same namespaces and API groups" \
  hack/chart_checks.py fix-lists "$CHART/templates/_fixer.tpl" core/kubepulse/fixer/allow.py
py_check "NetworkPolicies with approved fixes on: core, VictoriaMetrics and kube-state-metrics policies still hold" \
  hack/chart_checks.py netpols "$(native "$TMP/fixes-on.yaml")"
py_check "rendered RBAC in ${#RENDERS[@]} renders: no secrets, no wildcards, no escalation, no built-in roles" \
  hack/chart_checks.py rbac "${native_renders[@]}"
py_check "rendered workloads in ${#RENDERS[@]} renders: no privileged, no added capabilities, read-only root, read-only hostPaths, no runtime sockets; core and the store prefer one node, the model server prefers core's, never the reverse" \
  hack/chart_checks.py workloads "${native_renders[@]}"
py_check "default render: core pod has a default-deny-ingress NetworkPolicy" \
  hack/chart_checks.py core-netpol "$(native "$TMP/defaults.yaml")"
py_check "cloud presets (eks, gke) mount no file that config.md says is absent there" \
  hack/chart_checks.py absent-files "$(native "$TMP/ci-eks.yaml")" "$(native "$TMP/ci-gke.yaml")"
py_check "core config contract: kubepulse-core-config/config.yaml equals the values tree (bundled PromQL URL derived)" \
  hack/chart_checks.py config-contract "$(native "$TMP/defaults.yaml")" "$CHART/values.yaml"
py_check "kube-state-metrics in every render: explicit --resources, no secrets or configmaps, RBAC list/watch on exactly those" \
  hack/chart_checks.py ksm "${native_renders[@]}"
py_check "metricsAuth on: VictoriaMetrics basic auth and admin keys from the Secret by environment variable, otelcol and core authenticate" \
  hack/chart_checks.py vm-auth "$(native "$TMP/vm-auth.yaml")" on
py_check "defaults: VictoriaMetrics auth and the otelcol sidecar are on" hack/chart_checks.py vm-auth "$(native "$TMP/defaults.yaml")" on
py_check "kind values: VictoriaMetrics auth on" hack/chart_checks.py vm-auth "$(native "$TMP/ci-kind.yaml")" on
py_check "metricsAuth off (with nodeCidrs): no auth flags, no Secret" hack/chart_checks.py vm-auth "$(native "$TMP/vm-noauth.yaml")" off
py_check "cpuLimit sets the CPU limit of core, agent, otelcol, canary and VictoriaMetrics" \
  hack/chart_checks.py cpu-limit "$(native "$TMP/cpu-limit.yaml")"
py_check "VictoriaMetrics, kube-state-metrics and otelcol images pinned by digest (IfNotPresent)" \
  hack/chart_checks.py pinned-images "${native_renders[@]}"
py_check "apiKeySecret: core mounts key apiKey read-only at /etc/kubepulse/llm/apiKey" \
  hack/chart_checks.py llm-key "$(native "$TMP/llm-key.yaml")" kubepulse-llm
py_check "defaults: no LLM key mount" hack/chart_checks.py llm-key "$(native "$TMP/defaults.yaml")" -
py_check "pull-request mode: core mounts key token read-only at /etc/kubepulse/gitops/token and reads Applications, Kustomizations, GitRepositories (read-only)" \
  hack/chart_checks.py gitops-token "$(native "$TMP/full.yaml")" kubepulse-git
py_check "pull-request mode with a GitLab URL: the same mount and grants" \
  hack/chart_checks.py gitops-token "$(native "$TMP/pr-gitlab.yaml")" kubepulse-gitlab
py_check "defaults (advise): no Git token mount, no GitOps object access" \
  hack/chart_checks.py gitops-token "$(native "$TMP/defaults.yaml")" -
py_check "in-cluster model off (defaults): nothing renders, provider untouched" \
  hack/chart_checks.py localmodel "$(native "$TMP/defaults.yaml")" off
py_check "in-cluster model, preset default: pinned image, non-root, verified download of the exact file, key, policies, core wiring, memory request = limit, no old prompts in memory, model not memory-mapped" \
  hack/chart_checks.py localmodel "$(native "$TMP/lm-default.yaml")" on:default
py_check "in-cluster model, preset tiny: exact URL and sha256" hack/chart_checks.py localmodel "$(native "$TMP/lm-tiny.yaml")" on:tiny
py_check "in-cluster model, preset better: exact URL and sha256" hack/chart_checks.py localmodel "$(native "$TMP/lm-better.yaml")" on:better
py_check "in-cluster model, preset large: exact URL and sha256, 5632Mi requested and 7Gi allowed, a 10Gi volume, 30 minutes to load" \
  hack/chart_checks.py localmodel "$(native "$TMP/lm-large.yaml")" on:large
py_check "in-cluster model, custom url: its url, sha256, alias and memory" hack/chart_checks.py localmodel "$(native "$TMP/lm-custom.yaml")" on:custom
py_check "remediation.provider.address reaches core with its defaults" \
  hack/chart_checks.py provider-address "$(native "$TMP/defaults.yaml")" auto 30
py_check "remediation.provider.address reaches core when the chart renders the provider (in-cluster model)" \
  hack/chart_checks.py provider-address "$(native "$TMP/lm-existing.yaml")" dns 5
py_check "NetworkPolicies with the in-cluster model on: core, VictoriaMetrics and kube-state-metrics policies still hold" \
  hack/chart_checks.py netpols "$(native "$TMP/lm-default.yaml")"
py_check "NetworkPolicies (defaults, nodeCidrs empty): core, VictoriaMetrics, kube-state-metrics admit only their clients" \
  hack/chart_checks.py netpols "$(native "$TMP/defaults.yaml")"
py_check "NetworkPolicies (kind values, nodeCidrs set)" hack/chart_checks.py netpols "$(native "$TMP/ci-kind.yaml")"
py_check "otelcol (kind values): bundled remote write with WAL, kubelet TLS verified, no /hostfs" \
  hack/chart_checks.py otelcol "$(native "$TMP/ci-kind.yaml")" bundled
py_check "otelcol (existing-prometheus): remote write to remoteWriteUrl with WAL" \
  hack/chart_checks.py otelcol "$(native "$TMP/ci-existing-prometheus.yaml")" remote-write
py_check "otelcol (existing-prometheus, no remoteWriteUrl): scrape endpoint only" \
  hack/chart_checks.py otelcol "$(native "$TMP/scrape-fallback.yaml")" scrape
py_check "otelcol (bundled, storeAddress.mode=dns): literal bundled remote-write URL" \
  hack/chart_checks.py otelcol "$(native "$TMP/store-dns.yaml")" bundled
py_check "defaults (bundled, storeAddress auto): non-root store-endpoint init container, memory emptyDir, \${file:} endpoint, one-Service Role and no other services grant" \
  hack/chart_checks.py store-endpoint "$(native "$TMP/defaults.yaml")" on
py_check "kind values: the same store-endpoint wiring" hack/chart_checks.py store-endpoint "$(native "$TMP/ci-kind.yaml")" on
py_check "storeAddress.mode=dns: no init container, no Role, no services grant, literal endpoint" \
  hack/chart_checks.py store-endpoint "$(native "$TMP/store-dns.yaml")" off
py_check "existing-prometheus: no store-endpoint wiring" \
  hack/chart_checks.py store-endpoint "$(native "$TMP/ci-existing-prometheus.yaml")" off
py_check "existing-prometheus without remoteWriteUrl: no store-endpoint wiring" \
  hack/chart_checks.py store-endpoint "$(native "$TMP/scrape-fallback.yaml")" off
py_check "agent without otelcol: no store-endpoint wiring" \
  hack/chart_checks.py store-endpoint "$(native "$TMP/agent-only.yaml")" off

expect_absent() { # label file regex
  if grep -Eq -- "$3" "$2"; then fail "$1"; else pass "$1"; fi
}
expect_present() { # label file regex
  if grep -Eq -- "$3" "$2"; then pass "$1"; else fail "$1"; fi
}
expect_present "defaults render the core Deployment" "$TMP/defaults.yaml" '^kind: Deployment$'
if [ "$(grep -c '^kind: DaemonSet$' "$TMP/defaults.yaml")" = 2 ]; then
  pass "defaults render the agent and canary DaemonSets"
else
  fail "defaults render the agent and canary DaemonSets"
fi
expect_absent "API-only render has no DaemonSet" "$TMP/api-only.yaml" '^kind: DaemonSet$'
expect_present "API-only render still has the core Deployment" "$TMP/api-only.yaml" '^kind: Deployment$'
expect_absent "core ConfigMap omits chart-only keys (images, hostPaths)" "$TMP/defaults.yaml" '^    (images|hostPaths):'
expect_absent "API-only render has no kubepulse-agent namespace" "$TMP/api-only.yaml" '^  name: kubepulse-agent$'
expect_absent "API-only render has no PriorityClass" "$TMP/api-only.yaml" '^kind: PriorityClass$'
expect_present "defaults: agent gets nodes/stats (otelcol on)" "$TMP/defaults.yaml" 'nodes/stats'
expect_present "agent.otelcol.enabled grants nodes/stats" "$TMP/mining.yaml" 'nodes/stats'
expect_absent "defaults: no /var/log/pods mount (log mining off)" "$TMP/defaults.yaml" 'path: /var/log/pods'
expect_present "agent.logTemplates.enabled mounts /var/log/pods" "$TMP/mining.yaml" 'path: /var/log/pods'
expect_present "defaults: no log patterns in the questions to a model" "$TMP/defaults.yaml" '^        logPatterns: false$'
expect_present "remediation.grounding.logPatterns reaches core" "$TMP/patterns.yaml" '^        logPatterns: true$'
py_check "remediation.grounding.logPatterns changes core's configuration only" \
  hack/chart_checks.py same-but-config "$(native "$TMP/mining.yaml")" "$(native "$TMP/patterns.yaml")"
expect_present "defaults render the core NetworkPolicy" "$TMP/defaults.yaml" '^kind: NetworkPolicy$'
expect_absent "security.networkPolicies=false renders no NetworkPolicy" "$TMP/no-netpol.yaml" '^kind: NetworkPolicy$'
expect_absent "approved fixes with networkPolicies=false: no NetworkPolicy for the fixer either" "$TMP/fixes-namespace.yaml" '^kind: NetworkPolicy$'
expect_absent "approved fixes for one namespace: no permission on single objects" "$TMP/fixes-namespace.yaml" 'kubepulse-fixer-objects'
expect_absent "approved fixes for one object: no permission on a namespace" "$TMP/fixes-object.yaml" 'kubepulse-fixer-workloads'
expect_absent "agent without otelcol gets no nodes/stats" "$TMP/agent-only.yaml" 'nodes/stats'
agent_role_reads_pods() { # rendered-file: exit 0 when the agent's Role grants pods
  "${PY[@]}" -c 'import sys, yaml
for d in yaml.safe_load_all(open(sys.argv[1], encoding="utf-8")):
    if d and d.get("kind") == "Role" and d["metadata"]["name"] == "kubepulse-agent":
        sys.exit(0 if any("pods" in (r.get("resources") or []) for r in d.get("rules") or []) else 1)
sys.exit(1)' "$(native "$1")"
}
if agent_role_reads_pods "$TMP/agent-only.yaml"; then
  fail "agent without canary gets no pod access"
else
  pass "agent without canary gets no pod access"
fi
if agent_role_reads_pods "$TMP/defaults.yaml"; then
  pass "agent with canary reads pods in its namespace"
else
  fail "agent with canary reads pods in its namespace"
fi
core_egress_port() { # rendered-file port: exit 0 when a kubepulse-core egress rule with a `to` opens the port
  "${PY[@]}" -c 'import sys, yaml
for d in yaml.safe_load_all(open(sys.argv[1], encoding="utf-8")):
    if d and d.get("kind") == "NetworkPolicy" and d["metadata"]["name"] == "kubepulse-core":
        for rule in d["spec"].get("egress") or []:
            if rule.get("to") and any(p.get("port") == int(sys.argv[2]) for p in rule.get("ports") or []):
                sys.exit(0)
sys.exit(1)' "$(native "$1")" "$2"
}
if core_egress_port "$TMP/pr-port.yaml" 8443; then
  pass "pull-request mode: core egress opens the Git host URL's port (8443)"
else
  fail "pull-request mode: core egress opens the Git host URL's port (8443)"
fi
if core_egress_port "$TMP/pr-gitlab.yaml" 8443; then
  fail "pull-request mode with an https URL without a port opens no extra port"
else
  pass "pull-request mode with an https URL without a port opens no extra port"
fi
py_check "NetworkPolicies (pull-request mode, Git host on 8443)" hack/chart_checks.py netpols "$(native "$TMP/pr-port.yaml")"
expect_present "core.hostNetwork=true sets kubepulse-system enforce to privileged" "$TMP/core-hostnet.yaml" \
  'pod-security.kubernetes.io/enforce: privileged'
expect_present "defaults: kubepulse-system enforces restricted" "$TMP/defaults.yaml" \
  'pod-security.kubernetes.io/enforce: restricted'
expect_present "imagePullSecrets accept strings and {name} objects" "$TMP/full.yaml" '- name: other'
expect_present "defaults: the agent selects this release's canary pods" "$TMP/defaults.yaml" \
  'value: "app.kubernetes.io/component=canary,app.kubernetes.io/instance=kubepulse,app.kubernetes.io/name=kubepulse"'
expect_absent "defaults: no peers token anywhere" "$TMP/defaults.yaml" 'KUBEPULSE_PEERS_TOKEN_FILE'
if [ "$(grep -c 'secretName: kubepulse-peers$' "$TMP/peers-token.yaml")" = 2 ] &&
  [ "$(grep -c 'value: /etc/kubepulse/peers/token$' "$TMP/peers-token.yaml")" = 2 ]; then
  pass "canary.peersTokenSecret mounts the token into the agent and the canary"
else
  fail "canary.peersTokenSecret mounts the token into the agent and the canary"
fi
expect_absent "canary disabled: the agent gets no canary settings" "$TMP/agent-only.yaml" 'KUBEPULSE_CANARY_SELECTOR'
expect_present "defaults (bundled) render VictoriaMetrics" "$TMP/defaults.yaml" '^kind: StatefulSet$'
expect_present "defaults (bundled) render kube-state-metrics" "$TMP/defaults.yaml" '^  name: kubepulse-kube-state-metrics$'
expect_absent "existing-prometheus renders no VictoriaMetrics" "$TMP/ci-existing-prometheus.yaml" '^  name: kubepulse-vm'
expect_absent "existing-prometheus renders no kube-state-metrics" "$TMP/ci-existing-prometheus.yaml" 'kubepulse-kube-state-metrics'
expect_present "existing-prometheus: core queries prometheusUrl" "$TMP/ci-existing-prometheus.yaml" \
  'prometheusUrl: http://prometheus-operated.monitoring.svc:9090$'
expect_absent "kube-state-metrics --resources omits endpointslices, persistentvolumes, volumeattachments (unused by the series catalogue)" \
  "$TMP/defaults.yaml" '--resources=.*(endpointslices|persistentvolumes|volumeattachments)'
expect_present "kube-state-metrics --resources keeps nodes, pods, deployments, daemonsets, statefulsets" \
  "$TMP/defaults.yaml" '--resources=daemonsets,deployments,nodes,pods,statefulsets'
expect_absent "kubeStateMetrics.enabled=false renders no kube-state-metrics" "$TMP/no-ksm.yaml" 'kubepulse-kube-state-metrics'
expect_present "kubeStateMetrics.enabled=false still renders VictoriaMetrics" "$TMP/no-ksm.yaml" '^kind: StatefulSet$'
expect_present "defaults: otelcol sidecar present (agent.otelcol.enabled=true)" "$TMP/defaults.yaml" 'name: otelcol$'
expect_absent "agent.otelcol.enabled=false: no otelcol sidecar" "$TMP/agent-only.yaml" 'name: otelcol$'
expect_present "kind values: otelcol verifies the kubelet with its own CA file" "$TMP/ci-kind.yaml" \
  'path: /var/lib/kubelet/pki/kubelet.crt$'
insecure_renders=""
for r in "${RENDERS[@]}"; do
  if grep -q 'insecure_skip_verify: true' "$r"; then insecure_renders="$insecure_renders $(basename "$r")"; fi
done
if [ -z "$insecure_renders" ]; then
  pass "no render turns off kubelet TLS verification"
else
  fail "kubelet TLS verification is off in:$insecure_renders"
fi
expect_present "defaults: core may reach the default local provider port (11434)" "$TMP/defaults.yaml" 'port: 11434$'
expect_absent "hosted https provider: no local provider port, 443 only" "$TMP/llm-key.yaml" 'port: 11434$'

expect_absent "in-cluster model off: no kubepulse-llm object" "$TMP/defaults.yaml" 'kubepulse-llm'
expect_present "in-cluster model on: init container fetch-model" "$TMP/lm-default.yaml" 'name: fetch-model$'
expect_present "in-cluster model on: model PVC" "$TMP/lm-default.yaml" '^  name: kubepulse-llm-models$'
expect_present "in-cluster model on: server image pinned by tag and digest" "$TMP/lm-default.yaml" \
  'image: "ghcr.io/ggml-org/llama.cpp:server-b13360@sha256:7a29ee87450829dc927eca94657029b1a62c951acadc4587c91a786b6e7a2c5a"'
expect_present "in-cluster model on: runs as UID 65532" "$TMP/lm-default.yaml" 'runAsUser: 65532'
expect_absent "in-cluster model on: core config has no localModel key" "$TMP/lm-default.yaml" '^        localModel:'
for lm in lm-default lm-tiny lm-better lm-large lm-custom; do
  expect_absent "no render of the in-cluster model names a 3B model ($lm; Qwen Research License)" "$TMP/$lm.yaml" '[Qq]wen2\.5-3[Bb]'
done
expect_present "values.schema.json: the preset enum is tiny, default, better, large (no 3B)" "$CHART/values.schema.json" \
  '"preset": \{"enum": \["tiny", "default", "better", "large"\]'

# ------------------------------------------------------------------ 6. render guards
section "render guards: each one fails as intended"
expect_render_failure() { # label expected-message-substring helm-args...
  local label="$1" want="$2"
  shift 2
  if render "$TMP/guard.yaml" "$@"; then
    fail "$label: rendered, expected failure"
  elif grep -qF -- "$want" "$TMP/guard.yaml.err"; then
    pass "$label"
  else
    fail "$label: failed for another reason"
    sed 's/^/        /' "$TMP/guard.yaml.err"
  fi
}
expect_render_failure "ingress with auth mode none" \
  "kubepulse: dashboard.ingress.enabled=true requires dashboard.auth.mode token or oidc" \
  --set dashboard.ingress.enabled=true
expect_render_failure "dryRun without ValidatingAdmissionPolicy" \
  "kubepulse: remediation.validation.dryRun=true needs admissionregistration.k8s.io/v1 ValidatingAdmissionPolicy" \
  --set remediation.validation.dryRun=true
expect_render_failure "dryRun with only the v1beta1 policy API" \
  "kubepulse: remediation.validation.dryRun=true needs admissionregistration.k8s.io/v1 ValidatingAdmissionPolicy" \
  --set remediation.validation.dryRun=true --api-versions admissionregistration.k8s.io/v1beta1/ValidatingAdmissionPolicy
expect_render_failure "core.hostNetwork with auth mode none" \
  "kubepulse: core.hostNetwork=true requires dashboard.auth.mode token or oidc" \
  --set core.hostNetwork=true
expect_render_failure "pull-request mode without repo and tokenSecret" \
  "kubepulse: remediation.mode=pull-request requires remediation.gitops.repo and remediation.gitops.tokenSecret" \
  --set remediation.mode=pull-request
expect_render_failure "pull-request mode without tokenSecret" \
  "kubepulse: remediation.mode=pull-request requires" \
  --set remediation.mode=pull-request --set remediation.gitops.repo=example/gitops
expect_render_failure "pull-request mode without repo" \
  "kubepulse: remediation.mode=pull-request requires" \
  --set remediation.mode=pull-request --set remediation.gitops.tokenSecret=kubepulse-git
expect_render_failure "remediation.suggest.secondTry=plain (only for kubepulse remediate)" \
  "secondTry" \
  --set remediation.suggest.secondTry=plain
expect_render_failure "existing-prometheus without prometheusUrl" \
  "kubepulse: collection.mode=existing-prometheus requires collection.prometheusUrl" \
  --set collection.mode=existing-prometheus
expect_render_failure "release namespace kubepulse-system (chart-managed)" \
  'kubepulse: release namespace "kubepulse-system" is managed by the chart' \
  --namespace kubepulse-system
expect_render_failure "bundled VictoriaMetrics open to any address (otelcol, host-network agents, no nodeCidrs, no metricsAuth)" \
  'kubepulse: the bundled VictoriaMetrics would accept remote write' \
  --set platform.metricsAuth.enabled=false
expect_render_failure "core.replicas=2 with SQLite" \
  'kubepulse: core.replicas=2 needs core.storage.type=postgres' \
  --set core.replicas=2
if render "$TMP/replicas-pg.yaml" --set core.replicas=2 --set core.storage.type=postgres --set core.storage.postgres.dsnSecret=kubepulse-pg \
  && grep -Eq '^  replicas: 2$' "$TMP/replicas-pg.yaml"; then
  pass "core.replicas=2 with Postgres renders two replicas"
else
  fail "core.replicas=2 with Postgres renders two replicas"
fi
expect_render_failure "release namespace kubepulse-agent (chart-managed)" \
  'kubepulse: release namespace "kubepulse-agent" is managed by the chart' \
  --namespace kubepulse-agent
expect_render_failure "in-cluster model with a different provider baseUrl" \
  'kubepulse: remediation.localModel.enabled=true renders remediation.provider itself' \
  "${LM_ON[@]}" --set remediation.provider.baseUrl=https://api.openai.com/v1
expect_render_failure "in-cluster model with a different provider model" \
  'kubepulse: remediation.localModel.enabled=true renders remediation.provider.model itself' \
  "${LM_ON[@]}" --set remediation.provider.model=gpt-4o-mini
expect_render_failure "in-cluster model with a provider apiKeySecret" \
  'kubepulse: remediation.localModel.enabled=true uses a key the chart generates' \
  "${LM_ON[@]}" --set remediation.provider.apiKeySecret=kubepulse-llm
expect_render_failure "in-cluster model with a provider timeoutSeconds (set localModel.timeoutSeconds)" \
  'kubepulse: remediation.localModel.enabled=true renders remediation.provider.timeoutSeconds itself' \
  "${LM_ON[@]}" --set remediation.provider.timeoutSeconds=200
if render "$TMP/lm-timeout.yaml" "${LM_ON[@]}" --set remediation.localModel.timeoutSeconds=600 --set remediation.localModel.contextSize=8192 \
  && grep -Eq '^ +timeoutSeconds: 600$' "$TMP/lm-timeout.yaml" && grep -Eq -- '^ +- "?8192"?$' "$TMP/lm-timeout.yaml"; then
  pass "in-cluster model: localModel.timeoutSeconds and contextSize render (provider timeout 600, --ctx-size 8192)"
else
  fail "in-cluster model: localModel.timeoutSeconds and contextSize render (provider timeout 600, --ctx-size 8192)"
fi
lm_memory() { # helm-args... -> the server's memory as "request limit"
  render "$TMP/lm-memory.yaml" "${LM_ON[@]}" "$@" \
    && sed -n '/- name: llama-server$/,/volumeMounts:/p' "$TMP/lm-memory.yaml" | sed -n 's/^ *memory: "\(.*\)"$/\1/p' | xargs
}
if [ "$(lm_memory --set remediation.localModel.resources.memory=4Gi)" = "4Gi 4Gi" ] \
  && [ "$(lm_memory --set remediation.localModel.resources.memoryLimit=5Gi)" = "5Gi 5Gi" ] \
  && [ "$(lm_memory --set remediation.localModel.resources.memory=4Gi --set remediation.localModel.resources.memoryLimit=5Gi)" = "4Gi 5Gi" ]; then
  pass "in-cluster model: resources.memory or memoryLimit alone sets both, together they differ"
else
  fail "in-cluster model: resources.memory or memoryLimit alone sets both, together they differ"
fi
if [ "$(lm_memory --set remediation.localModel.preset=large)" = "5632Mi 7Gi" ] \
  && [ "$(lm_memory --set remediation.localModel.preset=large --set remediation.localModel.resources.memory=6Gi)" = "6Gi 6Gi" ] \
  && [ "$(lm_memory --set remediation.localModel.preset=large --set remediation.localModel.resources.memoryLimit=5121Mi)" = "5121Mi 5121Mi" ]; then
  pass "in-cluster model, preset large: its own request and limit, and any limit above 5Gi"
else
  fail "in-cluster model, preset large: its own request and limit, and any limit above 5Gi"
fi
for amount in memory=5Gi memoryLimit=5Gi memoryLimit=5120Mi memoryLimit=3Gi memoryLimit=5368709120 memoryLimit=5.3G memoryLimit=5e9 memory=5000M; do
  expect_render_failure "in-cluster model, preset large with resources.$amount (5Gi or less)" \
    'kubepulse: remediation.localModel.preset=large needs a memory limit above 5Gi' \
    "${LM_LARGE[@]}" --set "remediation.localModel.resources.$amount"
done
if render "$TMP/lm-storage.yaml" "${LM_LARGE[@]}" --set remediation.localModel.storage.size=20Gi \
  && grep -Eq '^ +storage: "20Gi"$' "$TMP/lm-storage.yaml"; then
  pass "in-cluster model: storage.size replaces the preset's volume size"
else
  fail "in-cluster model: storage.size replaces the preset's volume size"
fi
expect_render_failure "in-cluster model, custom url without a memory amount" \
  'kubepulse: remediation.localModel.custom.url needs remediation.localModel.resources.memory' \
  "${LM_ON[@]}" --set remediation.localModel.custom.url=https://example.org/models/custom.gguf \
  --set remediation.localModel.custom.sha256="$LM_SHA"
expect_render_failure "in-cluster model with remediation.mode none" \
  'kubepulse: remediation.localModel.enabled=true needs remediation.mode advise or pull-request' \
  "${LM_ON[@]}" --set remediation.mode=none
if render "$TMP/lm-url-same.yaml" "${LM_ON[@]}" \
  --set remediation.provider.baseUrl=http://kubepulse-llm.kubepulse-system.svc:8080/v1 \
  --set remediation.provider.model=qwen2.5-1.5b-instruct; then
  pass "in-cluster model: a provider baseUrl and model equal to the rendered ones are accepted"
else
  fail "in-cluster model: a provider baseUrl and model equal to the rendered ones are accepted"
fi

# Approved fixes (docs/specs/config.md): what the chart refuses to install, and what it accepts.
fix_guard() { # label message helm-args...
  expect_render_failure "approved fixes: $1" "kubepulse: remediation.fix.$2" "${FIX[@]}" "${@:3}"
}
fix_object() { # label message object-as-json
  fix_guard "$1" "objects lists $2" --set-json "remediation.fix.objects=[$3]"
}
SHOP=(--set-json 'remediation.fix.namespaces=["shop"]')
NO_POLICY="kubepulse: remediation.fix.enabled=true needs admissionregistration.k8s.io/v1 ValidatingAdmissionPolicy"
expect_render_failure "approved fixes: no ValidatingAdmissionPolicy" "$NO_POLICY" \
  "${FIX[@]:0:6}" "${SHOP[@]}"
expect_render_failure "approved fixes: only the v1beta1 policy API" "$NO_POLICY" \
  "${FIX[@]:0:6}" "${SHOP[@]}" --api-versions "admissionregistration.k8s.io/v1beta1/ValidatingAdmissionPolicy"
fix_guard "auth mode none, so nobody could approve" "enabled=true needs dashboard.auth.mode token or oidc" \
  "${SHOP[@]}" --set dashboard.auth.mode=none
fix_guard "nothing listed" "enabled=true needs an entry in remediation.fix.namespaces or remediation.fix.objects"
for ns in kube-system kube-public kube-node-lease; do
  fix_guard "namespace $ns" "namespaces lists $ns, a system namespace" --set-json "remediation.fix.namespaces=[\"shop\",\"$ns\"]"
done
for ns in kubepulse-system kubepulse-agent; do
  fix_guard "namespace $ns" "namespaces lists $ns, one of KubePulse's own" --set-json "remediation.fix.namespaces=[\"$ns\"]"
  fix_object "an object in $ns" "v1/ConfigMap/$ns/x: it is in one of KubePulse's own namespaces" \
    "{\"apiVersion\":\"v1\",\"kind\":\"ConfigMap\",\"namespace\":\"$ns\",\"name\":\"x\"}"
done
fix_object "a Secret" "v1/Secret/shop/db: Secrets are never read or changed" \
  '{"apiVersion":"v1","kind":"Secret","namespace":"shop","name":"db"}'
fix_object "a kind called Secret in another group" "example.com/v1/Secret/shop/db: Secrets are never" \
  '{"apiVersion":"example.com/v1","kind":"Secret","namespace":"shop","name":"db","resource":"secrets"}'
fix_object "Secrets under the name of another kind" "v1/Thing/shop/db: Secrets are never" \
  '{"apiVersion":"v1","kind":"Thing","namespace":"shop","name":"db","resource":"secrets"}'
fix_object "a Node" "v1/Node//worker-1: Nodes are never changed" '{"apiVersion":"v1","kind":"Node","name":"worker-1"}'
fix_object "Nodes under the name of another kind" "v1/Thing//worker-1: Nodes are never changed" \
  '{"apiVersion":"v1","kind":"Thing","name":"worker-1","resource":"nodes"}'
fix_object "an RBAC object" "rbac.authorization.k8s.io/v1/RoleBinding/shop/x: RBAC objects are never changed" \
  '{"apiVersion":"rbac.authorization.k8s.io/v1","kind":"RoleBinding","namespace":"shop","name":"x"}'
fix_object "an admission policy" "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy//kubepulse-fixer-guard: webhook configurations and admission policies are never changed" \
  '{"apiVersion":"admissionregistration.k8s.io/v1","kind":"ValidatingAdmissionPolicy","name":"kubepulse-fixer-guard"}'
fix_object "a CustomResourceDefinition" "apiextensions.k8s.io/v1/CustomResourceDefinition//x.example.com: CustomResourceDefinitions are never changed" \
  '{"apiVersion":"apiextensions.k8s.io/v1","kind":"CustomResourceDefinition","name":"x.example.com"}'
fix_object "an APIService" "apiregistration.k8s.io/v1/APIService//v1.apps: APIServices are never changed" \
  '{"apiVersion":"apiregistration.k8s.io/v1","kind":"APIService","name":"v1.apps"}'
fix_object "KubePulse's own resource" "kubepulse.example.io/v1alpha1/RemediationFix/shop/x: KubePulse's own resources are never changed" \
  '{"apiVersion":"kubepulse.example.io/v1alpha1","kind":"RemediationFix","namespace":"shop","name":"x"}'
fix_object "a kind whose plural name the chart does not know" "example.com/v1/Widget/shop/blue, and the chart does not know the plural name" \
  '{"apiVersion":"example.com/v1","kind":"Widget","namespace":"shop","name":"blue"}'
fix_object "a known kind with another kind's plural name" "v1/ConfigMap/shop/x with resource: pods, but the plural name of this kind is configmaps" \
  '{"apiVersion":"v1","kind":"ConfigMap","namespace":"shop","name":"x","resource":"pods"}'
# By name in every namespace: that is what a permission without a namespace would mean.
fix_object "a namespaced kind without its namespace" "v1/ConfigMap//coredns without a namespace" \
  '{"apiVersion":"v1","kind":"ConfigMap","name":"coredns"}'
fix_object "a cluster-scoped kind with a namespace" "crd.projectcalico.org/v1/BGPPeer/shop/x with a namespace" \
  '{"apiVersion":"crd.projectcalico.org/v1","kind":"BGPPeer","namespace":"shop","name":"x"}'

# ------------------------------------------------------------------ 7. values schema
section "values.schema.json rejects unknown keys and bad values"
SCHEMA_MSG="values don't meet the specifications of the schema"
expect_render_failure "unknown top-level key" "$SCHEMA_MSG" --set bogus=true
expect_render_failure "unknown nested key (agent.probes.dns.bogus)" "$SCHEMA_MSG" --set agent.probes.dns.bogus=1
expect_render_failure "unknown key in a list item (detectors[0].bogus)" "$SCHEMA_MSG" \
  --set-json 'intelligence.runtime.detectors=[{"name":"rules","bogus":1}]'
expect_render_failure "wrong type (agent.heartbeatSeconds=fast)" "$SCHEMA_MSG" --set agent.heartbeatSeconds=fast
expect_render_failure "unknown enum value (collection.mode=pushgateway)" "$SCHEMA_MSG" --set collection.mode=pushgateway
expect_render_failure "bad targetVersion pattern (v1.35)" "$SCHEMA_MSG" --set intelligence.preChange.targetVersion=v1.35
expect_render_failure "core.watch.excludeResources without secrets" "$SCHEMA_MSG" \
  --set-json 'core.watch.excludeResources=["events"]'
expect_render_failure "otelcol queueDir outside /var/lib/kubepulse" "$SCHEMA_MSG" --set agent.otelcol.queueDir=/tmp/queue
expect_render_failure "auth mode token without tokenSecret" "$SCHEMA_MSG" --set dashboard.auth.mode=token
expect_render_failure "postgres without dsnSecret" "$SCHEMA_MSG" --set core.storage.type=postgres
expect_render_failure "bundled mode with prometheusUrl (the chart derives it)" "$SCHEMA_MSG" \
  --set collection.prometheusUrl=http://prometheus.example:9090
expect_render_failure "bundled mode with remoteWriteUrl" "$SCHEMA_MSG" \
  --set collection.remoteWriteUrl=http://prometheus.example:9090/api/v1/write
expect_render_failure "platform.nodeCidrs entry that is not a CIDR" "$SCHEMA_MSG" --set-json 'platform.nodeCidrs=["10.0.0.0"]'
expect_render_failure "platform.kubeletTls.caFile relative path" "$SCHEMA_MSG" --set platform.kubeletTls.caFile=kubelet.crt
expect_render_failure "platform.kubeletTls.endpointHost unknown" "$SCHEMA_MSG" --set platform.kubeletTls.endpointHost=hostname
expect_render_failure "remediation.provider.type other than openai-compatible" "$SCHEMA_MSG" --set remediation.provider.type=anthropic
expect_render_failure "remediation.gitops.repo over http" "$SCHEMA_MSG" \
  --set remediation.gitops.repo=http://github.com/acme/gitops
expect_render_failure "remediation.gitops.repo with credentials in the URL" "$SCHEMA_MSG" \
  --set remediation.gitops.repo=https://user:pass@github.com/acme/gitops
expect_render_failure "remediation.gitops.baseBranch with '..'" "$SCHEMA_MSG" \
  --set remediation.gitops.baseBranch=release/../main
expect_render_failure "remediation.gitops.baseBranch '..' alone" "$SCHEMA_MSG" \
  --set remediation.gitops.baseBranch=..
expect_render_failure "incidents.maintenance.maxAgeHours 0" "$SCHEMA_MSG" \
  --set incidents.maintenance.maxAgeHours=0
expect_render_failure "remediation.gitops.repo as an ssh remote" "$SCHEMA_MSG" \
  --set remediation.gitops.repo=git@github.com:acme/gitops.git
expect_render_failure "remediation.provider.seed that is not an integer" "$SCHEMA_MSG" --set-string remediation.provider.seed=abc
expect_render_failure "remediation.provider.address.mode unknown (ip)" "$SCHEMA_MSG" --set remediation.provider.address.mode=ip
expect_render_failure "remediation.provider.address.maxStaleMinutes 0" "$SCHEMA_MSG" \
  --set remediation.provider.address.maxStaleMinutes=0
expect_render_failure "remediation.provider.address.maxStaleMinutes over a day" "$SCHEMA_MSG" \
  --set remediation.provider.address.maxStaleMinutes=1441
expect_render_failure "unknown key in remediation.provider.address" "$SCHEMA_MSG" --set remediation.provider.address.bogus=1
if render "$TMP/seed.yaml" --set remediation.provider.seed=42 && grep -q '^        seed: 42$' "$TMP/seed.yaml"; then
  pass "remediation.provider.seed=42 accepted and passed to core's config"
else
  fail "remediation.provider.seed=42 rejected or missing from core's config"
fi
expect_render_failure "VictoriaMetrics image reference with spaces" "$SCHEMA_MSG" --set 'images.victoriametrics=bad ref'
expect_render_failure "localModel.preset 3b (not a preset: Qwen Research License)" "$SCHEMA_MSG" --set remediation.localModel.preset=3b
expect_render_failure "localModel.preset unknown (7b)" "$SCHEMA_MSG" --set remediation.localModel.preset=7b
expect_render_failure "localModel.custom.url without sha256" "$SCHEMA_MSG" \
  --set remediation.localModel.custom.url=https://example.org/models/custom.gguf
expect_render_failure "localModel.custom.url over http" "$SCHEMA_MSG" \
  --set remediation.localModel.custom.url=http://example.org/models/custom.gguf --set remediation.localModel.custom.sha256="$LM_SHA"
expect_render_failure "localModel.custom.sha256 not 64 hex characters" "$SCHEMA_MSG" \
  --set remediation.localModel.custom.url=https://example.org/models/custom.gguf --set remediation.localModel.custom.sha256=abc123
expect_render_failure "localModel.custom.sha256 in upper case" "$SCHEMA_MSG" \
  --set remediation.localModel.custom.url=https://example.org/models/custom.gguf \
  --set remediation.localModel.custom.sha256="$(printf 'A%.0s' $(seq 1 64))"
expect_render_failure "unknown key in localModel" "$SCHEMA_MSG" --set remediation.localModel.bogus=1
expect_render_failure "localModel server image with a space" "$SCHEMA_MSG" --set 'images.localModel=bad ref'
# Approved fixes: refused by the schema also while the switch is off.
fix_schema() { expect_render_failure "remediation.fix: $1" "$SCHEMA_MSG" "${@:2}"; }
fix_schema "unknown key (there is none that approves automatically)" --set remediation.fix.autoApprove=true
fix_schema "maxPerHour 0" --set remediation.fix.maxPerHour=0
fix_schema "maxPerHour 21" --set remediation.fix.maxPerHour=21
fix_schema "approvalTtlMinutes 4" --set remediation.fix.approvalTtlMinutes=4
fix_schema "approvalTtlMinutes over a day" --set remediation.fix.approvalTtlMinutes=1441
fix_schema "unknown action" --set-json 'remediation.fix.actions=["delete_pod"]'
fix_schema "the same action twice" --set-json 'remediation.fix.actions=["rollback_change","rollback_change"]'
fix_schema "namespace '*'" --set-json 'remediation.fix.namespaces=["*"]'
fix_schema "namespace with a quote" --set-json "remediation.fix.namespaces=[\"shop'\"]"
fix_schema "the same namespace twice" --set-json 'remediation.fix.namespaces=["shop","shop"]'
fix_schema "object without a name" --set-json 'remediation.fix.objects=[{"apiVersion":"v1","kind":"ConfigMap","namespace":"shop"}]'
fix_schema "object named '*'" \
  --set-json 'remediation.fix.objects=[{"apiVersion":"v1","kind":"ConfigMap","namespace":"shop","name":"*"}]'
fix_schema "resource '*'" \
  --set-json 'remediation.fix.objects=[{"apiVersion":"example.com/v1","kind":"Widget","name":"x","resource":"*"}]'
fix_schema "resource with a subresource" \
  --set-json 'remediation.fix.objects=[{"apiVersion":"example.com/v1","kind":"Widget","name":"x","resource":"widgets/status"}]'
fix_schema "unknown key in an object" \
  --set-json 'remediation.fix.objects=[{"apiVersion":"v1","kind":"ConfigMap","namespace":"shop","name":"x","verbs":["*"]}]'
if render "$TMP/ok.yaml" --set intelligence.preChange.targetVersion=1.35; then
  pass "valid targetVersion 1.35 accepted"
else
  fail "valid targetVersion 1.35 rejected"
  sed 's/^/        /' "$TMP/ok.yaml.err"
fi

# ------------------------------------------------------------------ 8. CR and CRD fixtures
section "custom resources and CRDs against the generated schemas"
kubeconform_run "valid custom resources (tests/crs/valid)" "1.37.0" "$CHART"/tests/crs/valid/*.yaml
for f in "$CHART"/tests/crs/invalid/*.yaml "$CHART"/tests/crds/invalid/*.yaml; do
  if out="$("$KUBECONFORM" -strict -output text -cache .cache/kubeconform -kubernetes-version 1.37.0 \
    -schema-location "$DEFAULT_LOCATION" -schema-location "$CRD_LOCATION" "$f" 2>&1)"; then
    fail "$f: accepted, expected rejection"
  elif printf '%s\n' "$out" | grep -q ' is invalid: '; then
    pass "rejected: ${f#"$CHART"/tests/}"
  else
    fail "$f: failed for another reason"
    printf '%s\n' "$out" | sed 's/^/        /'
  fi
done

# ------------------------------------------------------------------ summary
printf '\ncheck-chart: %d passed, %d failed\n' "$passes" "$failures"
[ "$failures" -eq 0 ]
