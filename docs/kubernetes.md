# Kubernetes

PerchTail installs on Kubernetes with its Helm chart, published with every release at `oci://ghcr.io/quaresma870/charts/perchtail` (source in [`charts/perchtail/`](../charts/perchtail)).

## What the chart runs

- **One pod**, always (`Recreate` strategy; [high-availability.md](high-availability.md)).
- **A data volume** (`ReadWriteOnce` PVC at `/data`): database, credential salt, pinned SSH host keys, logs and backups. Block storage only, never NFS or another `ReadWriteMany` share.
- **Scratch** in a size-limited `emptyDir`; `SCRATCH_DIR` is `/scratch/files` (mode 0700), emptied at startup. `SCRATCH_MAX_GB` stays below the limit, so PerchTail evicts old copies and refuses new fetches before scratch reaches it in normal use. It is not a hard ceiling: copies made at the same time can pass it by up to `MAX_FETCH_MB` times the concurrency limit, and a pod whose scratch passes the `emptyDir` limit is evicted. Lower `MAX_FETCH_MB` or the concurrency limits, or raise `scratch.sizeLimitGi`, to leave that room.
- **A ClusterIP Service** on port 80, optionally an Ingress and a NetworkPolicy.
- **The Docker Compose restrictions**: uid/gid 10001, non-root, read-only root filesystem, no privilege escalation, no capabilities, `RuntimeDefault` seccomp, `/tmp` in memory, no service account token.
- **Probes without a token** (`/healthz`, `/readyz`), with up to five minutes for the first start's migrations. No Helm hooks.

## Requirements

- Kubernetes 1.29+ and Helm 3.8+ (OCI charts).
- A storage class for `ReadWriteOnce` block volumes.
- An ingress controller with TLS: session cookies are only sent over HTTPS (`SESSION_COOKIE_SECURE` stays `true`).

## The encryption key

`CREDENTIAL_ENCRYPTION_KEY` (with the salt in the volume) encrypts stored credentials and keys the audit chain ([credential-key-rotation.md](credential-key-rotation.md)). The chart never generates one. Create a Secret and keep a copy outside the cluster:

```bash
kubectl create namespace perchtail
kubectl -n perchtail create secret generic perchtail-key \
  --from-literal=credential-encryption-key="$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")"
```

Without a key, `helm install` stops and says how. `credentialEncryptionKey.value` also works, but puts the key in your values.

The pod reads the key when it starts. After changing the Secret, for example to rotate the key ([credential-key-rotation.md](credential-key-rotation.md)), restart it: `kubectl -n perchtail rollout restart deployment/<release>`.

Secrets don't go in `env`, whose values anyone who can read the Deployment sees: the chart refuses `DATABASE_URL`, `CREDENTIAL_ENCRYPTION_KEY` and `BACKUP_ENCRYPTION_KEY` there. Use `database.existingSecret`, `credentialEncryptionKey.existingSecret` and, for `BACKUP_ENCRYPTION_KEY`, an `extraEnv` entry with `valueFrom.secretKeyRef`:

```yaml
extraEnv:
  - name: BACKUP_ENCRYPTION_KEY
    valueFrom:
      secretKeyRef:
        name: perchtail-backup-key
        key: backup-encryption-key
```

## Installing

Keep your settings in a values file and pass it at the install and every upgrade, e.g. `perchtail-values.yaml`:

```yaml
credentialEncryptionKey:
  existingSecret: perchtail-key
env:
  PUBLIC_BASE_URL: https://perchtail.example.com
```

```bash
helm install perchtail oci://ghcr.io/quaresma870/charts/perchtail --version <version> -n perchtail -f perchtail-values.yaml
```

