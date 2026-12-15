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

{{/* Core runs one replica on SQLite: the database file has a single writer (README, Core). */}}
{{- define "kubepulse.coreReplicas" -}}
{{- if eq .Values.core.storage.type "sqlite" -}}1{{- else -}}{{ .Values.core.replicas }}{{- end -}}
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
{{- if and $v.dashboard.ingress.enabled (eq $v.dashboard.auth.mode "none") -}}
{{- fail "kubepulse: dashboard.ingress.enabled=true requires dashboard.auth.mode token or oidc. Auth mode none is read-only and meant for kubectl port-forward only." -}}
{{- end -}}
{{- if and $v.core.hostNetwork (eq $v.dashboard.auth.mode "none") -}}
{{- fail "kubepulse: core.hostNetwork=true requires dashboard.auth.mode token or oidc. With auth mode none the API is unauthenticated, and on the host network it would listen on every node IP, outside NetworkPolicy." -}}
{{- end -}}
{{- if and $v.remediation.validation.dryRun (not (.Capabilities.APIVersions.Has "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy")) -}}
{{- fail "kubepulse: remediation.validation.dryRun=true needs admissionregistration.k8s.io/v1 ValidatingAdmissionPolicy (Kubernetes 1.30+) to enforce the dry-run-only guard on core's writes, and this cluster does not serve it. Keep remediation.validation.dryRun=false." -}}
{{- end -}}
{{- if and (eq $v.remediation.mode "pull-request") (or (not $v.remediation.gitops.repo) (not $v.remediation.gitops.tokenSecret)) -}}
{{- fail "kubepulse: remediation.mode=pull-request requires remediation.gitops.repo and remediation.gitops.tokenSecret (the name of a Secret holding a token scoped to that repository)." -}}
{{- end -}}
{{- if and (eq $v.collection.mode "existing-prometheus") (not $v.collection.prometheusUrl) -}}
{{- fail "kubepulse: collection.mode=existing-prometheus requires collection.prometheusUrl, the PromQL endpoint that core queries." -}}
{{- end -}}
{{- end -}}
