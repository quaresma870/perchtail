# Monitoring PerchTail

PerchTail has four health endpoints:

| Endpoint | Auth | Consumer | What it's for |
|---|---|---|---|
| `GET /healthz` | loopback, an allowed network, or bearer token | Docker healthcheck, liveness probe | Is the process up and answering HTTP? Always `{"status": "ok"}`. |
| `GET /readyz` | loopback, an allowed network, or bearer token | Readiness probe, load balancer | Can this instance take traffic? Database write, `DATA_DIR` writable, scheduler running, and on PostgreSQL the database lock not lost to another instance. |
| `GET /monitoring/health` | bearer token, and an allowed network if set | Zabbix and other JSON pollers | The full operational report, worth polling and alerting on. |
| `GET /metrics` | bearer token, and an allowed network if set | Prometheus | The same report in the Prometheus text format. |

Use `/healthz` for liveness and `/readyz` for readiness, so a locked database or a full disk takes the instance out of rotation instead of restarting the container in a loop. The Dockerfile's `HEALTHCHECK` uses `/healthz`; the Helm chart uses both ([kubernetes.md](kubernetes.md)).
<!-- private -->
`/healthz` is fast and touches nothing else.
<!-- /private -->

## Who may call them

None of the four answers the world. The bearer token is the monitoring token from Settings → Monitoring, sent as `Authorization: Bearer <token>`.

