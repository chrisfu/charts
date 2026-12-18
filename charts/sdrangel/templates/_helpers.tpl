{{/*
Expand the name of the chart.
*/}}
{{- define "sdrangel.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name, truncated so suffixed names
(-web, -mcp, -mcp-token) stay within the 63 character limit.
*/}}
{{- define "sdrangel.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 52 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 52 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 52 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "sdrangel.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels.
*/}}
{{- define "sdrangel.labels" -}}
app.kubernetes.io/name: {{ include "sdrangel.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{ include "sdrangel.metaLabels" . }}
{{- end }}

{{/*
Labels without name/instance, for pod templates that add selector labels.
*/}}
{{- define "sdrangel.metaLabels" -}}
helm.sh/chart: {{ include "sdrangel.chart" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- with .Values.commonLabels }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{/*
Selector labels. Call with (dict "ctx" $ "component" "server").
*/}}
{{- define "sdrangel.selectorLabels" -}}
app.kubernetes.io/name: {{ include "sdrangel.name" .ctx }}
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{- define "sdrangel.serverImage" -}}
{{- printf "%s:%s" .Values.image.repository (default (printf "v%s" .Chart.AppVersion) .Values.image.tag) }}
{{- end }}

{{- define "sdrangel.webFullname" -}}
{{- printf "%s-web" (include "sdrangel.fullname" .) }}
{{- end }}

{{- define "sdrangel.mcpFullname" -}}
{{- printf "%s-mcp" (include "sdrangel.fullname" .) }}
{{- end }}

{{/*
Name of the Secret holding the MCP bearer token.
*/}}
{{- define "sdrangel.mcpSecretName" -}}
{{- if .Values.mcp.auth.existingSecret }}
{{- .Values.mcp.auth.existingSecret }}
{{- else }}
{{- printf "%s-mcp-token" (include "sdrangel.fullname" .) }}
{{- end }}
{{- end }}

{{- define "sdrangel.mcpSecretKey" -}}
{{- if .Values.mcp.auth.existingSecret }}
{{- .Values.mcp.auth.existingSecretKey }}
{{- else }}
{{- "token" }}
{{- end }}
{{- end }}

{{/*
Name of the Secret holding the web htpasswd file.
*/}}
{{- define "sdrangel.webAuthSecretName" -}}
{{- if .Values.web.auth.existingSecret }}
{{- .Values.web.auth.existingSecret }}
{{- else }}
{{- printf "%s-web-auth" (include "sdrangel.fullname" .) }}
{{- end }}
{{- end }}

{{/*
The web password: from values, else the existing Secret (helm install/upgrade
only), else random. Tools that render with `helm template`, such as Argo CD,
cannot read the existing Secret, so they must set a password or use an
existing Secret; see the README.
*/}}
{{- define "sdrangel.webPassword" -}}
{{- .Values.web.auth.password | default (include "sdrangel.existingSecretValue" (dict "ctx" . "name" (include "sdrangel.webAuthSecretName" .) "key" "password")) | default (randAlphaNum 24) }}
{{- end }}

{{/*
Read a key from a Secret that already exists in the cluster, so generated
credentials survive upgrades. Returns "" when the Secret or key is missing
(including under `helm template`, where lookup returns nothing).
Call with (dict "ctx" $ "name" "secret-name" "key" "key").
*/}}
{{- define "sdrangel.existingSecretValue" -}}
{{- $secret := lookup "v1" "Secret" .ctx.Release.Namespace .name }}
{{- if and $secret $secret.data }}
{{- $value := index $secret.data .key | default "" }}
{{- if $value }}{{ $value | b64dec }}{{ end }}
{{- end }}
{{- end }}

{{/*
Guard rails: refuse configurations that would expose the radio without auth.
*/}}
{{- define "sdrangel.validate" -}}
{{- if and .Values.mcp.enabled (not .Values.mcp.auth.enabled) }}
{{- if or .Values.mcp.ingress.enabled (ne .Values.mcp.service.type "ClusterIP") .Values.hostNetwork }}
{{- fail "mcp.auth.enabled=false is only allowed while the MCP server stays ClusterIP, with no ingress and no hostNetwork. Anyone who can reach an unauthenticated MCP server can control your radio." }}
{{- end }}
{{- end }}
{{- if and .Values.sdrangel.remoteTcp.enabled (not .Values.sdrangel.remoteTcp.hwType) (not .Values.sdrangel.remoteTcp.serial) }}
{{- fail "sdrangel.remoteTcp.enabled=true needs sdrangel.remoteTcp.hwType (e.g. LimeSDR, RTLSDR, HackRF, SDRplayV3, AirspyHF) or sdrangel.remoteTcp.serial. sdrangelsrv will not start without one. See \"Share the SDR with other apps\" in the README for how to find them." }}
{{- end }}
{{- if and .Values.sdrangel.remoteTcp.enabled (not (has (int .Values.sdrangel.remoteTcp.sampleBits) (list 8 16 24 32))) }}
{{- fail "sdrangel.remoteTcp.sampleBits must be 8, 16, 24 or 32." }}
{{- end }}
{{- if and .Values.mcp.ingress.enabled (not .Values.mcp.enabled) }}
{{- fail "mcp.ingress.enabled requires mcp.enabled=true." }}
{{- end }}
{{- if and .Values.web.ingress.enabled (not .Values.web.enabled) }}
{{- fail "web.ingress.enabled requires web.enabled=true." }}
{{- end }}
{{- if and .Values.web.auth.enabled .Values.web.auth.existingSecret .Values.web.auth.password }}
{{- fail "Set either web.auth.password or web.auth.existingSecret, not both." }}
{{- end }}
{{- end }}

{{/*
Spec fields shared by the Services that can be exposed on the LAN (MCP,
Remote TCP, web): type plus the LoadBalancer/NodePort options, rendered only
for the types they apply to. Call with the service values block.
*/}}
{{- define "sdrangel.exposedServiceSpec" -}}
type: {{ .type }}
{{- if and .loadBalancerIP (eq .type "LoadBalancer") }}
loadBalancerIP: {{ .loadBalancerIP }}
{{- end }}
{{- if and .loadBalancerSourceRanges (eq .type "LoadBalancer") }}
loadBalancerSourceRanges:
  {{- toYaml .loadBalancerSourceRanges | nindent 2 }}
{{- end }}
{{- if and .externalTrafficPolicy (has .type (list "LoadBalancer" "NodePort")) }}
externalTrafficPolicy: {{ .externalTrafficPolicy }}
{{- end }}
{{- end }}

{{- define "sdrangel.remoteTcpFullname" -}}
{{- printf "%s-remote-tcp" (include "sdrangel.fullname" .) }}
{{- end }}
