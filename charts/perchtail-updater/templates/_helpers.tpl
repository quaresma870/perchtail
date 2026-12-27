{{/* The release's name, cut to the 63 characters a label value allows. */}}
{{- define "perchtail-updater.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{/* Different from PerchTail's selector labels (name perchtail), so neither
Deployment, Service nor NetworkPolicy ever selects the other's pods. */}}
{{- define "perchtail-updater.selectorLabels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "perchtail-updater.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "perchtail-updater.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{/* registry/repository:tag, or @digest when one is given. */}}
{{- define "perchtail-updater.image" -}}
{{- $repository := printf "%s/%s" .Values.image.registry .Values.image.repository | trimPrefix "/" -}}
{{- if .Values.image.digest -}}
{{- printf "%s@%s" $repository .Values.image.digest -}}
{{- else -}}
{{- printf "%s:%s" $repository (.Values.image.tag | default .Chart.AppVersion) -}}
{{- end -}}
{{- end -}}

{{/* The PerchTail release the updater upgrades; fails without it. */}}
{{- define "perchtail-updater.release" -}}
{{- required `
perchtail.release is required: the name of the Helm release of the perchtail
chart this updater upgrades (see it with: helm list -n <namespace>).

  helm install perchtail-updater charts/perchtail-updater -n <namespace> \
    --set perchtail.release=perchtail \
    --set token.existingSecret=perchtail-updater-token
` .Values.perchtail.release -}}
{{- end -}}

{{/* The name of PerchTail's Deployment, as the perchtail chart works it out
(its "perchtail.fullname"), or perchtail.fullname when it was changed. */}}
{{- define "perchtail-updater.perchtailFullname" -}}
{{- if .Values.perchtail.fullname -}}
{{- .Values.perchtail.fullname -}}
{{- else -}}
{{- $release := include "perchtail-updater.release" . -}}
{{- if contains "perchtail" $release -}}
{{- $release | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-perchtail" $release | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* The Secret holding the API token; fails without one. */}}
{{- define "perchtail-updater.tokenSecret" -}}
{{- required `
token.existingSecret is required: the Secret holding the token PerchTail sends
to the updater. The chart never makes one up. Create it, and give the same
Secret to the perchtail chart (updater.existingSecret):

  kubectl -n <namespace> create secret generic perchtail-updater-token \
    --from-literal=token="$(openssl rand -base64 32)"
` .Values.token.existingSecret -}}
{{- end -}}
