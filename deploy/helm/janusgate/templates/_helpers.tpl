{{- define "janusgate.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "janusgate.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "janusgate.labels" -}}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "janusgate.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "janusgate.selectorLabels" -}}
app.kubernetes.io/name: {{ include "janusgate.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "janusgate.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "janusgate.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "janusgate.secretName" -}}
{{- if .Values.secret.existingSecret -}}
{{- .Values.secret.existingSecret -}}
{{- else -}}
{{- printf "%s-secret" (include "janusgate.fullname" .) -}}
{{- end -}}
{{- end -}}

{{- define "janusgate.graphicalGateway.fullname" -}}
{{- printf "%s-graphical-gateway" (include "janusgate.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "janusgate.frontend.fullname" -}}
{{- printf "%s-frontend" (include "janusgate.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Frontend pods must not match the backend Service selector (name+instance). */}}
{{- define "janusgate.frontend.selectorLabels" -}}
app.kubernetes.io/name: {{ printf "%s-frontend" (include "janusgate.name" .) | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "janusgate.frontend.backendHost" -}}
{{- default (include "janusgate.fullname" .) .Values.frontend.backendHost -}}
{{- end -}}

{{- define "janusgate.frontend.backendPort" -}}
{{- default .Values.service.port .Values.frontend.backendPort -}}
{{- end -}}

{{- define "janusgate.gateway.fullname" -}}
{{- printf "%s-connection-gateway" (include "janusgate.fullname" . | trunc 44 | trimSuffix "-") -}}
{{- end -}}

{{- define "janusgate.gateway.selectorLabels" -}}
app.kubernetes.io/name: {{ include "janusgate.gateway.fullname" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}
