{{/*
Render an Ingress. Call with
(dict "ctx" $ "ingress" .Values.x.ingress "name" "..." "service" "..." "port" "..." "component" "...").
*/}}
{{- define "sdrangel.ingress" -}}
{{- $ctx := .ctx }}
{{- $svc := .service }}
{{- $port := .port }}
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: {{ .name }}
  labels:
    {{- include "sdrangel.labels" $ctx | nindent 4 }}
    app.kubernetes.io/component: {{ .component }}
  {{- with .ingress.annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
spec:
  {{- with .ingress.className }}
  ingressClassName: {{ . }}
  {{- end }}
  {{- with .ingress.tls }}
  tls:
    {{- range . }}
    - hosts:
        {{- range .hosts }}
        - {{ . | quote }}
        {{- end }}
      {{- with .secretName }}
      secretName: {{ . }}
      {{- end }}
    {{- end }}
  {{- end }}
  rules:
    {{- range .ingress.hosts }}
    {{- /* Hosts may be plain strings or {host, paths}. A host with no paths gets "/" (Prefix). */}}
    {{- $host := . }}
    {{- $paths := list (dict "path" "/" "pathType" "Prefix") }}
    {{- if kindIs "map" . }}
    {{- $host = .host }}
    {{- with .paths }}{{ $paths = . }}{{ end }}
    {{- end }}
    - {{ with $host }}host: {{ . | quote }}
      {{ end }}http:
        paths:
          {{- range $paths }}
          - path: {{ .path | default "/" }}
            pathType: {{ .pathType | default "Prefix" }}
            backend:
              service:
                name: {{ $svc }}
                port:
                  name: {{ $port }}
          {{- end }}
    {{- end }}
{{- end }}
