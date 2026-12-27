{{/*
In-cluster model (remediation.localModel; docs/specs/config.md, Chart-only values).

Presets are fixed here, not in values, so that a preset is always the pinned file: Hugging Face
repository commit plus the SHA-256 of the file (the registry's LFS digest, 2026-12-16). Qwen2.5 0.5B
and 1.5B instruct are Apache-2.0. The 3B model is under the Qwen Research License (research and
evaluation only) and is never a preset. hack/check-chart.sh asserts the table.

memory is what the server needs with that file: the pod's request and its limit (kubepulse.localModelMemory).
*/}}

{{- define "kubepulse.localModelEnabled" -}}
{{- if .Values.remediation.localModel.enabled -}}true{{- end -}}
{{- end -}}

{{- define "kubepulse.localModelPresets" -}}
tiny:
  repo: Qwen/Qwen2.5-0.5B-Instruct-GGUF
  commit: 9217f5db79a29953eb74d5343926648285ec7e67
  file: qwen2.5-0.5b-instruct-q4_k_m.gguf
  sha256: 74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db
  alias: qwen2.5-0.5b-instruct
  memory: 3Gi
default:
  repo: Qwen/Qwen2.5-1.5B-Instruct-GGUF
  commit: 91cad51170dc346986eccefdc2dd33a9da36ead9
  file: qwen2.5-1.5b-instruct-q4_k_m.gguf
  sha256: 6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e
  alias: qwen2.5-1.5b-instruct
  memory: 3Gi
better:
  repo: Qwen/Qwen2.5-1.5B-Instruct-GGUF
  commit: 91cad51170dc346986eccefdc2dd33a9da36ead9
  file: qwen2.5-1.5b-instruct-q8_0.gguf
  sha256: d7efb072e7724d25048a4fda0a3e10b04bdef5d06b1403a1c93bd9f1240a63c8
  alias: qwen2.5-1.5b-instruct-q8_0
  memory: 3Gi
{{- end -}}

{{/*
The model to serve, as YAML: url, file (name on the PVC), sha256, alias and, for a preset, memory. A custom
url wins over the preset.
*/}}
{{- define "kubepulse.localModel" -}}
{{- $lm := .Values.remediation.localModel -}}
{{- if $lm.custom.url -}}
{{- dict "url" $lm.custom.url "file" "model.gguf" "sha256" $lm.custom.sha256 "alias" (default "custom-model" $lm.custom.alias) | toYaml -}}
{{- else -}}
{{- $p := get (include "kubepulse.localModelPresets" . | fromYaml) $lm.preset -}}
{{- dict "url" (printf "https://huggingface.co/%s/resolve/%s/%s" $p.repo $p.commit $p.file) "file" $p.file "sha256" $p.sha256 "alias" $p.alias "memory" $p.memory | toYaml -}}
{{- end -}}
{{- end -}}

{{/*
The server's memory, as YAML: request and limit. resources.memory and resources.memoryLimit win over the
preset's amount, and one of them alone sets both. Request = limit unless the user sets two amounts: with a
request below real use the scheduler can pick a node without the memory, and the server is killed there.
Empty for a custom url without an amount: kubepulse.validateLocalModel refuses that.
*/}}
{{- define "kubepulse.localModelMemory" -}}
{{- $r := .Values.remediation.localModel.resources -}}
{{- $one := coalesce $r.memory $r.memoryLimit (include "kubepulse.localModel" . | fromYaml).memory -}}
{{- dict "request" (coalesce $r.memory $one) "limit" (coalesce $r.memoryLimit $one) | toYaml -}}
{{- end -}}

{{/* The Service core calls (OpenAI-compatible path). */}}
{{- define "kubepulse.llmBaseUrl" -}}
http://kubepulse-llm.{{ include "kubepulse.systemNamespace" . }}.svc:8080/v1
{{- end -}}

{{/* The provider URL core really uses: the chart's own server when the local model is on. */}}
{{- define "kubepulse.providerBaseUrl" -}}
{{- if include "kubepulse.localModelEnabled" . -}}
{{- include "kubepulse.llmBaseUrl" . -}}
{{- else -}}
{{- .Values.remediation.provider.baseUrl -}}
{{- end -}}
{{- end -}}

{{/* The generated key Secret (key apiKey); the llama.cpp server and core both mount it. */}}
{{- define "kubepulse.llmKeySecret" -}}kubepulse-llm-key{{- end -}}

{{/*
Guards for the local model. A custom model needs a memory amount. The provider keys must stay at their
chart defaults: the chart renders them, and a different value would silently be overridden. Messages are
matched by hack/check-chart.sh.
*/}}
{{- define "kubepulse.validateLocalModel" -}}
{{- $v := .Values -}}
{{- if $v.remediation.localModel.enabled -}}
{{- $lm := include "kubepulse.localModel" . | fromYaml -}}
{{- if not (include "kubepulse.localModelMemory" . | fromYaml).request -}}
{{- fail "kubepulse: remediation.localModel.custom.url needs remediation.localModel.resources.memory: the chart knows what its presets need, not what your model needs (chart README, In-cluster model)." -}}
{{- end -}}
{{- if eq $v.remediation.mode "none" -}}
{{- fail "kubepulse: remediation.localModel.enabled=true needs remediation.mode advise or pull-request (mode none never calls a provider)." -}}
{{- end -}}
{{- if and (ne $v.remediation.provider.baseUrl "http://ollama.kubepulse-system.svc:11434/v1") (ne $v.remediation.provider.baseUrl (include "kubepulse.llmBaseUrl" .)) -}}
{{- fail (printf "kubepulse: remediation.localModel.enabled=true renders remediation.provider itself (baseUrl %s), but remediation.provider.baseUrl is %q. Leave baseUrl at its default, or set remediation.localModel.enabled=false to use that provider." (include "kubepulse.llmBaseUrl" .) $v.remediation.provider.baseUrl) -}}
{{- end -}}
{{- if and (ne $v.remediation.provider.model "local-model-name") (ne $v.remediation.provider.model $lm.alias) -}}
{{- fail (printf "kubepulse: remediation.localModel.enabled=true renders remediation.provider.model itself (%s), but remediation.provider.model is %q. Leave model at its default." $lm.alias $v.remediation.provider.model) -}}
{{- end -}}
{{- if ne (int $v.remediation.provider.timeoutSeconds) 120 -}}
{{- fail (printf "kubepulse: remediation.localModel.enabled=true renders remediation.provider.timeoutSeconds itself (from remediation.localModel.timeoutSeconds, %d), but remediation.provider.timeoutSeconds is %d. Leave it at 120 and set remediation.localModel.timeoutSeconds instead." (int $v.remediation.localModel.timeoutSeconds) (int $v.remediation.provider.timeoutSeconds)) -}}
{{- end -}}
{{- if $v.remediation.provider.apiKeySecret -}}
{{- fail "kubepulse: remediation.localModel.enabled=true uses a key the chart generates (Secret kubepulse-llm-key), but remediation.provider.apiKeySecret is set. Leave it empty, or set remediation.localModel.enabled=false to use that provider." -}}
{{- end -}}
{{- end -}}
{{- end -}}
