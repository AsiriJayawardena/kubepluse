{{/*
Approved fixes (remediation.fix, ADR-0011; docs/specs/config.md): what the chart knows about the kinds an
operator may list, the listed objects as the permissions and the policies need them, and the render guards.
*/}}

{{- define "kubepulse.fixEnabled" -}}
{{- if .Values.remediation.fix.enabled -}}true{{- end -}}
{{- end -}}

{{/* How the API server names a ServiceAccount of kubepulse-system. Usage: include "kubepulse.userName" (dict "root" $ "account" "kubepulse-core") */}}
{{- define "kubepulse.userName" -}}
system:serviceaccount:{{ include "kubepulse.systemNamespace" .root }}:{{ .account }}
{{- end -}}

{{/*
Scope, API group, kind and plural name of the kinds the chart knows. RBAC and the admission policy work with
plural names; an object of any other kind says its own in `resource`. Calico: its manifests v3.25.2 and v3.31.7
(crd.projectcalico.org) and github.com/projectcalico/api (projectcalico.org). MetalLB: kb/addons/README.md.
*/}}
{{- define "kubepulse.fixKinds" -}}
namespaced:
  "": {ConfigMap: configmaps, LimitRange: limitranges, ResourceQuota: resourcequotas, Service: services}
  apps: {DaemonSet: daemonsets, Deployment: deployments, StatefulSet: statefulsets}
  autoscaling: {HorizontalPodAutoscaler: horizontalpodautoscalers}
  batch: {CronJob: cronjobs}
  crd.projectcalico.org: {NetworkPolicy: networkpolicies, NetworkSet: networksets}
  metallb.io: {BGPAdvertisement: bgpadvertisements, BGPPeer: bgppeers, L2Advertisement: l2advertisements}
  networking.k8s.io: {Ingress: ingresses, NetworkPolicy: networkpolicies}
  policy: {PodDisruptionBudget: poddisruptionbudgets}
  projectcalico.org: {NetworkPolicy: networkpolicies, NetworkSet: networksets}
cluster:
{{- range list "crd.projectcalico.org" "projectcalico.org" }}
  {{ . }}:
    BGPConfiguration: bgpconfigurations
    BGPPeer: bgppeers
    FelixConfiguration: felixconfigurations
    GlobalNetworkPolicy: globalnetworkpolicies
    GlobalNetworkSet: globalnetworksets
    HostEndpoint: hostendpoints
    IPPool: ippools
{{- end }}
{{- end -}}

{{/*
The listed objects as a JSON list. Each has its group, its plural name (`resource`, "" when nobody gave one),
its scope when the chart knows the kind, and `ref`, which is what the fixer's --allow-object takes.
*/}}
{{- define "kubepulse.fixObjects" -}}
{{- $kinds := include "kubepulse.fixKinds" . | fromYaml -}}
{{- $out := list -}}
{{- range $o := .Values.remediation.fix.objects -}}
{{- $parts := splitList "/" $o.apiVersion -}}
{{- $group := ternary (first $parts) "" (gt (len $parts) 1) -}}
{{- $namespace := $o.namespace | default "" -}}
{{- $scope := "" -}}
{{- $plural := "" -}}
{{- range $s := list "namespaced" "cluster" -}}
{{- with dig $s $group $o.kind "" $kinds -}}
{{- $scope = $s -}}
{{- $plural = . -}}
{{- end -}}
{{- end -}}
{{- $out = append $out (dict "kind" $o.kind "group" $group "namespace" $namespace "name" $o.name "scope" $scope "plural" $plural "resource" ($o.resource | default $plural) "ref" (printf "%s/%s/%s/%s" $o.apiVersion $o.kind $namespace $o.name)) -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/*
Render guards (docs/specs/config.md, "Approved fixes"). The fixer checks the same list when it starts
(core/kubepulse/fixer/allow.py); hack/check-chart.sh compares the two.
*/}}
{{- define "kubepulse.validateFix" -}}
{{- $fix := .Values.remediation.fix -}}
{{- $system := list "kube-system" "kube-public" "kube-node-lease" -}}
{{- $own := list (include "kubepulse.systemNamespace" .) (include "kubepulse.agentNamespace" .) -}}
{{- $never := dict "rbac.authorization.k8s.io" "RBAC objects" "admissionregistration.k8s.io" "webhook configurations and admission policies" "apiextensions.k8s.io" "CustomResourceDefinitions" "apiregistration.k8s.io" "APIServices" "kubepulse.example.io" "KubePulse's own resources" -}}
{{- if not (.Capabilities.APIVersions.Has "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy") -}}
{{- fail "kubepulse: remediation.fix.enabled=true needs admissionregistration.k8s.io/v1 ValidatingAdmissionPolicy (Kubernetes 1.30+), and this cluster does not serve it. Two admission policies hold the fixer to what you listed, and there is no fixer without them. Keep remediation.fix.enabled=false. (helm template does not ask a cluster: add --api-versions admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy.)" -}}
{{- end -}}
{{- if eq .Values.dashboard.auth.mode "none" -}}
{{- fail "kubepulse: remediation.fix.enabled=true needs dashboard.auth.mode token or oidc. With auth mode none, anybody who reaches the dashboard could approve a change." -}}
{{- end -}}
{{- if not (or $fix.namespaces $fix.objects) -}}
{{- fail "kubepulse: remediation.fix.enabled=true needs an entry in remediation.fix.namespaces or remediation.fix.objects. The fixer may change what you list and nothing else, and the list has no default." -}}
{{- end -}}
{{- range $fix.namespaces -}}
{{- if has . $system -}}
{{- fail (printf "kubepulse: remediation.fix.namespaces lists %s, a system namespace. List the single objects you mean under remediation.fix.objects." .) -}}
{{- else if has . $own -}}
{{- fail (printf "kubepulse: remediation.fix.namespaces lists %s, one of KubePulse's own namespaces. KubePulse never changes itself." .) -}}
{{- end -}}
{{- end -}}
{{- range include "kubepulse.fixObjects" . | fromJsonArray -}}
{{- $why := "" -}}
{{- if hasKey $never .group -}}
{{- $why = printf ": %s are never changed." (get $never .group) -}}
{{- else if or (eq (lower .kind) "secret") (eq .resource "secrets") -}}
{{- $why = ": Secrets are never read or changed." -}}
{{- else if and (eq .group "") (or (eq .kind "Node") (eq .resource "nodes")) -}}
{{- $why = ": Nodes are never changed." -}}
{{- else if has .namespace $own -}}
{{- $why = ": it is in one of KubePulse's own namespaces." -}}
{{- else if not .resource -}}
{{- $why = ", and the chart does not know the plural name of this kind. Add `resource:` with the name that `kubectl api-resources` prints, like `resource: widgets`." -}}
{{- else if and .plural (ne .resource .plural) -}}
{{- $why = printf " with resource: %s, but the plural name of this kind is %s. Remove `resource:`." .resource .plural -}}
{{- else if and (eq .scope "namespaced") (not .namespace) -}}
{{- $why = printf " without a namespace, but a %s has one. Add `namespace:`; without it the permission would be for this name in every namespace." .kind -}}
{{- else if and (eq .scope "cluster") .namespace -}}
{{- $why = printf " with a namespace, but a %s has none. Remove `namespace:`." .kind -}}
{{- end -}}
{{- if $why -}}
{{- fail (printf "kubepulse: remediation.fix.objects lists %s%s" .ref $why) -}}
{{- end -}}
{{- end -}}
{{- end -}}
