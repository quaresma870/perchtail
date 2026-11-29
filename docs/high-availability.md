# High availability & horizontal scaling

**PerchTail runs as one process per `DATA_DIR`**, with its background jobs and part of its state in that process ([What lives in the process](#what-lives-in-the-process)), so it can't run as several replicas.

<!-- private -->
Its database is SQLite (with an FTS5 trigram table for the file-name index), and its twelve background jobs run inside the process. None of that is safe to run as several replicas at once. This page describes what works today, and why the usual ways of adding replicas don't, organized by how much traffic-splitting you want.
<!-- /private -->

**One instance per `DATA_DIR`, enforced.** A second instance on the same `DATA_DIR` refuses to start with `startup.instance_lock_held` (naming the running one's host, PID, version and start time); this can't be turned off. The lock (`DATA_DIR/.perchtail.lock`) dies with its process, so a crash never leaves it stale. Alembic commands run in online mode (`upgrade`, `downgrade`, `stamp`, `current`) are refused while the app runs: stop it first. Keep `DATA_DIR` on a local disk.

<!-- private -->
The lock is an exclusive lock from the operating system, taken on startup before `alembic upgrade` migrates and before the database is opened; a crash or `kill -9` never leaves a stale lock, however the process ends. The same lock covers every Alembic command run in online mode, so while the app is running any of them is refused on purpose. Locks on a network share may not reach other machines.
<!-- /private -->

## What lives in the process

**Background jobs** (ids as in `/monitoring/health`, see [monitoring.md](monitoring.md)):

| Job | Runs |
|---|---|
| `scratch_idle_sweep`, `scratch_size_guard` | every `SCRATCH_SWEEP_INTERVAL_SECONDS` (60) |
| `alert_pass` | every 15 s; a pass once the Settings → Alerts interval has passed |
| `name_index_sweep`, `source_checks` | every minute, on the sources that are due |
| `agent_upgrades` | every minute; ends timed-out upgrades, runs automatic ones in the window |
| `temporary_access_expiry` | every minute; deletes ended temporary grants (`access.expired`) |
| `backup` | every 5 min; backs up once the Settings → Backups and updates interval has passed (24 h on a new install; 0 = off) |
| `wal_checkpoint`, `session_purge`, `update_check` | every hour |
| `database_lock_check` | every minute, PostgreSQL only; checks the one-instance lock, retakes it if its connection was lost |
| `audit_purge` | every `AUDIT_PURGE_INTERVAL_SECONDS` (a day) |
| `audit_integrity_check` | every `AUDIT_INTEGRITY_CHECK_INTERVAL_DAYS` (a day) |

`audit_purge`, `session_purge`, `update_check` and `audit_integrity_check` run 30 s after a restart if their interval has passed since their last success.

<!-- private -->
In the original table, `name_index_sweep` "lists the sources that are due" and `source_checks` "checks the sources that are due"; `temporary_access_expiry` audits each deleted grant as `access.expired`. Each job's last run is stored in the database.
<!-- /private -->

**In memory only** (lost on restart, not shared): push-agent connections; connector-limit slots and refused counts; login throttling and lockouts (a restart clears them) and the other rate limits (SSO starts, password recovery, webhook tests, test emails); failed sign-ins not yet audited; which scratch files are open; queued index passes and source checks; the IdP discovery document (10 minutes); and a few health flags in `/monitoring/health`. Everything else is in the database.

<!-- private -->
Detail of the in-memory list:

- the push agents' WebSocket connections: a command for an agent can only go through the process it's connected to;
- the connector limits (Settings → Explorer and limits → Limits): the slots in use per source and per user, and the count of refused requests in `/monitoring/health`;
- login throttling: failed sign-ins and lockouts per username and per client address; and the other rate limits: SSO sign-in starts, password-recovery requests and token checks, webhook tests and test emails;
- the counting of repeated failed sign-ins before they're written to the audit log;
- which files in the scratch cache are open (the files themselves are on local disk under `SCRATCH_DIR`, and are cleared at startup);
- the file-name index passes and source checks queued or running;
- the health flags: the result of the last live alert pass (`alerts` in `/monitoring/health`), the time of the last failed scheduled backup, whether the log size limit deleted logs early (`logs.size_limit_deleted_early`), whether a forwarded header came from a proxy outside `TRUSTED_PROXIES` (`trusted_proxies_suspect`), and an agent connection that replaced another one (the warning on the source's page).

In the database: sources, rules, users, roles, sessions, settings, the file-name index, alert positions and pending webhook calls, the audit log, agent upgrade history and job records.
<!-- /private -->

All options below work behind nginx ([README](../README.md#deployment-reverse-proxy-nginx--tls)) and on any Kubernetes; what differs is which load balancing is safe.

<!-- private -->
The README has the base TLS config. What changes between them is what kind of load balancing is actually safe to put in front of PerchTail, not whether Kubernetes itself is involved (k3s or any other distribution).
<!-- /private -->

## At a glance

| Solution | Load balancing | Needs | Effort |
| --- | --- | --- | --- |
| 0 — Single replica, self-healing | None (one pod) | Nothing | None — works today |
| 1 — Active-passive (warm standby) | Failover only | Replication and promotion you build yourself | Small–medium, outside PerchTail |
| 2 — Sticky-session active-active | Session affinity | Nothing, but unsafe (below) | Low, but don't stop here |
| 3 — True active-active | Round-robin | Not possible today | Large changes in PerchTail |

<!-- private -->
Original cells: 0 — "None (one pod; a proxy just routes to it)", "Nothing in the app". 1 — "Failover only, never simultaneous", "Not built in: continuous DB replication (e.g. Litestream) and a promotion mechanism you set up and test yourself". 2 — "Client/session affinity", "Nothing in the app, but doesn't fix the real problem". 3 — "Standard round-robin / least-connections", "Not possible today: needs a shared database instead of SQLite, the in-memory state shared, and the scheduler in a process of its own".
<!-- /private -->

## Solution 0 (works today): single replica, orchestrator-level self-healing

One pod, restarted by Kubernetes on a crash or a failed `/healthz` probe. A restart or rollout still leaves a short gap, but nobody has to restart it by hand. This is the recommended default.

<!-- private -->
This is not high availability in the "no downtime" sense, but it removes the "someone has to notice and manually restart it" failure mode, which is most of the practical benefit smaller deployments actually need. Load balancing here is trivial: a Kubernetes `Service` + `Ingress` route to whichever single pod is `Ready`. No stickiness, no distribution logic — there's only ever one backend. Nothing here requires an application change; it suits most self-hosted deployments, including a product organization running PerchTail as an internal tool.
<!-- /private -->

Install it with the Helm chart ([kubernetes.md](kubernetes.md)); its probes run inside the pod and need neither the monitoring token nor `PROBE_ALLOWED_NETWORKS`. The hand-written manifest below only shows the shape, probing from the node.

<!-- private -->
The chart lives in `charts/perchtail/` and runs exactly this. The manifest uses `httpGet` probes from the node instead.
<!-- /private -->

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: perchtail-data
spec:
  accessModes: ["ReadWriteOnce"] # stops a second pod mounting the database
  resources:
    requests:
      storage: 10Gi
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: perchtail
spec:
  replicas: 1
  # Recreate: RollingUpdate would hang on the ReadWriteOnce volume.
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app: perchtail
  template:
    metadata:
      labels:
        app: perchtail
    spec:
      terminationGracePeriodSeconds: 30 # above SHUTDOWN_TIMEOUT_SECONDS (20)
      containers:
        - name: perchtail
          image: ghcr.io/quaresma870/perchtail:latest # pin a real tag in production
          ports:
            - containerPort: 8000
          envFrom:
            - secretRef:
                name: perchtail-env # CREDENTIAL_ENCRYPTION_KEY, PUBLIC_BASE_URL, etc.
          env:
            # Probes come from the nodes: allow only their addresses
            # (docs/monitoring.md), or send the token in httpHeaders. A range
            # that also holds the ingress controller or another proxy opens
            # the probes to everyone behind it.
            - name: PROBE_ALLOWED_NETWORKS
              value: "10.0.1.0/24" # your nodes' addresses, nothing wider
          volumeMounts:
            - name: data
              mountPath: /data
          livenessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 15
          # /readyz fails on a locked database: out of the Service, not restarted.
          readinessProbe:
            httpGet:
              path: /readyz
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 5
      volumes:
        - name: data
          persistentVolumeClaim:
            claimName: perchtail-data
---
apiVersion: v1
kind: Service
metadata:
  name: perchtail
spec:
  selector:
    app: perchtail
  ports:
    - port: 8000
      targetPort: 8000
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: perchtail
  annotations:
    # Long-lived agent WebSockets; omit without push agents.
    nginx.ingress.kubernetes.io/proxy-read-timeout: "3600"
    cert-manager.io/cluster-issuer: letsencrypt # if using cert-manager for TLS
spec:
  # k3s ships Traefik: install it with --disable=traefik and add
  # ingress-nginx, or run plain nginx in front instead of an Ingress.
  ingressClassName: nginx
  tls:
    - hosts: ["perchtail.example.com"]
      secretName: perchtail-tls
  rules:
    - host: perchtail.example.com
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: perchtail
                port:
                  number: 8000
```

<!-- private -->
Full original comments of the manifest above (only the comments differ):

- `accessModes`: "sufficient, and a deliberate safety rail: this alone stops a second pod from ever mounting the same SQLite file".
- `strategy`: "Recreate, not the default RollingUpdate -- RollingUpdate would try to bring up a second pod before tearing down the first, which a ReadWriteOnce PVC blocks anyway (the new pod just hangs in ContainerCreating), turning a clean rollout into a stuck one. Recreate tears the old pod down first, trading a few seconds of downtime per deploy for a rollout that actually completes."
- `env`: "The kubelet probes from the node's address, not loopback: let the nodes' addresses call /healthz and /readyz without the monitoring token (docs/monitoring.md, "Who may call them")."
- `readinessProbe`: "/readyz: a database write works, DATA_DIR is writable and the scheduler runs. /healthz stays the liveness probe, so a locked database takes the pod out of the Service without restarting it."
- Ingress annotation: "Agent-protocol WebSocket connections (wss://.../agent/connect) are long-lived and often idle -- raise this well past ingress-nginx's default, same reasoning as the plain-nginx proxy_read_timeout in the README's reverse-proxy section. Omit this annotation entirely if you don't use the Agent protocol."
- `ingressClassName`: "both work identically from PerchTail's side."
<!-- /private -->

**Stop grace period.** On shutdown, running jobs get up to `SHUTDOWN_TIMEOUT_SECONDS` (20) to finish. The orchestrator must wait longer: `docker-compose.yml` sets `stop_grace_period: 30s` (Docker's default is 10 s), Kubernetes `terminationGracePeriodSeconds: 30`. Raise both with it.

<!-- private -->
PerchTail stops starting background jobs; the running ones are an audit purge, an alert pass, a file-name index pass, source checks or a scheduled backup. If the orchestrator kills sooner, a rollout cuts that work off mid-run. Kubernetes' default is 30 seconds, set explicitly in the manifest and in the Helm chart.
<!-- /private -->

## Solution 1: active-passive (warm standby)

**Failover only: the standby never serves at the same time as the primary.**

- **1a**: Solution 0 with tighter probe intervals, relying on a quick reschedule.
- **1b**: replicate the SQLite file continuously (e.g. [Litestream](https://litestream.io/)) and keep a standby pod at 0 replicas until promotion; a running standby would run every job (source checks, alert webhooks) from stale data. On failure, restore the latest snapshot into it and switch traffic, by hand or with your own tooling. PerchTail has no built-in replication: build and test it yourself. The tool must cope with the hourly WAL checkpoint and truncation (`wal_checkpoint`). The standby needs its own `DATA_DIR`, the same `CREDENTIAL_ENCRYPTION_KEY`, and copies of the credential salt and SSH `known_hosts`, which aren't in the database file.

<!-- private -->
The flavors are in increasing order of how much downtime a failure costs. 1a is faster failover with no new infrastructure: really Solution 0 tuned, not a new architecture. 1b is a real warm standby with data continuity, the replica held at 0, not merely kept out of `Ready`. It meaningfully shortens recovery compared to "wait for a fresh pod to reschedule against an empty PVC", but promotion isn't instant or fully automatic without extra tooling (a controller watching primary health and re-pointing the `Service` selector, or a manual runbook step): it trades some downtime for real data continuity, not zero downtime. The salt and `known_hosts` live in `DATA_DIR` next to the database. Neither flavor needs another database, a scheduler redesign or shared in-memory state: the standby is never live with the primary, so none of Solution 3's problems apply.
<!-- /private -->

## Solution 2: sticky-session active-active (partial — don't stop here)

Session affinity (IP hash or cookie) keeps a browser on one pod, which avoids some per-process state problems, but **does nothing for SQLite's single writer**: two pods writing logins, rule edits and audit entries at once is unsafe. Don't use it.

<!-- private -->
Load balancing type: client/session affinity, sticky routing at the nginx/Ingress layer, the thing people usually reach for first when told "add a load balancer", named explicitly so it's clear why it isn't a solution on its own. The state problems it avoids are agent connections and the scratch cache (Solution 3). Two different users' browsers, pinned to two different pods, can both attempt writes (a login, a rule edit, a source change, an audit-log entry) against two independent SQLite file handles at the same time — exactly the failure mode multi-writer SQLite doesn't handle safely. Sticky sessions alone don't make several instances safe.
<!-- /private -->

## Solution 3: true active-active horizontal scaling

Round-robin across replicas would need changes in PerchTail, not configuration:

1. **SQLite** allows one writer on a local disk (file-name search uses an FTS5 trigram table, or `pg_trgm` on PostgreSQL).
2. **Login throttling** is per process, so spreading attempts across replicas gives an attacker more tries.
3. **Every replica runs every job**, uncoordinated, on the same data.
4. **Agent connections, scratch and connector limits** are per process: pod B can't reach an agent connected to pod A, and an open and its download may land on different pods.

<!-- private -->
Load balancing type: standard round-robin / least-connections — no stickiness required for anything backed by shared state. Code: `app/name_index_store.py` (index search), `app/login_throttle.py` (throttling, in process memory), `app/agent_registry.py` (agent WebSocket connections in memory). The twelve jobs in "What lives in the process" run in each process, so `replicas: N` means N uncoordinated copies of each job. The scratch cache is local disk per pod.
<!-- /private -->

## Recommendation

Use **Solution 0**. Consider Solution 1 only if you need faster recovery than a reschedule, and test the failover. PerchTail doesn't support more than one active instance (Solutions 2 and 3).

<!-- private -->
Solution 0 needs no change and is fully described above and in the README's reverse-proxy section.
<!-- /private -->
