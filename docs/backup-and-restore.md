# Backup and restore

How to back up PerchTail, check a backup, restore it, and what the keys protect. Settings such as `BACKUP_DIR`, `BACKUP_KEEP` and `BACKUP_ENCRYPTION_KEY` are in [configuration.md](configuration.md).

Three things can't be rebuilt: the database, the credential salt (`credential_salt`) and SSH `known_hosts`, all in `DATA_DIR` (`/data/db` in the Docker image), except the database on PostgreSQL ([configuration.md](configuration.md#postgresql)). The salt and `CREDENTIAL_ENCRYPTION_KEY` together decrypt every stored secret; each is useless without the other. Logs and scratch need no backup.

`python -m app.backup` makes one encrypted file while PerchTail runs, checks it and restores it, on SQLite and PostgreSQL. Run it as PerchTail's own user (it refuses root): `-u perchtail` in Docker, `systemd-run --uid=perchtail` with the service's environment file for an [install from source](install-from-source.md), as below.

## Making a backup

### By hand

With PerchTail running:

```bash
# Docker, in the folder with docker-compose.yml:
docker compose exec -u perchtail perchtail python -m app.backup create

# Install from source:
sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.backup create
```

The command prints the file it wrote: `BACKUP_DIR/perchtail-<version>-<UTC time>-<reason>.ptbackup`, readable by PerchTail's user only. `BACKUP_DIR` is `/data/backups` in the image, otherwise `backups` next to `DATA_DIR` (`/var/lib/perchtail/backups` with the install guide's paths). `python -m app.backup list` lists them, newest first, with time, size and reason (`manual`, `scheduled` or `pre-upgrade`).

PerchTail keeps the last `BACKUP_KEEP` (7) manual and scheduled backups and the last 3 pre-upgrade ones.

### On a schedule

**Settings → Backups and updates** → **Backups** → **Back up every**: 1 hour to a week, 0 for off. New installs: every 24 hours; installs upgraded from before 0.7.0 keep what they had (off unless set). The card lists the backups on the server. Backups are never downloadable from the web interface or API: copy them off the host yourself.

A failed scheduled backup logs `backup.create_failed` and fails the `backup` job in `/monitoring/health` ([monitoring.md](monitoring.md)); the next attempt waits an hour (or the interval, if shorter). The job stays failed until a scheduled backup succeeds or scheduled backups are turned off.

### Before an upgrade

Every upgrade procedure ([upgrade.md](upgrade.md), the README, the **Updates** card) starts with `--reason pre-upgrade` while the old version runs. These are kept apart, so scheduled backups never delete the one you need to roll back. Before 0.7.0 there is no such command: stop PerchTail and copy `DATA_DIR` (plus database and salt files outside it, for a source install).

## What a backup holds

