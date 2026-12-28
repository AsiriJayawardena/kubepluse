{{/*
KubePulse chart helpers.

Identifiers are fixed by ADR-0007: namespaces kubepulse-system and kubepulse-agent, and
cluster-scoped object names prefixed kubepulse-. One installation per cluster.
*/}}

{{- define "kubepulse.systemNamespace" -}}kubepulse-system{{- end -}}
{{- define "kubepulse.agentNamespace" -}}kubepulse-agent{{- end -}}

{{/* The kubepulse-agent namespace holds the agent and the canary; skip it when both are off. */}}
{{- define "kubepulse.agentNamespaceEnabled" -}}
{{- if or .Values.agent.enabled .Values.canary.enabled -}}true{{- end -}}
{{- end -}}

{{- define "kubepulse.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Common labels. */}}
{{- define "kubepulse.labels" -}}
helm.sh/chart: {{ include "kubepulse.chart" . }}
app.kubernetes.io/name: kubepulse
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: kubepulse
{{- end -}}

{{/* Labels for one component. Usage: include "kubepulse.componentLabels" (dict "root" $ "component" "core") */}}
{{- define "kubepulse.componentLabels" -}}
{{ include "kubepulse.labels" .root }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{/* imagePullSecrets for ServiceAccounts; entries may be strings or {name: ...}. Names only: the chart never reads them. */}}
{{- define "kubepulse.imagePullSecrets" -}}
{{- with .Values.global.imagePullSecrets }}
imagePullSecrets:
{{- range . }}
  - name: {{ if kindIs "map" . }}{{ .name }}{{ else }}{{ . }}{{ end }}
{{- end }}
{{- end }}
{{- end -}}

{{/*
Image reference: <global.imageRegistry>/<name>:<tag>[@<digest>]; tag defaults to the chart appVersion.
Usage: include "kubepulse.image" (dict "root" $ "image" .Values.images.core)
*/}}
{{- define "kubepulse.image" -}}
{{- $tag := default .root.Chart.AppVersion .image.tag -}}
{{- printf "%s/%s:%s" (trimSuffix "/" .root.Values.global.imageRegistry) .image.name $tag -}}
{{- if .image.digest -}}@{{ .image.digest }}{{- end -}}
{{- end -}}

{{/* Canary image: canary.image when set (docs/specs/config.md), else images.canary. */}}
{{- define "kubepulse.canaryImage" -}}
{{- if .Values.canary.image -}}
{{- .Values.canary.image -}}
{{- else -}}
{{- include "kubepulse.image" (dict "root" . "image" .Values.images.canary) -}}
{{- end -}}
{{- end -}}

{{/* Selector labels of one component. Usage: include "kubepulse.selectorLabels" (dict "root" $ "component" "core") */}}
{{- define "kubepulse.selectorLabels" -}}
app.kubernetes.io/name: kubepulse
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{/*
Prefer the node of another component's pod. Core and the bundled metrics store use it for each other
(ADR-0004): pods on one node reach each other while the routes between nodes are gone, so core keeps
reading the store during the pod-network failure it must report. The in-cluster model server uses it
for core, one way only: core never prefers the model's node (localmodel.yaml). A preference, not a
requirement: no pod waits for room on the other's node.
Usage: include "kubepulse.preferNodeOf" (dict "root" $ "component" "victoriametrics")
*/}}
{{- define "kubepulse.preferNodeOf" -}}
podAffinity:
  preferredDuringSchedulingIgnoredDuringExecution:
    - weight: 100
      podAffinityTerm:
        topologyKey: kubernetes.io/hostname
        labelSelector:
          matchLabels:
            {{- include "kubepulse.selectorLabels" . | nindent 12 }}
{{- end -}}

{{/*
Label selector of the canary pods as the agent's KUBEPULSE_CANARY_SELECTOR expects it
("k=v,k=v", keys sorted), built from the canary DaemonSet's own selector labels so they cannot drift.
*/}}
{{- define "kubepulse.canarySelector" -}}
{{- $labels := include "kubepulse.selectorLabels" (dict "root" . "component" "canary") | fromYaml -}}
{{- $parts := list -}}
{{- range $k := keys $labels | sortAlpha -}}
{{- $parts = append $parts (printf "%s=%v" $k (get $labels $k)) -}}
{{- end -}}
{{- join "," $parts -}}
{{- end -}}

{{/*
Metrics stack (docs/specs/config.md, collection; ADR-0004).
- bundled: VictoriaMetrics single-node behind Service kubepulse-vm in kubepulse-system, port 8428.
  It answers PromQL at the base URL (/api/v1/query, /api/v1/query_range) and accepts remote
  write at /api/v1/write.
- existing-prometheus: core queries collection.prometheusUrl; otelcol remote-writes to
  collection.remoteWriteUrl, or exposes a scrape endpoint when that is empty.
*/}}
{{- define "kubepulse.bundled" -}}
{{- if eq .Values.collection.mode "bundled" -}}true{{- end -}}
{{- end -}}

{{- define "kubepulse.vmBaseUrl" -}}
http://kubepulse-vm.{{ include "kubepulse.systemNamespace" . }}.svc:8428
{{- end -}}

{{/* The PromQL base URL core queries: rendered into core's config as collection.prometheusUrl. */}}
{{- define "kubepulse.promqlUrl" -}}
{{- if include "kubepulse.bundled" . -}}
{{- include "kubepulse.vmBaseUrl" . -}}
{{- else -}}
{{- .Values.collection.prometheusUrl -}}
{{- end -}}
{{- end -}}

{{/* Where otelcol remote-writes; "" means no remote write (existing-prometheus without remoteWriteUrl). */}}
{{- define "kubepulse.remoteWriteUrl" -}}
{{- if include "kubepulse.bundled" . -}}
{{- include "kubepulse.vmBaseUrl" . -}}/api/v1/write
{{- else -}}
{{- .Values.collection.remoteWriteUrl -}}
{{- end -}}
{{- end -}}

{{/*
The agents' otelcol sidecar remote-writes to the bundled store by its Service's ClusterIP
(collection.storeAddress.mode auto; agent-protocol.md, Channels, "Remote-write address"; config.md,
"Reaching the metrics store"). The init container store-endpoint looks the Service up through the
API server once per pod start and writes the URL to storeEndpointFile, in a memory emptyDir;
otelcol reads it as ${file:...}. Only with the bundled store, mode auto and the sidecar on;
otherwise the sidecar gets the literal URL and none of this renders (no init container, no Role).
*/}}
{{- define "kubepulse.storeEndpoint" -}}
{{- if and (include "kubepulse.bundled" .) (include "kubepulse.otelcolEnabled" .) (eq .Values.collection.storeAddress.mode "auto") -}}true{{- end -}}
{{- end -}}
{{- define "kubepulse.storeEndpointDir" -}}/run/kubepulse/otelcol{{- end -}}
{{- define "kubepulse.storeEndpointFile" -}}{{ include "kubepulse.storeEndpointDir" . }}/remote-write-url{{- end -}}

{{/* kube-state-metrics is rendered only in bundled mode, and only when enabled. */}}
{{- define "kubepulse.ksmEnabled" -}}
{{- if and (include "kubepulse.bundled" .) .Values.collection.bundled.kubeStateMetrics.enabled -}}true{{- end -}}
{{- end -}}

{{/* The otelcol sidecar runs only inside the agent pod. */}}
{{- define "kubepulse.otelcolEnabled" -}}
{{- if and .Values.agent.enabled .Values.agent.otelcol.enabled -}}true{{- end -}}
{{- end -}}

{{/*
kube-state-metrics resources, by API group. One list feeds both the --resources flag and the
ClusterRole, so the two cannot drift. Never secrets or configmaps (security-privacy skill);
hack/chart_checks.py ksm enforces it. Only what the series catalogue (docs/specs/api.md) and the
detector features use: kube_pod_info, kube_pod_container_status_restarts_total and
kube_pod_container_status_last_terminated_reason (pods; the last one for oom_kills_rate), plus
nodes and the workload controllers for restart attribution. Add a resource here only with the
series that needs it.
*/}}
{{- define "kubepulse.ksmResources" -}}
"": [nodes, pods]
apps: [daemonsets, deployments, statefulsets]
{{- end -}}

{{/* Bundled VictoriaMetrics basic auth (platform.metricsAuth.enabled; chart README, Metrics stack). */}}
{{- define "kubepulse.metricsAuth" -}}
{{- if and (include "kubepulse.bundled" .) .Values.platform.metricsAuth.enabled -}}true{{- end -}}
{{- end -}}

{{/*
TCP port of a URL: the explicit port, else 443 for https, 22 for ssh and scp-like git@ URLs, 80
otherwise. NetworkPolicy matches addresses and ports, never host names, so egress to a URL can
only be narrowed to its port. Usage: include "kubepulse.urlPort" "https://api.example.com/v1"
*/}}
{{- define "kubepulse.urlPort" -}}
{{- if hasPrefix "git@" . -}}
22
{{- else -}}
{{- $u := urlParse . -}}
{{- $p := regexFind ":[0-9]+$" $u.host | trimPrefix ":" -}}
{{- if $p -}}{{ $p }}{{- else if eq $u.scheme "https" -}}443{{- else if eq $u.scheme "ssh" -}}22{{- else -}}80{{- end -}}
{{- end -}}
{{- end -}}

{{/*
A memory quantity in Mi or Gi as a number of MiB ("" for other forms).
*/}}
{{- define "kubepulse.mebibytes" -}}
{{- $m := toString . -}}
{{- if regexMatch "^[0-9]+Mi$" $m -}}
{{- trimSuffix "Mi" $m -}}
{{- else if regexMatch "^[0-9]+Gi$" $m -}}
{{- mul (trimSuffix "Gi" $m | atoi) 1024 -}}
{{- end -}}
{{- end -}}

{{/*
GOMEMLIMIT at 80% of a memory quantity in Mi or Gi ("" for other forms, which leaves it unset).
The otelcol memory_limiter README recommends 80% of the hard limit.
*/}}
{{- define "kubepulse.gomemlimit" -}}
{{- with include "kubepulse.mebibytes" . -}}
{{- div (mul (atoi .) 80) 100 }}MiB
{{- end -}}
{{- end -}}

{{/*
A Kubernetes quantity as a plain number, to compare two of them. The templates have no function for that.
*/}}
{{- define "kubepulse.bytes" -}}
{{- $q := toString . -}}
{{- $number := regexFind "^[0-9.]+([eE][-+]?[0-9]+)?" $q -}}
{{- $units := dict "m" 1e-3 "k" 1e3 "M" 1e6 "G" 1e9 "T" 1e12 "P" 1e15 "E" 1e18 "Ki" 1024.0 "Mi" 1048576.0 "Gi" 1073741824.0 "Ti" 1099511627776.0 "Pi" 1125899906842624.0 "Ei" 1152921504606846976.0 -}}
{{- mulf (float64 $number) (get $units (trimPrefix $number $q) | default 1.0) -}}
{{- end -}}

{{/*
Render guards (helm-chart skill). Each one has a negative test in hack/check-chart.sh, which
matches on the text after "kubepulse:"; keep the messages stable.
*/}}
{{- define "kubepulse.validate" -}}
{{- $v := .Values -}}
{{- $managed := list (include "kubepulse.systemNamespace" .) (include "kubepulse.agentNamespace" .) -}}
{{- if has .Release.Namespace $managed -}}
{{- fail (printf "kubepulse: release namespace %q is managed by the chart. The chart creates and owns kubepulse-system and kubepulse-agent with Pod Security labels; keep the Helm release record in another namespace (for example --namespace default) and do not use --create-namespace for them. See the chart README, section Namespaces." .Release.Namespace) -}}
{{- end -}}
{{- if and (include "kubepulse.bundled" .) (include "kubepulse.otelcolEnabled" .) $v.agent.hostNetwork (not $v.platform.nodeCidrs) (not $v.platform.metricsAuth.enabled) -}}
{{- fail "kubepulse: the bundled VictoriaMetrics would accept remote write, queries and admin calls from any pod (agent.otelcol.enabled with agent.hostNetwork and no platform.nodeCidrs). Set platform.nodeCidrs to the node address ranges, or platform.metricsAuth.enabled=true (basic auth on every request, the default)." -}}
{{- end -}}
{{- if and (eq $v.core.storage.type "sqlite") (gt (int $v.core.replicas) 1) -}}
{{- fail (printf "kubepulse: core.replicas=%d needs core.storage.type=postgres. SQLite has a single writer, so core runs one replica on it. Set core.replicas=1 or use Postgres (core.storage.postgres.dsnSecret)." (int $v.core.replicas)) -}}
{{- end -}}
{{- if and $v.dashboard.ingress.enabled (eq $v.dashboard.auth.mode "none") -}}
{{- fail "kubepulse: dashboard.ingress.enabled=true requires dashboard.auth.mode token or oidc. Auth mode none is read-only and meant for kubectl port-forward only." -}}
{{- end -}}
{{- if and $v.core.hostNetwork (eq $v.dashboard.auth.mode "none") -}}
{{- fail "kubepulse: core.hostNetwork=true requires dashboard.auth.mode token or oidc. With auth mode none the API is unauthenticated, and on the host network it would listen on every node IP, outside NetworkPolicy." -}}
{{- end -}}
{{- if and $v.remediation.validation.dryRun (not (.Capabilities.APIVersions.Has "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy")) -}}
{{- fail "kubepulse: remediation.validation.dryRun=true needs admissionregistration.k8s.io/v1 ValidatingAdmissionPolicy (Kubernetes 1.30+) to enforce the dry-run-only guard on core's writes, and this cluster does not serve it. Keep remediation.validation.dryRun=false." -}}
{{- end -}}
{{- if include "kubepulse.fixEnabled" . -}}
{{- include "kubepulse.validateFix" . -}}
{{- end -}}
{{- if and (eq $v.remediation.mode "pull-request") (or (not $v.remediation.gitops.repo) (not $v.remediation.gitops.tokenSecret)) -}}
{{- fail "kubepulse: remediation.mode=pull-request requires remediation.gitops.repo and remediation.gitops.tokenSecret (the name of a Secret holding a token scoped to that repository)." -}}
{{- end -}}
{{- include "kubepulse.validateLocalModel" . -}}
{{- if and (eq $v.collection.mode "existing-prometheus") (not $v.collection.prometheusUrl) -}}
{{- fail "kubepulse: collection.mode=existing-prometheus requires collection.prometheusUrl, the PromQL endpoint that core queries." -}}
{{- end -}}
{{- end -}}