Always give `--version` (the chart's version is the release's, and installs its image); pre-releases only when named. The versions are on the [releases page](https://github.com/quaresma870/perchtail/releases), and `helm show chart oci://ghcr.io/quaresma870/charts/perchtail` prints the latest one's `version`. The chart is also the release asset `perchtail-<version>.tgz` (in the signed `SHA256SUMS`; for verified installs or without access to `ghcr.io`) and `charts/perchtail` at the release tag:

```bash
helm install perchtail ./perchtail-<version>.tgz -n perchtail -f perchtail-values.yaml
helm install perchtail charts/perchtail -n perchtail -f perchtail-values.yaml   # after git checkout v<version>
```

The first super admin's temporary password stays in the volume until changed:

```bash
kubectl -n perchtail exec deploy/perchtail -- cat /data/db/initial-admin-password
```

Sign in, set your password and two-factor authentication. Before an ingress exists, `kubectl -n perchtail port-forward svc/perchtail 8080:80` serves `http://127.0.0.1:8080`; signing in over HTTP needs `env.SESSION_COOKIE_SECURE=false` (tests only).

## Verifying the chart

From 1.0.0 on the chart has GitHub build provenance and is in the release's signed `SHA256SUMS`: see [verifying-releases.md](verifying-releases.md#the-helm-chart). Then install the file you verified.

## Main values

All values, with comments: [`values.yaml`](../charts/perchtail/values.yaml); `values.schema.json` refuses unknown or mistyped ones.

| Value | Default | What it does |
|---|---|---|
| `credentialEncryptionKey.existingSecret`, `.existingSecretKey` | none, `credential-encryption-key` | Secret and key holding `CREDENTIAL_ENCRYPTION_KEY`. |
| `database.existingSecret`, `.existingSecretKey` | none, `database-url` | Secret holding `DATABASE_URL` ([PostgreSQL](#postgresql)); without it, SQLite. |
| `extraVolumes`, `extraVolumeMounts` | none | Extra volumes, e.g. the PostgreSQL CA certificate. |
| `image.registry`, `.repository`, `.tag`, `.digest`, `.pullSecrets` | `ghcr.io`, `quaresma870/perchtail`, chart `appVersion`, none, none | Image source; a digest wins over the tag. |
| `persistence.size`, `.storageClass`, `.existingClaim` | `10Gi`, cluster default, none | The data volume. |
| `scratch.sizeLimitGi`, `scratch.maxGb` | `6`, `5` | Scratch limit and `SCRATCH_MAX_GB` (must be below it); enough for up to 10 people at once. Raise both for more people or large files: `20` and `10` up to 50 people, `32` and `16` up to about 60 ([sizing.md](sizing.md#recommended-configuration)). |
| `env` | none | Plain settings ([configuration.md](configuration.md)). The chart sets `PERCHTAIL_INSTALL=kubernetes` (Updates card shows `helm upgrade`); yours replaces it. |
| `extraEnv`, `extraEnvFrom` | none | Full env entries and `envFrom` sources. |
| `resources` | requests 250m CPU, 512Mi; limit 1Gi | Enough for up to 10 people at once. For more, take the memory of [sizing.md](sizing.md#recommended-configuration) as the limit and half of it as the request (2Gi and 1Gi up to 50 people, 4Gi and 2Gi up to about 60), and request 1 CPU or more without a CPU limit, or one of at least the CPU there, so sign-in bursts aren't throttled. `/tmp` is in memory and counts against the memory limit. |
| `ingress.*` | off | `className`, `annotations`, `hosts`, `tls`. |
| `networkPolicy.*` | off | In: ingress controller namespace and `extraIngress`; out: open unless `egress` is given. |
| `updater.url`, `updater.existingSecret`, `updater.existingSecretKey` | none, none, `token` | The updater of the [one-click upgrade](#one-click-upgrade) and the Secret holding its token, mounted read-only as a file. Without `url`, nothing in the Deployment changes. |
| `probes.startup.periodSeconds`, `.failureThreshold` | `5`, `60` | How long the first start has up to (5 minutes). Must cover the migrations and, after a rolled-back upgrade, the restore of the backup. |

## Ingress, TLS and the client's address

```yaml
env:
  PUBLIC_BASE_URL: https://perchtail.example.com
  TRUSTED_PROXIES: 10.244.0.0/16   # the ingress controller's pods
ingress:
  enabled: true
  className: nginx
  annotations:
    # WebSocket of the push agents
    nginx.ingress.kubernetes.io/proxy-read-timeout: "3600"
    nginx.ingress.kubernetes.io/proxy-send-timeout: "3600"
  hosts:
    - host: perchtail.example.com
      paths:
        - path: /
          pathType: Prefix
  tls:
    - secretName: perchtail-tls
      hosts:
        - perchtail.example.com
```

- **Push agents** keep a WebSocket open on `wss://<host>/agent/connect`; ingress-nginx closes it after 60 quiet seconds unless the timeouts above are set. Other controllers have their own setting.
- **Client address**: `X-Forwarded-For` is only believed from `TRUSTED_PROXIES` (loopback by default). Set it to the pod network, or the audit log records the controller's address ([audit-events.md](audit-events.md#client-address)).
- **NetworkPolicy**: `networkPolicy.enabled` admits only `networkPolicy.ingressControllerNamespace` and `networkPolicy.extraIngress` rules; `networkPolicy.egress` restricts traffic out (example in `values.yaml`).
- **Monitoring**: a Prometheus in another namespace needs an `extraIngress` rule to reach `/metrics` or `/monitoring/health` ([monitoring.md](monitoring.md)), plus the monitoring token (and an address in `MONITORING_ALLOWED_NETWORKS` when set):

  ```yaml
  networkPolicy:
    enabled: true
    extraIngress:
      - from:
          - namespaceSelector:
              matchLabels:
                kubernetes.io/metadata.name: monitoring
            podSelector:
              matchLabels:
                app.kubernetes.io/name: prometheus
        ports:
          - port: http
            protocol: TCP
  ```

## Backups

Both are needed to restore; keep them apart:

- **The data volume**: storage snapshots, or PerchTail's encrypted backups in `/data/backups` (Settings → Backups and updates, or `kubectl -n perchtail exec deploy/perchtail -- python -m app.backup create`), copied out with `kubectl -n perchtail cp <pod>:/data/backups/<file> ./<file>` ([backup-and-restore.md](backup-and-restore.md)).
- **The key** in the Secret, with a copy outside the cluster.

## Restoring a backup

The restore needs PerchTail stopped (it takes the instance lock), so it runs in a pod of its own on the same volume.

1. If the backup isn't in the volume yet, copy it in while PerchTail runs:

   ```bash
   POD=$(kubectl -n perchtail get pods -l app.kubernetes.io/instance=perchtail -o jsonpath='{.items[0].metadata.name}')
   kubectl -n perchtail exec "$POD" -- mkdir -p -m 0700 /data/backups
   kubectl -n perchtail cp ./<file> "$POD:/data/backups/<file>"
   ```

2. Stop PerchTail and wait for its pod to go:

   ```bash
   kubectl -n perchtail scale deploy/perchtail --replicas=0
   kubectl -n perchtail wait --for=delete pod -l app.kubernetes.io/instance=perchtail --timeout=120s
   ```

3. Run the restore with PerchTail's image, volume, key and restrictions, `perchtail-restore.yaml`:

   ```yaml
   apiVersion: v1
   kind: Pod
   metadata:
     name: perchtail-restore
   spec:
     restartPolicy: Never
     automountServiceAccountToken: false
     securityContext:
       runAsUser: 10001
       runAsGroup: 10001
       runAsNonRoot: true
       fsGroup: 10001
       fsGroupChangePolicy: OnRootMismatch
       seccompProfile:
         type: RuntimeDefault
     containers:
       - name: restore
         # The image the Deployment runs:
         # kubectl -n perchtail get deploy perchtail -o jsonpath='{.spec.template.spec.containers[0].image}'
         image: ghcr.io/quaresma870/perchtail:<version>
         command: ["python", "-m", "app.backup", "restore", "/data/backups/<file>"]
         env:
           - name: CREDENTIAL_ENCRYPTION_KEY
             valueFrom:
               secretKeyRef:
                 name: perchtail-key
                 key: credential-encryption-key
           # With a backup key of its own, from its Secret, as the Deployment
           # has it; never as a plain value:
           # - name: BACKUP_ENCRYPTION_KEY
           #   valueFrom:
           #     secretKeyRef:
           #       name: perchtail-backup-key
           #       key: backup-encryption-key
           # On PostgreSQL, DATABASE_URL from database.existingSecret (and the
           # CA's volume, if the URL names one), as the Deployment has it.
           # Add any env or extraEnv entry of your values that changes a path,
           # as the Deployment has them.
         securityContext:
           readOnlyRootFilesystem: true
           allowPrivilegeEscalation: false
           capabilities:
             drop:
               - ALL
         volumeMounts:
           - name: data
             mountPath: /data
           - name: tmp
             mountPath: /tmp
     volumes:
       - name: data
         persistentVolumeClaim:
           claimName: perchtail-data
       - name: tmp
         emptyDir:
           medium: Memory
   ```

   ```bash
   kubectl -n perchtail apply -f perchtail-restore.yaml
   kubectl -n perchtail logs -f pod/perchtail-restore
   kubectl -n perchtail get pod perchtail-restore   # STATUS Completed: the restore worked
   kubectl -n perchtail delete pod perchtail-restore
   ```

   What the restore checks and leaves behind: [backup-and-restore.md](backup-and-restore.md#restoring).

4. Start PerchTail; it migrates the restored database as it starts:

   ```bash
   kubectl -n perchtail scale deploy/perchtail --replicas=1
   ```

### Rolling back an upgrade

Note the name of the `pre-upgrade` backup before you stop PerchTail: `backup create` prints it, and while PerchTail runs `kubectl -n perchtail exec deploy/perchtail -- python -m app.backup list` lists the backups. With PerchTail stopped there is no pod to run it in.

Restore the `pre-upgrade` backup ([upgrade.md](upgrade.md#rolling-back)): step 2, step 3 with the previous version's image, then `helm rollback perchtail -n perchtail` (or `helm upgrade` with the previous `--version` and your values), then step 4 if it isn't running. On PostgreSQL, add `--replace-newer-schema` to the restore command of step 3, so that the previous version replaces the schema the new one migrated ([backup-and-restore.md](backup-and-restore.md#rolling-back-an-upgrade)), instead of dropping and re-creating the database (from 1.1.0 on; to go back to an earlier version, drop and re-create the database empty first).

## Upgrading

Back up first with `python -m app.backup` (on PostgreSQL, with PostgreSQL's own tools too, [PostgreSQL](#postgresql)), then upgrade with your values file to the new `<version>`:

```bash
# From 1.1.0 on; leave it out when upgrading from an earlier version
kubectl -n perchtail exec deploy/perchtail -- python -m app.maintenance on
kubectl -n perchtail exec deploy/perchtail -- python -m app.backup create --reason pre-upgrade
helm upgrade perchtail oci://ghcr.io/quaresma870/charts/perchtail --version <version> -n perchtail -f perchtail-values.yaml \
  --set image.digest=sha256:<digest>
kubectl -n perchtail rollout status deploy/perchtail
kubectl -n perchtail exec deploy/perchtail -- python -m app.maintenance off
```

[Maintenance mode](upgrade.md#maintenance-mode) keeps users out from before the backup until the new pod is ready; the new pod starts in maintenance, as the marker is in the data volume.

`image.digest` pins the upgrade to the image the release signed: take it from the release's `perchtail-image.json` after checking its signature ([verifying-releases.md](verifying-releases.md#the-signed-image-manifest)), or copy the whole command from **Settings → Backups and updates**, where PerchTail has already checked it against the release key (from 1.1.0 on; an earlier version shows the command without the digest). Without `--set image.digest`, the chart installs the release's image by tag.

From the asset or a checkout, use `./perchtail-<version>.tgz` or `charts/perchtail` instead. **Settings → Backups and updates** shows these steps once a new version is out ([upgrade.md](upgrade.md#the-updates-card)), or **Upgrade now** when the [one-click upgrade](#one-click-upgrade) is set up. Prefer your values file to `--reuse-values`, which ignores the new chart's defaults. The new pod runs the migrations and the new release's image unless `image.tag` or `image.digest` says otherwise. Once `kubectl -n perchtail rollout status deploy/perchtail` is done, `/readyz` names the version that runs ([upgrade.md](upgrade.md#confirming-the-version)).

## One-click upgrade

With the updater installed, a super admin can upgrade PerchTail from **Settings → Backups and updates → Updates** with **Upgrade now** ([upgrade.md](upgrade.md#one-click-upgrade)). The updater is a second Helm release, the `perchtail-updater` chart (source in [`charts/perchtail-updater/`](../charts/perchtail-updater)), installed in PerchTail's namespace. It runs `helm upgrade` of PerchTail's own release to the new version, so the release stays managed by Helm, and `helm rollback` if the new version doesn't become ready. PerchTail's pod gets no access to the Kubernetes API: it only sends the updater a version number, with a token. Nothing changes without the two values below.

1. Create the token PerchTail and the updater share, in the namespace of the PerchTail release. Keep it as secret as `CREDENTIAL_ENCRYPTION_KEY`; the chart never makes one up:

   ```bash
   kubectl -n perchtail create secret generic perchtail-updater-token \
     --from-literal=token="$(openssl rand -base64 32)"
   ```

2. Install the updater, naming the Helm release of PerchTail (`helm list -n perchtail`) and the Secret. The chart is published with the same version as PerchTail's, at `oci://ghcr.io/quaresma870/charts/perchtail-updater`, and as the release asset `perchtail-updater-<version>.tgz` ([verifying-releases.md](verifying-releases.md#the-updaters-chart-and-image-on-kubernetes)):

   ```bash
   helm install perchtail-updater oci://ghcr.io/quaresma870/charts/perchtail-updater --version <version> -n perchtail \
     --set perchtail.release=perchtail --set token.existingSecret=perchtail-updater-token
   ```

3. Give PerchTail the updater's address and the same Secret, in your values file, and upgrade the PerchTail release with it ([Upgrading](#upgrading)):

   ```yaml
   updater:
     url: http://perchtail-updater.perchtail.svc:8080
     existingSecret: perchtail-updater-token
   ```

   The pod gets `UPDATER_URL` and `UPDATER_TOKEN_FILE`, with the Secret mounted read-only as a file, never as an environment variable.

4. A super admin turns on the switch under **Settings → Backups and updates → Updates** ([upgrade.md](upgrade.md#turning-it-on)).

`perchtail.release` is the release's name, not its Deployment's. The updater works out the Deployment's name as the `perchtail` chart does (the release's name, with `-perchtail` added unless it already contains `perchtail`); set `perchtail.fullname` only if you gave PerchTail another name. The updater has its own Deployment, ServiceAccount, Role, RoleBinding, Service (ClusterIP, port 8080) and a claim of 64 Mi for its state (`persistence.size`, `persistence.storageClass`), kept by `helm uninstall` as PerchTail's is. It runs one pod, as uid 65532, with a read-only root filesystem, no capabilities and `RuntimeDefault` seccomp, and is the only pod of the namespace that mounts a ServiceAccount token. A NetworkPolicy (`networkPolicy.enabled`, on by default; it needs a network plugin that enforces policies) lets only PerchTail's pods (`app.kubernetes.io/name=perchtail` and `app.kubernetes.io/instance=<perchtail.release>`) reach its port. It needs egress to the Kubernetes API server, `github.com`, `ghcr.io` and Sigstore ([updater.md](updater.md#network-access)); if you restrict egress, allow those. All its values are in [`values.yaml`](../charts/perchtail-updater/values.yaml).

### What an upgrade does

The updater checks the release as on Docker ([updater.md](updater.md#what-the-updater-checks)) and the new version's chart, from the signed `SHA256SUMS`. When PerchTail asks for the switch, after its `pre-upgrade` backup, the updater runs `helm upgrade` of that verified chart with the release's own values and the new image pinned by its verified digest, and follows the new pod until it is ready and runs that digest. If the pod doesn't start, isn't ready in time or runs another image, it runs `helm rollback` to the revision it saved first, and the previous version's entrypoint restores the `pre-upgrade` backup ([updater.md](updater.md#kubernetes)). The steps are the same on SQLite and PostgreSQL.

- **Kubernetes versions.** The updater's `helm` is 3.22.2, which Helm supports on Kubernetes 1.34 to 1.37 ([Helm's version support policy](https://helm.sh/docs/v3/topics/version_skew/)). The one-click upgrade and its rollback were tested on Kubernetes 1.29 and 1.37; a cluster older than 1.34 is outside what Helm supports. The `perchtail` chart, which your own `helm` installs, doesn't depend on the updater's.
- **The values stay.** The new chart's defaults and the release's own values are kept (`--reset-then-reuse-values`); only `image.digest` and `image.tag` change. They stay among the release's values afterwards, so a later `helm upgrade --reuse-values` by hand would keep that image: use your values file as in [Upgrading](#upgrading), or `--reset-then-reuse-values` with the new `image.digest`.
- **Timeouts.** The updater waits `readyTimeout` minutes (15 by default, 2 to 60; `PERCHTAIL_UPDATER_READY_TIMEOUT`) for the new pod. PerchTail's startup probe (`probes.startup`, `periodSeconds` times `failureThreshold`: 5 minutes by default) kills a pod that isn't up in time, which the updater takes as a failed start and rolls back. Both must leave room for the new version's migrations and, after a rollback, for the restore of the backup: raise `probes.startup.failureThreshold` (and `readyTimeout`) for a large database.
- **A ReadWriteOnce claim and `Recreate`.** The old pod stops before the new one starts, so the claim moves cleanly; an old pod stuck terminating on a lost node keeps the claim, and the attempt ends `not_ready` or `rollback_not_ready` ([upgrade.md](upgrade.md#rolling-back)).
- **No pre-pull.** The node pulls the new image when its pod starts; an image it can't pull is a failed start and is rolled back.

### GitOps

An install managed by GitOps keeps the steps by hand: a tool such as Flux or Argo CD would put back the version its repository names, on a database the new version has already migrated, which the previous version refuses to start on. The updater refuses such installs before downloading anything, and the dialog's precheck says why:

- no Helm release in the namespace (Argo CD renders the chart without one, as does `helm template | kubectl apply`): "This install wasn't made with Helm";
- Flux's labels on the Deployment: "This install is managed by GitOps";
- `gitops: true` in the updater's values, for any other tool that would revert the change: the same refusal. Set it, or don't install the updater.

The updater also refuses (`unsupported_layout`) when the release's values pin `image.tag` to another version than the chart's, or when it can't read the release.

### What the updater can do

Its Role covers only this namespace and what `helm upgrade` and `helm rollback` of PerchTail's release change ([updater.md](updater.md#the-updaters-role)): Helm's release Secrets and every Secret of the namespace with them, PerchTail's Deployment (by name for reading, changing and deleting), Services, claims, Ingresses and NetworkPolicies of the namespace (the chart's among them), and read access to ReplicaSets and pods. No `pods/exec`, no `pods/log`, no creating pods directly and no Jobs, but it can create Deployments, so pods with any pod spec ([what the Role allows in practice](updater.md#the-updaters-role)). Whoever controls the updater or its token can read every Secret of the namespace, `CREDENTIAL_ENCRYPTION_KEY` and the database's URL among them, and change PerchTail's Deployment, so run any image with PerchTail's volume: in practice, PerchTail and its data, within the namespace ([if the updater is compromised](updater.md#what-a-compromised-updater-can-do)). So:

- put PerchTail and its updater in a namespace of their own, and label it for the `restricted` Pod Security Standard (`pod-security.kubernetes.io/enforce: restricted`): both charts' pods meet it;
- keep the token's Secret to the two of them, and publish no Ingress for the updater;
- pin the updater's image by digest (`image.digest`) once you have checked it ([verifying-releases.md](verifying-releases.md#the-updaters-chart-and-image-on-kubernetes)).

### Upgrading the updater

The updater never upgrades itself, and an upgrade of PerchTail never touches it. Upgrade it by hand, with its own chart at the new version and the same values:

```bash
helm upgrade perchtail-updater oci://ghcr.io/quaresma870/charts/perchtail-updater --version <version> -n perchtail --reset-then-reuse-values
```

Do it after an upgrade of PerchTail that asks for it: **Upgrade now** shows "Updater out of date" and refuses while the updater is older than the oldest this PerchTail works with. Don't do it during an attempt.

## Uninstalling

```bash
helm uninstall perchtail -n perchtail
```

The data volume is kept (`helm.sh/resource-policy: keep`), and so is a key Secret made from `credentialEncryptionKey.value`; a Secret you created is yours. Delete the claim (`kubectl -n perchtail delete pvc perchtail-data`) only when the data is no longer needed.

## PostgreSQL

SQLite in the volume is the default (Docker Compose with PostgreSQL: [configuration.md](configuration.md#docker-compose-with-postgresql)). Prepare the database as in [configuration.md](configuration.md#postgresql) (PostgreSQL 18+, UTF8, verified TLS), put the URL in a Secret and name it in `database.existingSecret`; the chart sets `DATABASE_URL` from it, so the password is never in your values:

```bash
kubectl -n perchtail create secret generic perchtail-database \
  --from-literal=database-url='postgresql://perchtail:<password>@db.example.com:5432/perchtail?sslmode=verify-full&sslrootcert=<the CA certificate file>'
```

```yaml
database:
  existingSecret: perchtail-database
```

Mount the CA certificate that `sslrootcert` names from a Secret (or ConfigMap):

```sh
kubectl -n perchtail create secret generic perchtail-pg-ca --from-file=ca.crt=<the CA certificate file>
```

```yaml
extraVolumes:
  - name: pg-ca
    secret:
      secretName: perchtail-pg-ca
extraVolumeMounts:
  - name: pg-ca
    mountPath: /etc/perchtail/pg-ca
    readOnly: true
```

and end the URL with `?sslmode=verify-full&sslrootcert=/etc/perchtail/pg-ca/ca.crt`. Without a verified certificate PerchTail refuses to start, even for a PostgreSQL in the cluster, unless `DATABASE_REQUIRE_VERIFIED_TLS=false` (in `env`) makes it a warning. These two values can also mount a file for `DATABASE_URL_FILE`.

The volume is still needed (salt, SSH host keys, audit chain marker, instance lock, logs), and `python -m app.backup` works as above; also back up PostgreSQL with its own tools ([backup-and-restore.md](backup-and-restore.md#postgresql)).

