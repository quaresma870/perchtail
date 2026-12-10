# High availability

**PerchTail runs as one instance**: one process per `DATA_DIR`, and per database on PostgreSQL. Run it as a single replica that the orchestrator restarts when it fails.

## Today: one replica, restarted by the orchestrator

Run one container or one pod, and let Docker or Kubernetes restart it on a crash or a failed `/healthz` probe. A restart or an upgrade leaves a short gap, but nobody has to restart it by hand. On Kubernetes, the Helm chart runs it this way, with one replica, a `Recreate` rollout and its probes ([kubernetes.md](kubernetes.md)); with Docker Compose, `docker-compose.yml` restarts it unless you stop it ([monitoring.md](monitoring.md) has the probes).

A second instance on the same `DATA_DIR`, or on the same PostgreSQL database, refuses to start, so two copies never run on the same data by mistake. Keep `DATA_DIR` on a local disk.

**Stop grace period.** On shutdown, running background work gets up to `SHUTDOWN_TIMEOUT_SECONDS` (20) to finish. The orchestrator must wait longer: `docker-compose.yml` sets `stop_grace_period: 30s` (Docker's default is 10 s), and the Helm chart `terminationGracePeriodSeconds: 30`. Raise both with it.

## What a restart loses

Everything that matters is in the database and in `DATA_DIR`, so a restart keeps sources, rules, users, settings, sessions, the audit log and alert positions. What lives only in the running process starts again empty:

- push agents reconnect on their own;
- files open in the viewer are fetched again from the source when they are next opened or reloaded, and downloads in progress are cut short and must be started again;
- failed sign-in counts and temporary lockouts start from zero;
- background work that was running (a file-name index pass, source checks, an alert pass, a backup) runs again at its next turn.

People stay signed in; what they asked for during the gap fails and works again once the instance is back.

## Recovery with backup and restore

If the host or its disk is lost, start a new instance from a backup: the encrypted backup holds the database, the credential salt and the pinned SSH host keys, and restoring it needs the same `CREDENTIAL_ENCRYPTION_KEY` and `BACKUP_ENCRYPTION_KEY`. Keep copies of the backups and the keys off the host, and test a restore ([backup-and-restore.md](backup-and-restore.md)).

## Several replicas

Running several replicas of PerchTail at once, behind a load balancer or not, is not supported: the instance lock refuses a second one on the same data, and background work, push-agent connections, scratch and rate limits all belong to one process. To serve more people than one instance can, split people and sources over separate instances, each with its own data ([sizing.md](sizing.md)).