- **The probes** (`/healthz`, `/readyz`) answer a loopback caller whose request carries no proxy header (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`), such as the Docker `HEALTHCHECK` inside the container. Anyone else needs the token, or an address in `PROBE_ALLOWED_NETWORKS` (comma-separated addresses or CIDR blocks, empty by default) for a load balancer or kubelet that can't send a header. A refused probe gets a bare `401`.
- **`/monitoring/health` and `/metrics`** always need the token. When `MONITORING_ALLOWED_NETWORKS` is set, the caller must also be in it; a valid token from elsewhere gets `403`.
- **The caller's address** is the TCP peer, or, when the peer is in `TRUSTED_PROXIES` (loopback only by default), the first untrusted address in `X-Forwarded-For` read from the right. Behind a reverse proxy on another machine or container, set `TRUSTED_PROXIES` to the proxy's address; never a range that holds clients. The audit log records the same address ([audit-events.md](audit-events.md#client-address)).
- **A reverse proxy on the same host** must send `X-Forwarded-For` (nginx: `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`), or everyone behind it passes the probes as a local caller.
- **Allowed networks hold the callers:** don't list a range that includes a load balancer, ingress controller or proxy forwarding outside traffic.
- A malformed entry in either list stops PerchTail at startup, naming the entry.
<!-- private -->
A request from a reverse proxy on the same host carries the proxy headers, so it isn't treated as local. The refused probe's `401` says nothing about the instance's health. Reading `X-Forwarded-For` from the right, skipping trusted proxies, means a client can't pick its own address; `TRUSTED_PROXIES` lets the allowed networks see the real caller. A proxy that sends no forwarding header connects from loopback like the Docker healthcheck. An allowed network that holds a forwarding proxy lets everyone behind it pass too.
<!-- /private -->

## GET /readyz

Answers `200 {"status": "ready"}`, or `503 {"status": "not_ready", "failed": [...]}` naming the failed checks:

- `database`: an insert rolled back at once; it gives up after 2 seconds, so a locked database, a read-only database or a PostgreSQL standby fails fast.
- `data_dir`: a temporary file written and removed in `DATA_DIR`; a full disk or read-only mount fails it.
- `scheduler`: the background job scheduler runs.
- `database_lock`: PostgreSQL only, listed only once it has failed: another instance took the database's one-instance lock after this one lost its connection (`database.instance_lock_lost`). It stays failed, with this instance's scheduled jobs paused, until this instance is restarted.

It returns nothing else. It needs the same authorization as `/healthz` ([Who may call them](#who-may-call-them)): an orchestrator that can't send the token belongs in `PROBE_ALLOWED_NETWORKS`.
<!-- private -->
The `database` insert goes into a small table, so on SQLite it needs the write lock and leaves nothing behind; it waits at most 2 seconds for the lock instead of the normal 30. On PostgreSQL the insert waits at most 2 seconds for a lock and runs at most 2 seconds (`lock_timeout` and `statement_timeout`, for its own transaction only), so a locked table fails as fast.
<!-- /private -->

## Generating a monitoring token

`/monitoring/health` and `/metrics` use their own credential, separate from user sessions. As a super admin (or a role with `manage_system_settings`), go to **Settings → Monitoring** and click **Generate token**.

The token is shown once; only its SHA-256 hash is stored. Copy it somewhere safe; if you lose it, **Regenerate token**, which invalidates the previous one.
<!-- private -->
A monitoring system can't do an interactive login, hence the separate credential. Storing only the hash follows the same pattern as the push-agent token.
<!-- /private -->

```bash
curl -H "Authorization: Bearer <token>" https://your-perchtail-host/monitoring/health
```

- Missing or malformed header → `401`
- Wrong token → `401`
- No token has ever been generated for this deployment → `503`
- No database connection free within 10 seconds → `503` with the error code `database_busy` and `Retry-After`, on `/metrics` too: the connection pool is full, not the database down (that one is `"reachable": false` in the report)

## Response shape

```json
{
  "status": "ok",
  "version": "0.7.0",
  "uptime_seconds": 7704.2,
  "instance": { "hostname": "perchtail-7d9c", "pid": 1 },
  "database": { "reachable": true, "latency_ms": 0.35, "size_bytes": 52428800, "wal_bytes": 4120032 },
  "scratch": { "used_bytes": 0, "max_bytes": 5368709120, "used_fraction": 0.0, "min_free_bytes": 5254463078 },
  "limits": {
    "global_in_use": 3,
    "global_max": 16,
    "per_source_max": 4,
    "busiest_source_in_use": 2,
    "sources_in_use": { "4": 2, "9": 1 },
    "per_user_transfers_max": 2,
    "transfers_in_use": 1,
    "busiest_user_transfers": 1,
    "rejected": { "global": 0, "source": 4, "user": 1 }
  },
  "disks": {
    "data": { "free_bytes": 41234567168, "total_bytes": 105089261568, "free_fraction": 0.39 },
    "scratch": { "free_bytes": 41234567168, "total_bytes": 105089261568, "free_fraction": 0.39 },
    "logs": { "free_bytes": 41234567168, "total_bytes": 105089261568, "free_fraction": 0.39 }
  },
  "sources_by_protocol": { "ssh": 2, "smb": 1, "winrm": 0, "local": 1, "agent": 3 },
  "agent": { "configured": 3, "connected": 2 },
  "name_index": {
    "enabled": true,
    "sources": 7,
    "never_indexed": 0,
    "oldest_indexed_at": "2026-11-08T17:02:11.512301",
    "oldest_age_seconds": 512.4,
    "sources_with_message": 1
  },
  "source_checks": { "failing": 1, "backing_off": 0 },
  "alerts": {
    "last_pass_at": "2026-11-08T17:10:00.123456",
    "last_pass_age_seconds": 12.3,
    "overdue": false,
    "files_waiting": 0,
    "pending_deliveries": 0,
    "failed_deliveries": 0
  },
  "scheduler": {
    "running": true,
    "failed_jobs": 0,
    "jobs": [
      {
        "id": "audit_purge",
        "name": "Audit log purge",
        "next_run_at": "2026-11-09T17:00:00+00:00",
        "last_started_at": "2026-11-08T17:00:00.001",
        "last_finished_at": "2026-11-08T17:00:00.214",
        "last_success_at": "2026-11-08T17:00:00.214",
        "last_success_age_seconds": 612.9,
        "last_ok": true,
        "last_error": null,
        "last_duration_ms": 213
      }
    ]
  },
  "audit_integrity": { "status": "ok", "last_checked_at": "2026-11-01T03:00:00.5", "broken_row_id": null },
  "logs": {
    "used_bytes": 734003200,
    "max_total_bytes": 2147483648,
    "retention_days": 30,
    "size_limit_deleted_early": false,
    "size_limit_deleted_files": 0,
    "size_limit_newest_deleted_day": null
  },
  "trusted_proxies_suspect": false
}
```

Timestamps are UTC without a time zone (`next_run_at` has one). Unknown fields are `null`.

## Fields

| Field | Meaning |
|---|---|
| `status` | `ok`, `degraded` or `error` ([When the status degrades](#when-the-status-degrades)). |
| `version`, `uptime_seconds` | Running version, seconds since this process started. |
| `instance.hostname`, `instance.pid` | Which process answered. |
| `database.reachable`, `database.latency_ms` | Result and duration of a `SELECT 1`. |
| `database.size_bytes`, `database.wal_bytes` | SQLite file and write-ahead log (`perchtail.db-wal`, 0 when none) sizes. On PostgreSQL, `size_bytes` is the database's size and `wal_bytes` is `null`. Both `null` when unreadable. |
| `scratch.used_bytes`, `scratch.max_bytes`, `scratch.used_fraction` | Disk use under `SCRATCH_DIR`, against `SCRATCH_MAX_GB`. |
| `scratch.min_free_bytes` | Free space kept on the scratch filesystem: the larger of `SCRATCH_MIN_FREE_GB` and `SCRATCH_MIN_FREE_PERCENT` of its size. Below it, or with scratch at `SCRATCH_MAX_GB`, new fetches get HTTP 507. |
| `limits.global_in_use`, `limits.global_max` | Requests talking to sources right now (listings, opens, Tail polls, downloads, folder ZIPs, archive listings), and the limit (Settings → Explorer and limits). |
| `limits.per_source_max`, `limits.busiest_source_in_use`, `limits.sources_in_use` | Per-source limit, the busiest source, slots in use per source id. |
| `limits.per_user_transfers_max`, `limits.transfers_in_use`, `limits.busiest_user_transfers` | Per-user limit on downloads and folder ZIPs, those in progress in all, the busiest user. |
| `limits.rejected` | Requests answered 503 (busy, with `Retry-After`) since start, by full limit: `global`, `source` or `user`. Steady growth means limits too low for the load, or something hammering the server. |
| `disks.data`, `disks.scratch`, `disks.logs` | Free and total bytes, and free share, of the filesystems of `DATA_DIR`, `SCRATCH_DIR` and `LOG_DIR` (`null` when unreadable). |
| `sources_by_protocol` | Enabled sources per protocol. |
| `agent.configured`, `agent.connected` | Enabled `agent` sources, connected push agents. |
| `name_index.enabled` | The file-name index is on (Settings → Source defaults). |
| `name_index.sources`, `name_index.never_indexed` | Enabled sources in the index, and those not listed yet. |
| `name_index.oldest_indexed_at`, `name_index.oldest_age_seconds` | The oldest last pass among them, whatever its outcome. Grows when the index can't keep up or a source's checks back off. |
| `name_index.sources_with_message` | Sources whose last pass failed or stopped short; the source page says why. |
| `source_checks.failing`, `source_checks.backing_off` | Enabled sources that couldn't be reached, and those whose background checks are paused after repeated failures. |
| `alerts.last_pass_at`, `alerts.last_pass_age_seconds` | The last live alert pass. |
| `alerts.overdue` | No pass finished in twice the Settings → Alerts interval plus 30 seconds. Always `false` while alerts are turned off (**Allow alerts**), as no pass runs then. |
| `alerts.files_waiting` | Files left for the next passes. |
| `alerts.pending_deliveries`, `alerts.failed_deliveries` | Webhook calls being retried with backoff (up to an hour), and those given up (each alert shows its own on the Alerts page). |
| `scheduler.running`, `scheduler.failed_jobs` | The scheduler runs; jobs whose last run failed. |
| `scheduler.jobs[]` | Each job: `id`, `name`, `next_run_at`, last start, finish and success, `last_success_age_seconds`, `last_ok`, `last_error` (URLs and credential-like values hidden), `last_duration_ms`; the record fields are `null` until the job has run once. |
| `audit_integrity.status` | Last audit hash-chain check: `ok`, `broken` (a row changed or deleted outside PerchTail), `race_breaks` (old breaks a super admin can record on the Audit Log page) or `unknown` (never checked). |
| `audit_integrity.last_checked_at`, `audit_integrity.broken_row_id` | When it was checked, and the first failing row. |
| `logs.used_bytes`, `logs.max_total_bytes`, `logs.retention_days` | Own logs under `LOG_DIR`, against `LOG_MAX_TOTAL_MB` and `LOG_RETENTION_DAYS`. |
| `logs.size_limit_deleted_early`, `logs.size_limit_deleted_files`, `logs.size_limit_newest_deleted_day` | `true` once `LOG_MAX_TOTAL_MB` deleted archives `LOG_RETENTION_DAYS` would have kept, so you have less history than configured, usually because `LOG_LEVEL=DEBUG` was left on or `LOG_QUIET_THIRD_PARTY` turned off. Lower `LOG_LEVEL`, keep `LOG_QUIET_THIRD_PARTY=true` (default), or give logs more space. |
| `trusted_proxies_suspect` | `true` once, since this process started, a request carried `X-Forwarded-For` or `Forwarded` from a peer outside `TRUSTED_PROXIES` (logged as `client_address.untrusted_forwarded_header`). Usually a reverse proxy missing from `TRUSTED_PROXIES`, so all clients share its sign-in lockout ([troubleshooting.md](troubleshooting.md)). Add it and restart. Doesn't change `status`. |

Background jobs: `scratch_idle_sweep`, `scratch_size_guard`, `alert_pass`, `name_index_sweep`, `source_checks`, `agent_upgrades`, `temporary_access_expiry`, `audit_purge`, `session_purge`, `update_check`, `audit_integrity_check`, `wal_checkpoint`, `database_lock_check` (PostgreSQL only) and `backup` ([backup-and-restore.md](backup-and-restore.md); idle while its interval is 0). After a failed scheduled backup, `backup` tries again once an hour has passed (or the interval, if shorter), or straight away after a restart.
<!-- private -->
Field details: `instance` helps a setup with more than one process. On PostgreSQL `size_bytes` comes from `pg_database_size`, and `wal_bytes` is `null` because the write-ahead log belongs to the whole server, not to PerchTail's database; both are `null` when the database can't be reached. The SQLite WAL is checkpointed and cut back every hour and limited to 64 MiB after each checkpoint. On one disk the three `disks` entries are the same. `name_index.sources` leaves out sources excluded on their page; `never_indexed` counts sources not listed yet; the index skips a backing-off source meanwhile; a message means, for example, a folder that couldn't be listed or one too deep. `source_checks.failing` counts the last check or operation. `alerts.files_waiting`: each source gets at most 20 files and 15 seconds per alert per pass. `alerts.failed_deliveries` counts across all alerts; each alert shows its count and last error. `last_error` holds the type and message. `race_breaks` are breaks left by the 0.5.x race. With every client at the proxy's address, they share the per-address sign-in lockout; the log line carries the peer's address.

Jobs: `database_lock_check` runs every minute, checks the one-instance lock in the database and takes it again if its connection was lost. `backup` is the scheduled backup.
<!-- /private -->

## When the status degrades

- `error`: the database is unreachable.
- `degraded`, any of:
  - scratch at or above 90% of `SCRATCH_MAX_GB`;
  - the data, scratch or log filesystem under 5% free;
  - the scheduler isn't running, or a job has no next run time;
  - a job's last run failed (`scheduler.failed_jobs` above 0; clears when it works again);
  - the live alert pass is overdue;
  - the audit hash chain is `broken`;
  - an `agent` source is enabled but no agent is connected.
- `ok`: none of the above.

Reported but not affecting the status: failing or backing-off sources, file-name index age and messages, pending or given-up webhook calls, unrecorded race breaks and logs deleted early. Alert on those separately (the Zabbix template and the Prometheus rules below do).
<!-- private -->
They don't change the status because they're about the servers PerchTail reads rather than PerchTail itself, or need a threshold that depends on the setup.
<!-- /private -->

## Log events worth alerting on

PerchTail logs JSON lines to stdout and to `LOG_DIR` (see the README); the `event` field holds the name.

| Event | Level | What happened |
|---|---|---|
| `startup.credential_salt_missing` | critical | The credential salt file is missing while encrypted data exists; PerchTail refuses to start. Restore the salt from a backup. |
| `startup.credential_salt_regenerated` | critical | The salt was missing and `CREDENTIAL_SALT_ALLOW_REGENERATE` let PerchTail start with a new salt: everything encrypted with the old one is unreadable. |
| `startup.insecure_credential_encryption_key` | critical | `CREDENTIAL_ENCRYPTION_KEY` is still the default; PerchTail refuses to start. |
| `startup.weak_credential_encryption_key` | critical, warning with `CREDENTIAL_KEY_REFUSE_WEAK=false` | `CREDENTIAL_ENCRYPTION_KEY` is weaker than recommended ([configuration.md](configuration.md#keys-security-and-sessions)); PerchTail refuses to start unless `CREDENTIAL_KEY_REFUSE_WEAK=false`. |
| `startup.weak_credential_key_allowed` | warning | Started with a weak key because `CREDENTIAL_KEY_REFUSE_WEAK=false`: rotate the key and remove the setting. |
| `startup.instance_lock_held` | critical | Another PerchTail process uses the same `DATA_DIR` (or, with `lock` `database`, the same PostgreSQL database); startup or `alembic upgrade` refuses without touching the database. `holder_host`, `holder_pid`, `holder_version` and `holder_started_at` name it; with `lock` `database`, `holder_host` is its client address, `holder_pid` its server process, and there is no `holder_version`. |
| `database.instance_lock_reacquired` | warning | PostgreSQL: the connection holding the one-instance lock was lost and the lock was taken again on a new one. |
| `database.instance_lock_lost` | critical | PostgreSQL: another instance took the lock after this one lost its connection (`holder_*` describe it). `/readyz` fails with `database_lock` until restart. Stop one of the two. |
| `database.scheduled_jobs_paused` | critical | PostgreSQL: right after `database.instance_lock_lost`, this instance paused every scheduled job but `database_lock_check` (`jobs` lists them), so alerts, backups and purges don't run twice. They stay paused until restart. |
| `startup.database_version_unsupported` | critical | PostgreSQL older than 18 (`server_version_num`): startup and `alembic upgrade` refuse. |
| `startup.database_encoding_unsupported` | critical | The PostgreSQL database isn't UTF8 (`server_encoding`): startup and `alembic upgrade` refuse. Recreate it with `ENCODING 'UTF8'` ([configuration.md](configuration.md#postgresql)). |
| `startup.database_tls_not_verified` | critical, warning with `DATABASE_REQUIRE_VERIFIED_TLS=false` | The PostgreSQL database isn't on this host (`host`) and its certificate isn't verified (`sslmode`). Startup and `alembic upgrade` refuse unless `DATABASE_REQUIRE_VERIFIED_TLS=false`. Add `sslmode=verify-full` and `sslrootcert` to `DATABASE_URL`. |
| `startup.database_newer_than_app` | critical | A newer PerchTail migrated the database (`database_revision`, `app_version`): startup and `alembic upgrade` refuse. Run the newer version, or restore a backup from before the upgrade. |
| `audit_integrity.chain_broken` | error | The audit hash chain is broken: a row was changed or deleted outside PerchTail. |
| `audit_hash_chain.chain_reset` | error | At startup: the audit signatures were removed or the first entries deleted after the chain had started ([audit-events.md](audit-events.md#integrity)). |
| `audit_outbox.rejected` | error | At startup: an unknown event in the audit outbox was refused and recorded as `audit.outbox_rejected`. |
| `audit_integrity.race_breaks_unrecorded` | warning | Old race breaks wait to be recorded on the Audit Log page. |
| `job.failed` | error | A background job failed (`job_id`); also in `scheduler.jobs[]`. |
| `job.record_not_saved` | warning | A job's run couldn't be recorded (usually a locked or full database). |
| `alert.webhook_insecure` | warning | A webhook call went to an old `http://` URL (`alert_id`, never the URL). Give the alert an `https://` URL. |
| `alert.webhook_failed` | warning | A webhook call failed and will be retried. |
| `alert.webhook_given_up` | warning | A webhook call was given up after an hour of retries. |
| `alert.evaluate_failed` | error | An alert couldn't be evaluated in a pass. |
| `name_index.source_failed` | warning | A source's file-name index pass failed. |
| `source.status_changed` | warning | A source started failing (`status: failing`); info when it recovers. |
| `source.check.backing_off` | warning | A source failed its background check three times in a row and backs off. |
| `source.check.timed_out` | warning | A background check went past its deadline. |
| `scratch.size_guard_eviction` | warning | Scratch passed `SCRATCH_MAX_GB` and files were evicted. |
| `scratch.full`, `scratch.disk_low` | warning | A fetch was refused (507): scratch at `SCRATCH_MAX_GB` with open files, or its filesystem at its kept free space. |
| `request.validation_failed` | info | A request was refused as invalid (422): `method`, `path`, `user_id`, and `fields` (for example `body.password`), never the values. Many from one client can mean a broken script or API probing. |
| `limits.busy` | warning | A request got 503 because a limit in Settings → Explorer and limits was full (`scope`). |
| `database.pool_exhausted` | warning | A request got 503 `database_busy`: no database connection came free within 10 seconds (`method`, `path`, never the request's parameters or body). Connections are held only while requests work on the database, not while they wait for a source, a server thread or the client, so frequent ones mean more database work at once than `DATABASE_POOL_SIZE` plus `DATABASE_MAX_OVERFLOW` can carry. |
| `archive.zip_stream_failed` | warning | A folder ZIP failed mid-stream; the client got an incomplete download. |
| `archive.late_audit_failed` | error | The audit entries written once a download ended couldn't be saved (`action` says which). |
| `scratch.leftovers_not_cleared` | error | `SCRATCH_DIR` is a filesystem root or holds the database or logs, so it wasn't cleared at startup. Fix `SCRATCH_DIR`. |
| `shutdown.jobs_still_running` | warning | A stop didn't wait for a running job within `SHUTDOWN_TIMEOUT_SECONDS`. |
| `shutdown.pool_still_running` | warning | Same for the file-name index or source-check workers. |
| `db.wal_checkpoint` | warning when `busy` | The hourly WAL checkpoint couldn't finish because readers were busy; retried next hour. |
| `backup.create_failed` | error | A backup failed (`reason`: manual, scheduled or pre-upgrade); a scheduled one also fails the `backup` job. |
| `backup.restore` | info, warning when `result` is `refused`, error when `failed` | A restore succeeded (`file`, `previous`), was refused and changed nothing (`error`), or failed once started (`error`; `undone` says whether the database and `DATA_DIR` were put back). |
| `backup.restore_undo_failed` | error | A failed restore couldn't put a step back (`error` names the file); check `DATA_DIR` and the `before-restore` copy by hand before starting PerchTail. |
| `readyz.database_not_writable`, `readyz.data_dir_not_writable` | warning | A readiness check failed. |
| `update_check.failed` | warning | The update check couldn't reach GitHub. |
| `sso.login.discovery_failed`, `sso.login.insecure_idp_url`, `sso.login.issuer_mismatch`, `sso.callback.no_access_role_missing` | error | SSO sign-in can't work: provider unreachable or on a refused address, issuer or endpoint not `https://`, discovery names another issuer, or the no-access role is missing. |
| `client_address.untrusted_forwarded_header` | warning | First request since startup with `X-Forwarded-For` or `Forwarded` from a peer outside `TRUSTED_PROXIES` (`peer`); sets `trusted_proxies_suspect`. |
| `agent.redaction_fallback` | warning | A push agent that can't redact itself serves a redacted source, so the server redacts. Once per connection. Content requests to agents older than 0.7 are refused instead (`agent_update_required`); upgrade them. |
<!-- private -->
Event details: `startup.instance_lock_held`: only one instance may run per `DATA_DIR`; the operating system releases the lock when the holder ends, however it ends. With `lock` `database`, another instance holds the advisory lock in the database even with another `DATA_DIR`, and the `holder_*` fields describe its connection. `database.instance_lock_reacquired`: the loss can be a server restart, a failover or a cut idle connection, and the `database_lock_check` job takes the lock again. `database.instance_lock_lost`: `holder_host`, `holder_pid` and `holder_started_at` describe the other connection. `startup.database_version_unsupported` refuses without touching the database. `startup.database_tls_not_verified` with `DATABASE_REQUIRE_VERIFIED_TLS=false` lets startup go on with this warning. `startup.database_newer_than_app`: the database is at a migration this version doesn't know. `audit_hash_chain.chain_reset` is detected because `DATA_DIR/.audit-chain-started` says the chain had started. `audit_outbox.rejected`: the event isn't one PerchTail's migrations write. `audit_integrity.race_breaks_unrecorded`: breaks from the 0.5.x race. `alert.webhook_insecure`: the URL was saved before `https://` was required. `scratch.full` means scratch was at `SCRATCH_MAX_GB` with files people have open. `request.validation_failed` carries `user_id` when signed in, and `fields` says where each problem was. `archive.late_audit_failed` covers what a folder ZIP left out, or where a redacted download refused UTF-32 content. `scratch.leftovers_not_cleared`: leftovers weren't cleared. `backup.restore`: `previous` names where the data before it went; `error` is the kind of error once started; `undone` is `false` when `backup.restore_undo_failed` says what wasn't put back. `backup.restore_undo_failed`: the restore had moved `DATA_DIR` aside. `agent.redaction_fallback`: the agent announces `links/1` but not `redaction/1`; an agent older than 0.7 announces neither and isn't logged here: its content requests are refused.
<!-- /private -->

## Zabbix

Two templates ship with PerchTail, one per Zabbix LTS release:

- [docs/examples/zabbix/perchtail_zabbix_7.0.yaml](examples/zabbix/perchtail_zabbix_7.0.yaml) for Zabbix 7.0 LTS
- [docs/examples/zabbix/perchtail_zabbix_8.0.yaml](examples/zabbix/perchtail_zabbix_8.0.yaml) for Zabbix 8.0 LTS

Both define the template "PerchTail by HTTP" (group Templates/Applications): one HTTP agent item reading `{$PERCHTAIL.URL}/monitoring/health` with `Authorization: Bearer {$PERCHTAIL.TOKEN}`, dependent items for the report's sections, and discovery of `scheduler.jobs` with per-job items and a trigger on a failed run.

Triggers: status error or degraded, database unreachable, endpoint not answering for `{$PERCHTAIL.NODATA.TIMEOUT}` (also catches a wrong token), scheduler stopped, low free space per directory (two levels), scratch filling up, agents disconnected, alert pass overdue, webhook calls failing or given up, stale or failing file-name index, failing sources, audit chain broken, unrecorded race breaks, logs deleted early, a restart and a version change.
<!-- private -->
The dependent items use JSONPath preprocessing and cover the status, database, scratch, free disk per directory, agents, file-name index, failing and backing-off sources, live alerts, scheduler, failed jobs, audit integrity and logs. Low-level discovery creates, per job, its last result, time since its last success and last duration.
<!-- /private -->

| Macro | Default | Meaning |
|---|---|---|
| `{$PERCHTAIL.URL}` | `https://perchtail.example.com` | PerchTail's base URL, without a trailing slash. |
| `{$PERCHTAIL.TOKEN}` | (secret, empty) | The monitoring token. |
| `{$PERCHTAIL.INTERVAL}` | `1m` | How often the report is read. |
| `{$PERCHTAIL.NODATA.TIMEOUT}` | `5m` | No report for this long fires "Health endpoint is not answering". |
| `{$PERCHTAIL.DISK.PFREE.MIN.WARN}` / `.CRIT` | `15` / `5` | Free space, in %, for the warning and high triggers. |
| `{$PERCHTAIL.SCRATCH.PUSED.MAX.WARN}` | `85` | Scratch use, in %, for the warning. |
| `{$PERCHTAIL.NAME_INDEX.AGE.MAX}` | `3600` | Seconds the oldest file-name index pass may reach; keep it well above the index interval. |
| `{$PERCHTAIL.SOURCES.FAILING.MAX}` | `0` | Failing sources allowed before the trigger fires. |

### Importing into Zabbix 7.0

1. In PerchTail, generate a monitoring token (Settings → Monitoring).
2. In Zabbix, go to **Data collection → Templates**, click **Import**, choose `perchtail_zabbix_7.0.yaml` and import with the default rules.
3. Create or open a host for PerchTail (no interface is needed), and link the template "PerchTail by HTTP".
4. On the host's **Macros** tab, set `{$PERCHTAIL.URL}` and `{$PERCHTAIL.TOKEN}` (keep the type "Secret text"), and change any threshold you want.
5. After a minute, **Monitoring → Latest data** shows the items; the job items appear after the discovery has run once.

### Importing into Zabbix 8.0

Same steps with `perchtail_zabbix_8.0.yaml`. It shares the 7.0 template's UUIDs, so importing it after upgrading Zabbix updates the 7.0 template in place.
<!-- private -->
The steps: **Data collection → Templates → Import**, link "PerchTail by HTTP" to a host, set the two macros. The 8.0 file uses export version `8.0` and is otherwise the same as the 7.0 one. Neither uses the macros 8.0 removed (`{TRIGGER.KEY}`, `{STATUS}`, `{HOSTNAME}`, `{IPADDRESS}`, `{ACK.*}`, `{PROFILE.*}` and the like). The master item stays a text item in 8.0; 8.0's new JSON item type isn't needed, since dependent items read the fields.
<!-- /private -->

### Building items by hand

Make one HTTP agent item on `/monitoring/health` with the bearer header, and dependent items with JSONPath preprocessing (`$.status`, `$.database.reachable`, `$.disks.data.free_fraction`, ...; see [Fields](#fields)). Booleans arrive as `true`/`false` text and nullable fields as `null`; convert or discard them in preprocessing.

## Prometheus

`GET /metrics` serves the same report in the Prometheus text format (0.0.4), behind the same bearer token.
<!-- private -->
It is built from the same computation as `/monitoring/health`.
<!-- /private -->

| Metric | Labels | Meaning |
|---|---|---|
| `perchtail_build_info` | `version` | Always 1. |
| `perchtail_status` | | 0 ok, 1 degraded, 2 error. |
| `perchtail_uptime_seconds` | | Seconds since the process started. |
| `perchtail_database_reachable`, `perchtail_database_latency_seconds` | | The database check. |
| `perchtail_database_size_bytes`, `perchtail_database_wal_size_bytes` | | SQLite file and WAL sizes; on PostgreSQL the database's size, and no WAL series. |
| `perchtail_scratch_used_bytes`, `perchtail_scratch_max_bytes`, `perchtail_scratch_min_free_bytes` | | Scratch use and limit, and the free space kept on its filesystem. |
| `perchtail_connector_slots_in_use`, `perchtail_connector_slots_max`, `perchtail_connector_slots_per_source_max`, `perchtail_connector_slots_busiest_source` | | Requests talking to sources, against the limits. |
| `perchtail_transfers_in_use`, `perchtail_transfers_per_user_max` | | Downloads and folder ZIPs in progress, and the per-user limit. |
| `perchtail_limit_rejections_total` (counter) | `limit` (`global`, `source`, `user`) | Requests answered 503 because a limit was full. |
| `perchtail_log_used_bytes`, `perchtail_log_max_bytes`, `perchtail_log_size_limit_deleted_early` | | PerchTail's own logs. |
| `perchtail_disk_free_bytes`, `perchtail_disk_total_bytes` | `dir` (`data`, `scratch`, `logs`) | Filesystem space per directory. |
| `perchtail_sources_enabled` | `protocol` | Enabled sources. |
| `perchtail_agents_configured`, `perchtail_agents_connected` | | Push agents. |
| `perchtail_name_index_enabled`, `perchtail_name_index_sources`, `perchtail_name_index_never_indexed`, `perchtail_name_index_oldest_age_seconds`, `perchtail_name_index_sources_with_message` | | The file-name index. |
| `perchtail_sources_failing`, `perchtail_sources_backing_off` | | Source checks. |
| `perchtail_alert_pass_age_seconds`, `perchtail_alert_pass_overdue`, `perchtail_alert_files_waiting`, `perchtail_alert_deliveries_pending`, `perchtail_alert_deliveries_failed` | | Live alerts. |
| `perchtail_scheduler_running`, `perchtail_jobs_failed` | | The scheduler. |
| `perchtail_job_last_ok`, `perchtail_job_last_success_timestamp_seconds`, `perchtail_job_last_duration_seconds` | `job` | Each job's last run. |
| `perchtail_audit_integrity_ok`, `perchtail_audit_integrity_broken`, `perchtail_audit_integrity_last_check_timestamp_seconds` | | The audit hash-chain check. |

An unknown value (a job that never ran, an unreadable directory) is left out rather than reported as `NaN`.
<!-- private -->
The connector slots count listings, opens, Tail polls, downloads and ZIPs talking to sources.
<!-- /private -->

Scrape config, with the token in a file readable by Prometheus:

```yaml
scrape_configs:
  - job_name: perchtail
    scheme: https
    metrics_path: /metrics
    scrape_interval: 60s
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/perchtail_token
    static_configs:
      - targets: ["perchtail.example.com"]
```

Example alert rules:

```yaml
groups:
  - name: perchtail
    rules:
      - alert: PerchTailDown
        expr: up{job="perchtail"} == 0
        for: 5m
        labels: { severity: critical }
        annotations:
          summary: "PerchTail's /metrics doesn't answer (down, or a wrong token)"
      - alert: PerchTailError
        expr: perchtail_status == 2
        for: 2m
        labels: { severity: critical }
        annotations:
          summary: "PerchTail can't reach its database"
      - alert: PerchTailDegraded
        expr: perchtail_status == 1
        for: 10m
        labels: { severity: warning }
        annotations:
          summary: "PerchTail is degraded; see /monitoring/health"
      - alert: PerchTailJobFailed
        expr: perchtail_job_last_ok == 0
        for: 5m
        labels: { severity: warning }
        annotations:
          summary: "PerchTail job {{ $labels.job }} failed its last run"
      - alert: PerchTailDiskLow
        expr: perchtail_disk_free_bytes / perchtail_disk_total_bytes < 0.10
        for: 15m
        labels: { severity: warning }
        annotations:
          summary: "Less than 10% free on PerchTail's {{ $labels.dir }} filesystem"
      - alert: PerchTailAuditChainBroken
        expr: perchtail_audit_integrity_broken == 1
        labels: { severity: critical }
        annotations:
          summary: "PerchTail's audit log hash chain is broken"
      - alert: PerchTailAgentsDisconnected
        expr: perchtail_agents_connected < perchtail_agents_configured
        for: 10m
        labels: { severity: warning }
        annotations:
          summary: "Some PerchTail push agents are disconnected"
      - alert: PerchTailNameIndexStale
        expr: perchtail_name_index_oldest_age_seconds > 3600
        for: 15m
        labels: { severity: warning }
        annotations:
          summary: "PerchTail's file-name index hasn't listed a source for over an hour"
```

## A note on network exposure

Don't expose `/monitoring/health` or `/metrics` to the internet without something in front of them. The token is real auth; `MONITORING_ALLOWED_NETWORKS`, or allowing only the monitoring system at your reverse proxy (nginx `allow`/`deny`), is an extra layer, not a replacement. `/healthz` and `/readyz` answer only local callers, allowed networks and the token holder ([Who may call them](#who-may-call-them)).
