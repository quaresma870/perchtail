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

Restore the `pre-upgrade` backup ([upgrade.md](upgrade.md#rolling-back)): step 2, step 3 with the previous version's image, then `helm rollback perchtail -n perchtail` (or `helm upgrade` with the previous `--version` and your values), then step 4 if it isn't running.

## Upgrading

Back up first with `python -m app.backup` (on PostgreSQL, with PostgreSQL's own tools too, [PostgreSQL](#postgresql)), then upgrade with your values file to the new `<version>`:

```bash
kubectl -n perchtail exec deploy/perchtail -- python -m app.backup create --reason pre-upgrade
helm upgrade perchtail oci://ghcr.io/quaresma870/charts/perchtail --version <version> -n perchtail -f perchtail-values.yaml
```

From the asset or a checkout, use `./perchtail-<version>.tgz` or `charts/perchtail` instead. **Settings → Backups and updates** shows these steps once a new version is out ([upgrade.md](upgrade.md#the-updates-card)). Prefer your values file to `--reuse-values`, which ignores the new chart's defaults. The new pod runs the migrations and the new release's image unless `image.tag` or `image.digest` says otherwise.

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