The database, the salt and SSH `known_hosts`, with a manifest (format, engine `sqlite` or `postgresql`, PerchTail version and Alembic revision, UTC time, reason, each file's SHA-256). The database includes system settings and the hashes of the agent and monitoring tokens, which keep working after a restore.

You keep yourself:

- the keys: `CREDENTIAL_ENCRYPTION_KEY` and, if set, `BACKUP_ENCRYPTION_KEY`;
- the rest of the environment (`.env` or `/etc/perchtail/perchtail.env`: `PUBLIC_BASE_URL`, `LOCAL_SOURCE_ROOTS`, paths, limits);
- `docker-compose.yml` or the systemd unit, the reverse proxy and its TLS certificates;
- PerchTail's logs, and each push agent's environment file.

## The key

Backups are always encrypted (AES-256-GCM, 1 MiB blocks, HKDF-SHA256 with a random salt per file) with `BACKUP_ENCRYPTION_KEY` when set, otherwise `CREDENTIAL_ENCRYPTION_KEY`; the header says which. The key never enters the file or the logs. Any tampering, truncation or reordering fails the check.

`BACKUP_ENCRYPTION_KEY` gives backups their own key: keep it apart from the backups and from `CREDENTIAL_ENCRYPTION_KEY` (another vault entry, another person), so neither a copied backup nor a leaked credential key opens one. A restore needs both keys: the backup key to open the file, the credential key the secrets inside were encrypted with.

**After a key rotation** ([credential-key-rotation.md](credential-key-rotation.md)) older backups still need the old `CREDENTIAL_ENCRYPTION_KEY`: keep it as long as those backups, and make a new backup right away.

## What the keys and the salt protect

`CREDENTIAL_ENCRYPTION_KEY` and the salt (PBKDF2-HMAC-SHA256) give the key for source credentials, SSO settings, MFA secrets, notification channel URLs and recipients and the SMTP password, the audit chain's signing key, and the key alerts and Tail use to recognise a file's start. None can be recovered from the database, nor one from the other. Passwords, MFA backup codes, agent and monitoring tokens and sessions are hashes and don't depend on them.

| What is lost | What stops working | What still works |
|---|---|---|
| `CREDENTIAL_ENCRYPTION_KEY` | Sources with a stored credential (SSH, SMB, WinRM) until it's re-entered (**Settings → Sources**, or **Update credentials** on several). SSO until issuer, client ID and secret are re-entered (scopes and group claim reset). MFA users sign in only with a backup code. Notification channels until each webhook or Slack URL, or each email channel's recipients, is entered again (alerts re-read files from the top). Email until the SMTP password is re-entered. Older audit entries fail the integrity check. Backups without `BACKUP_ENCRYPTION_KEY` can't be opened. | Local accounts without MFA, roles, customers, folders, sources and rules, push-agent and local sources, system settings, audit log content. |
| The salt | The same as the key. PerchTail refuses to start while encrypted data exists (`startup.credential_salt_missing`), so you can put it back. | Backups: each holds the salt, and its encryption doesn't depend on it. Restore one, or take `credential_salt` from it. |
| `BACKUP_ENCRYPTION_KEY` | Backups made with it. | The running installation. Set a new key and back up at once. |
| SSH `known_hosts` | Pinning starts over: with `SSH_HOST_KEY_POLICY=tofu` keys are trusted again on next connection; with `strict`, SSH sources fail until keys are added. | Everything else. |

`CREDENTIAL_SALT_ALLOW_REGENERATE=true` starts PerchTail with a new salt when the old one is gone for good, with the first row's losses. Never start PerchTail with a guessed or different `CREDENTIAL_ENCRYPTION_KEY`: it starts, but audit entries written meanwhile are signed with the wrong key and later fail the integrity check.

## Checking a backup

```bash
# Docker:
docker compose exec -u perchtail perchtail python -m app.backup verify /data/backups/<file>

# Install from source:
sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.backup verify /var/lib/perchtail/backups/<file>
```

`verify` decrypts and checks the whole file while PerchTail runs, refuses a backup from the other engine, and prints the manifest's version, revision, time and reason. `BACKUP_DIR` needs free space for about the database's size. Whether the current `CREDENTIAL_ENCRYPTION_KEY` fits and this version knows the revision only a restore shows: try it on a test instance ([Testing a restore](#testing-a-restore)).

`create`, `verify` and `restore` are audited as `backup.create`, `backup.verify` and `backup.restore` (file, reason, result).

## Restoring

A restore replaces the database, salt and `known_hosts` with the backup's, with PerchTail stopped. It changes nothing and refuses when:

- PerchTail runs on that `DATA_DIR` or, on PostgreSQL, that database;
- the backup is from the other engine, doesn't decrypt with the current key, or fails a `verify` check;
- the backup's revision is unknown to this version (made by a newer PerchTail: use that version) or, on PostgreSQL, isn't this version's ([PostgreSQL](#postgresql));
- the current `CREDENTIAL_ENCRYPTION_KEY` doesn't decrypt the credentials inside. Set the key the backup was made with; `--force` restores anyway, and every stored secret must then be re-entered (the file's own decryption and checks are never skipped).

Docker (with `docker-compose.postgres.yml`, `.env` must name it in `COMPOSE_FILE`, [configuration.md](configuration.md#docker-compose-with-postgresql), or these commands read `docker-compose.yml`):

```bash
docker compose stop perchtail
docker compose run --rm --no-deps -u perchtail --entrypoint python perchtail \
  -m app.backup restore /data/backups/<file>
docker compose up -d
```

Kubernetes: see [kubernetes.md](kubernetes.md#restoring-a-backup).

Install from source:

```bash
sudo systemctl stop perchtail
sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.backup restore /var/lib/perchtail/backups/<file>
sudo systemctl start perchtail
```

The old `DATA_DIR` becomes `<DATA_DIR>.before-restore-<UTC time>` (e.g. `/data/db.before-restore-20261112T101500Z`); files that `DATABASE_URL`, `CREDENTIAL_SALT_PATH` or `SSH_KNOWN_HOSTS_PATH` put elsewhere get the same suffix next to themselves. When `DATA_DIR` is its own volume, which can't be renamed, its contents are moved instead. On PostgreSQL the database is replaced in place, without a copy. The restore is logged as `backup.restore` ([monitoring.md](monitoring.md#log-events-worth-alerting-on)), audited at the next start, and that start migrates the database to the running version.

### The before-restore copy

It is the instance just before the restore (database on SQLite, salt, `known_hosts`, audit chain marker, all of `DATA_DIR`), so you can undo the restore or look something up. PerchTail never reads, backs up or deletes it. It holds the same secrets as `DATA_DIR`: keep it readable by PerchTail's user only (created `0700`).

Delete it once you can sign in, sources connect and the audit check passes (Settings → Audit log, **Verify now**). Each restore makes its own copy.

## Restoring on a new machine

1. **Install the backup's version or newer** (the version is in the file name). An older one refuses it; on SQLite a newer one migrates it at start. On PostgreSQL, restore with the same revision into an empty database, then upgrade ([PostgreSQL](#postgresql)).
2. **Set the environment** as on the old host: the same `CREDENTIAL_ENCRYPTION_KEY`, `BACKUP_ENCRYPTION_KEY` if used, and the rest ([What a backup holds](#what-a-backup-holds)). A different `LOG_DIR` is fine (audited as `source.update`). The `LOCAL_SOURCE_ROOTS` directories must exist.
3. **Restore** with PerchTail stopped (commands below).
4. **Check**: `startup.complete` in the log, sign in with an account from the backup, open a file on a source with a stored credential (proves key and salt match).
5. **If the address changed**: set `PUBLIC_BASE_URL`, update the identity provider's redirect URI ([sso-setup.md](sso-setup.md)), and set each agent's `PERCHTAIL_SERVER_URL` and restart it ([agent-service.md](agent-service.md)). Agent and monitoring tokens keep working.

Docker, in the folder with `docker-compose.yml` and `.env`:

```bash
docker compose up -d && docker compose stop perchtail   # creates the volume and the container
docker compose run --rm --no-deps --entrypoint install perchtail -d -o perchtail -g perchtail -m 0700 /data/backups
docker compose cp ./<file> perchtail:/data/backups/<file>
docker compose run --rm --no-deps --entrypoint chown perchtail perchtail:perchtail /data/backups/<file>
docker compose run --rm --no-deps -u perchtail --entrypoint python perchtail \
  -m app.backup restore /data/backups/<file>
docker compose up -d
```

Install from source, after [install-from-source.md](install-from-source.md) through the service unit:

```bash
sudo install -d -o perchtail -g perchtail -m 0700 /var/lib/perchtail/backups
sudo install -o perchtail -g perchtail -m 0600 ./<file> /var/lib/perchtail/backups/<file>
sudo systemctl stop perchtail      # if it was started
sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.backup restore /var/lib/perchtail/backups/<file>
sudo systemctl start perchtail
```

The audit chain marker `DATA_DIR/.audit-chain-started` ([audit-events.md](audit-events.md#integrity)) isn't in the backup; the restore writes it again when the backup's database has a chain, and keeps the signed hash of that chain's newest entry ([audit-events.md](audit-events.md#integrity)), signing it first when the backup was made by a version that didn't keep it. Never delete it by hand: without it, an audit log stripped of its signatures would be signed again on the next start.

## Rolling back an upgrade

The previous version refuses a migrated database (`startup.database_newer_than_app`), so roll back by restoring the pre-upgrade backup ([upgrade.md](upgrade.md#rolling-back)):

1. Stop PerchTail.
2. Put the previous version back (the previous image in `PERCHTAIL_IMAGE` in `.env`, or in `docker-compose.yml` if yours names the image itself; or the previous tag installed as in [install-from-source.md](install-from-source.md#upgrading); Kubernetes: [kubernetes.md](kubernetes.md#rolling-back-an-upgrade)).
3. Restore the `pre-upgrade` backup (`python -m app.backup list`) as in [Restoring](#restoring). On PostgreSQL, add `--replace-newer-schema` (from 1.1.0 on; to go back to an earlier version, drop and re-create the database empty first; see below).
4. Start PerchTail.

Changes made since the upgrade are lost; on SQLite they stay in the `before-restore` copy, on PostgreSQL only in a backup made before the restore.

On PostgreSQL the new version's migrations have changed the database, which the previous version refuses. `python -m app.backup restore <file> --replace-newer-schema` replaces it in one transaction: it drops the tables and sequences of the database's schema that PerchTail's role owns, `alembic_version` included, creates the previous version's schema and fills it from the backup. The `pg_trgm` extension stays. It refuses, changing nothing, when the database is at a revision the previous version knows (restore without the option), or when the schema holds a table or sequence of another role; a failure half-way leaves the database as it was. It is logged as `backup.restore_replaced_newer_schema`. Versions before 1.1 don't have the option: with them, drop and re-create the database empty first, then restore. Back to a release before 0.7.0: stop PerchTail, put back the `DATA_DIR` copy made before the upgrade, start the previous version.

## PostgreSQL

The commands, file, encryption and checks are the same as on SQLite ([configuration.md](configuration.md#postgresql)).

- **Backup**: PerchTail copies its tables from one read-only snapshot into a SQLite file (no `pg_dump`), connecting as `DATABASE_URL` says and never logging its password. Run `create` with the version PerchTail runs: only this version's revision is backed up.
- **Not copied**: the trigram search index (rebuilt on restore), `alembic_version`, and anything else on the server (other databases, roles, extensions, settings, certificates).
- **Time and space**: slower than `pg_dump` for a large file-name index. `BACKUP_DIR` needs about twice PerchTail's data while it runs, once for `verify` and `restore`. The open snapshot holds back VACUUM: schedule large backups at a quiet time. Example: 157 MiB (500,000 index entries) backed up in 11 s to 73 MiB, restored in 35 s. Time yours once.
- **Restore**: PerchTail stopped; the database empty or at this version's revision, and the backup made at it. All in one transaction: on failure the database and `DATA_DIR` stay as they were, and the command exits with an error (`backup.restore`, `result` `failed`). A table locked by another session fails it after 30 seconds. The previous database content isn't kept: back up first. To restore an older version's backup, re-create the database empty, restore with that version, then start the one you want ([Rolling back an upgrade](#rolling-back-an-upgrade)).
- **Other engine**: refused. Move SQLite to PostgreSQL with `python -m app.migrate_database` ([upgrade.md](upgrade.md#moving-from-sqlite-to-postgresql)); there is no way back.
- **PostgreSQL's own backups**: make them too (`pg_dump`, WAL archiving, point-in-time recovery, snapshots). They don't hold `DATA_DIR`: keep PerchTail's backups or `DATA_DIR` (at least the salt) and the key with them.

## Keeping a copy off the host

Copy `BACKUP_DIR` elsewhere on a schedule (another server, object storage, your backup system), but never with the keys. Keep the keys themselves somewhere reachable when the host is gone: without `CREDENTIAL_ENCRYPTION_KEY` (and `BACKUP_ENCRYPTION_KEY`, when set) no backup can be restored.

## Testing a restore

Every few months, and after changing keys, restore a recent backup on a separate test instance (own host or containers, own `DATA_DIR`, same keys) as in [Restoring on a new machine](#restoring-on-a-new-machine): it must start, let you sign in and open a source. Only a restore proves the whole procedure, keys included. The test instance checks production's sources and notifies the same channels (webhooks, Slack, email): stop it afterwards.

