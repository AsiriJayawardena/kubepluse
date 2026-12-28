{{/*
In-cluster model (remediation.localModel; docs/specs/config.md, Chart-only values).

Presets are fixed here, not in values, so that a preset is always the pinned file: Hugging Face
repository commit plus the SHA-256 of the file (the registry's LFS digest, 2026-12-16; large: 2026-12-28).
Qwen2.5 0.5B, 1.5B and 7B instruct are Apache-2.0. The 3B model is under the Qwen Research License
(research and evaluation only) and is never a preset. large is bartowski's conversion, because Qwen's own
file of that model comes in two parts and the server gets one. hack/check-chart.sh asserts the table.

- memory: what the server needs with that file, as the pod's request and limit; memoryLimit when the limit is
  a higher one (kubepulse.localModelMemory).
- memoryLimitAbove: the server does not start with this limit or a lower one.
- storage: the volume, with room for the files of the other presets (kubepulse.localModelStorage).
- startMinutes: how long reading the file into memory may take (the startup probe).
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
  storage: 5Gi
  startMinutes: 10
default:
  repo: Qwen/Qwen2.5-1.5B-Instruct-GGUF
  commit: 91cad51170dc346986eccefdc2dd33a9da36ead9
  file: qwen2.5-1.5b-instruct-q4_k_m.gguf
  sha256: 6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e
  alias: qwen2.5-1.5b-instruct
  memory: 3Gi
  storage: 5Gi
  startMinutes: 10
better:
  repo: Qwen/Qwen2.5-1.5B-Instruct-GGUF
  commit: 91cad51170dc346986eccefdc2dd33a9da36ead9
  file: qwen2.5-1.5b-instruct-q8_0.gguf
  sha256: d7efb072e7724d25048a4fda0a3e10b04bdef5d06b1403a1c93bd9f1240a63c8
  alias: qwen2.5-1.5b-instruct-q8_0
  memory: 3Gi
  storage: 5Gi
  startMinutes: 10
large:
  repo: bartowski/Qwen2.5-7B-Instruct-GGUF
  commit: 8911e8a47f92bac19d6f5c64a2e2095bd2f7d031
  file: Qwen2.5-7B-Instruct-Q4_K_M.gguf
  sha256: 65b8fcd92af6b4fefa935c625d1ac27ea29dcb6ee14589c55a8f115ceaaa1423
  alias: qwen2.5-7b-instruct
  memory: 5632Mi
  memoryLimit: 7Gi
  memoryLimitAbove: 5Gi
  storage: 10Gi
  startMinutes: 30
{{- end -}}

{{/*
The model to serve, as YAML: url, file (name on the PVC), sha256, alias, storage, startMinutes and, for a
preset, its memory rows. A custom url wins over the preset. It may be a large file: it gets the longer time.
*/}}
{{- define "kubepulse.localModel" -}}
{{- $lm := .Values.remediation.localModel -}}
{{- if $lm.custom.url -}}
{{- dict "url" $lm.custom.url "file" "model.gguf" "sha256" $lm.custom.sha256 "alias" (default "custom-model" $lm.custom.alias) "storage" "5Gi" "startMinutes" 30 | toYaml -}}
{{- else -}}
{{- $p := get (include "kubepulse.localModelPresets" . | fromYaml) $lm.preset -}}
{{- $url := printf "https://huggingface.co/%s/resolve/%s/%s" $p.repo $p.commit $p.file -}}
{{- merge (dict "url" $url) (omit $p "repo" "commit") | toYaml -}}
{{- end -}}
{{- end -}}

{{/*
The server's memory, as YAML: request and limit. resources.memory and resources.memoryLimit win over the
preset's amounts, and one of them alone sets both. The request is never below what the server uses: the
scheduler could then pick a node without the memory, and the server is killed there. So it equals the limit,
unless the preset was measured (large) or the user sets two amounts. Empty for a custom url without an
amount: kubepulse.validateLocalModel refuses that.
*/}}
{{- define "kubepulse.localModelMemory" -}}
{{- $r := .Values.remediation.localModel.resources -}}
{{- $m := include "kubepulse.localModel" . | fromYaml -}}
{{- if or $r.memory $r.memoryLimit -}}
{{- dict "request" (coalesce $r.memory $r.memoryLimit) "limit" (coalesce $r.memoryLimit $r.memory) | toYaml -}}
{{- else -}}
{{- dict "request" $m.memory "limit" (coalesce $m.memoryLimit $m.memory) | toYaml -}}
{{- end -}}
{{- end -}}

{{/* The size of the model volume: storage.size, or what the preset needs. */}}
{{- define "kubepulse.localModelStorage" -}}
{{- coalesce .Values.remediation.localModel.storage.size (include "kubepulse.localModel" . | fromYaml).storage -}}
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
Guards for the local model. A custom model needs a memory amount, and the large preset one that its server
starts with. The provider keys must stay at their chart defaults: the chart renders them, and a different
value would silently be overridden. Messages are matched by hack/check-chart.sh.
*/}}
{{- define "kubepulse.validateLocalModel" -}}
{{- $v := .Values -}}
{{- if $v.remediation.localModel.enabled -}}
{{- $lm := include "kubepulse.localModel" . | fromYaml -}}
{{- $memory := include "kubepulse.localModelMemory" . | fromYaml -}}
{{- if not $memory.request -}}
{{- fail "kubepulse: remediation.localModel.custom.url needs remediation.localModel.resources.memory: the chart knows what its presets need, not what your model needs (chart README, In-cluster model)." -}}
{{- end -}}
{{- if and $lm.memoryLimitAbove (le (include "kubepulse.bytes" $memory.limit | float64) (include "kubepulse.bytes" $lm.memoryLimitAbove | float64)) -}}
{{- fail (printf "kubepulse: remediation.localModel.preset=%s needs a memory limit above %s, and it is %v. The server reads the whole model into memory and is killed while it starts. Leave remediation.localModel.resources.memory and memoryLimit empty (%s requested, limit %s), or choose a smaller preset (chart README, In-cluster model)." $v.remediation.localModel.preset $lm.memoryLimitAbove $memory.limit $lm.memory $lm.memoryLimit) -}}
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
