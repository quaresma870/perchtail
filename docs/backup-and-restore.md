# Backup and restore

How to back up PerchTail, check a backup, restore it, and what the keys protect. Settings such as `BACKUP_DIR`, `BACKUP_KEEP` and `BACKUP_ENCRYPTION_KEY` are in [configuration.md](configuration.md).

<!-- private -->
Written for the administrators who run PerchTail. Related guides: [admin-guide.md](admin-guide.md), [configuration.md](configuration.md) (every setting), [upgrade.md](upgrade.md), [troubleshooting.md](troubleshooting.md), [monitoring.md](monitoring.md), [credential-key-rotation.md](credential-key-rotation.md), [install-from-source.md](install-from-source.md) and [agent-service.md](agent-service.md).
<!-- /private -->

Three things can't be rebuilt: the database, the credential salt (`credential_salt`) and SSH `known_hosts`, all in `DATA_DIR` (`/data/db` in the Docker image), except the database on PostgreSQL ([configuration.md](configuration.md#postgresql)). The salt and `CREDENTIAL_ENCRYPTION_KEY` together decrypt every stored secret; each is useless without the other. Logs and scratch need no backup.

<!-- private -->
The database holds the sources, rules, users, roles, settings and audit log; on PostgreSQL it is on the database server. The secrets the salt and key decrypt are every stored credential, SSO secret, MFA secret, alert webhook URL and the SMTP password; they also key the audit log's hash chain.
<!-- /private -->

`python -m app.backup` makes one encrypted file while PerchTail runs, checks it and restores it, on SQLite and PostgreSQL. Run it as PerchTail's own user (it refuses root): `-u perchtail` in Docker, `systemd-run --uid=perchtail` with the service's environment file for an [install from source](install-from-source.md), as below.

<!-- private -->
The sections below cover:

- [Making a backup](#making-a-backup): by hand, on a schedule, and before an upgrade.
- [What a backup holds](#what-a-backup-holds), and what you keep yourself.
- [The key](#the-key): which key encrypts a backup, and what a key rotation means for older backups.
- [What the keys and the salt protect](#what-the-keys-and-the-salt-protect): what is lost without each of them.
- [Checking a backup](#checking-a-backup).
- [Restoring](#restoring), step by step.
- [Restoring on a new machine](#restoring-on-a-new-machine).
- [Rolling back an upgrade](#rolling-back-an-upgrade).
- [PostgreSQL](#postgresql): how a backup is made and restored there, the time and space it takes, and PostgreSQL's own backups.
- [Keeping a copy off the host](#keeping-a-copy-off-the-host).
- [Testing a restore](#testing-a-restore).

Root is refused because the files the command writes must stay readable by PerchTail.
<!-- /private -->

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

<!-- private -->
The backup is taken online, from one consistent snapshot while PerchTail keeps writing: on SQLite, SQLite's backup API copies the database; on PostgreSQL, PerchTail copies its tables into a SQLite file ([PostgreSQL](#postgresql)). The copy is checked with `PRAGMA quick_check` before it's packed.
<!-- /private -->

PerchTail keeps the last `BACKUP_KEEP` (7) manual and scheduled backups and the last 3 pre-upgrade ones.

<!-- private -->
It deletes only the oldest of the same kind when a new one is made.
<!-- /private -->

### On a schedule

**Settings → Backups and updates** → **Backups** → **Back up every**: 1 hour to a week, 0 for off. New installs: every 24 hours; installs upgraded from before 0.7.0 keep what they had (off unless set). The card lists the backups on the server. Backups are never downloadable from the web interface or API: copy them off the host yourself.

A failed scheduled backup logs `backup.create_failed` and fails the `backup` job in `/monitoring/health` ([monitoring.md](monitoring.md)); the next attempt waits an hour (or the interval, if shorter).

<!-- private -->
The card's list (date, size and reason) is for whoever manages the system settings. The hour's wait after a failure is so a full disk doesn't fill the audit log with an entry every few minutes. That wait is kept in memory: after a restart, the job tries again at its first run, within 5 minutes, and a backup that works brings back the normal interval.
<!-- /private -->

### Before an upgrade

Every upgrade procedure ([upgrade.md](upgrade.md), the README, the **Updates** card) starts with `--reason pre-upgrade` while the old version runs. These are kept apart, so scheduled backups never delete the one you need to roll back. Before 0.7.0 there is no such command: stop PerchTail and copy `DATA_DIR` (plus database and salt files outside it, for a source install).

<!-- private -->
The upgrade procedures also include [install-from-source.md](install-from-source.md#upgrading); the Updates card is under **Settings → Backups and updates**.
<!-- /private -->

## What a backup holds

The database, the salt and SSH `known_hosts`, with a manifest (format, engine `sqlite` or `postgresql`, PerchTail version and Alembic revision, UTC time, reason, each file's SHA-256). The database includes system settings and the hashes of the agent and monitoring tokens, which keep working after a restore.

<!-- private -->
`known_hosts` is included when it exists. The database carries everything set in the web interface.
<!-- /private -->

You keep yourself:

- the keys: `CREDENTIAL_ENCRYPTION_KEY` and, if set, `BACKUP_ENCRYPTION_KEY`;
- the rest of the environment (`.env` or `/etc/perchtail/perchtail.env`: `PUBLIC_BASE_URL`, `LOCAL_SOURCE_ROOTS`, paths, limits);
- `docker-compose.yml` or the systemd unit, the reverse proxy and its TLS certificates;
- PerchTail's logs, and each push agent's environment file.

## The key

Backups are always encrypted (AES-256-GCM, 1 MiB blocks, HKDF-SHA256 with a random salt per file) with `BACKUP_ENCRYPTION_KEY` when set, otherwise `CREDENTIAL_ENCRYPTION_KEY`; the header says which. The key never enters the file or the logs. Any tampering, truncation or reordering fails the check.

<!-- private -->
Each block is authenticated together with the header, its position and whether it's the last one, so a changed byte, a missing or reordered block, a truncated file or an edited header all fail the check.
<!-- /private -->

`BACKUP_ENCRYPTION_KEY` gives backups their own key: keep it apart from the backups and from `CREDENTIAL_ENCRYPTION_KEY` (another vault entry, another person), so neither a copied backup nor a leaked credential key opens one. A restore needs both keys: the backup key to open the file, the credential key the secrets inside were encrypted with.

<!-- private -->
Without `BACKUP_ENCRYPTION_KEY`, the key you already guard for the credentials also opens the backups. A backup made with `BACKUP_ENCRYPTION_KEY` only decrypts with it.
<!-- /private -->

**After a key rotation** ([credential-key-rotation.md](credential-key-rotation.md)) older backups still need the old `CREDENTIAL_ENCRYPTION_KEY`: keep it as long as those backups, and make a new backup right away.

<!-- private -->
Older backups hold credentials encrypted under the old key and, without `BACKUP_ENCRYPTION_KEY`, are themselves encrypted under it.
<!-- /private -->

## What the keys and the salt protect

`CREDENTIAL_ENCRYPTION_KEY` and the salt (PBKDF2-HMAC-SHA256) give the key for source credentials, SSO settings, MFA secrets, alert webhook URLs and the SMTP password, the audit chain's signing key, and the key alerts and Tail use to recognise a file's start. None can be recovered from the database, nor one from the other. Passwords, MFA backup codes, agent and monitoring tokens and sessions are hashes and don't depend on them.

| What is lost | What stops working | What still works |
|---|---|---|
| `CREDENTIAL_ENCRYPTION_KEY` | Sources with a stored credential (SSH, SMB, WinRM) until it's re-entered (**Settings → Sources**, or **Update credentials** on several). SSO until issuer, client ID and secret are re-entered (scopes and group claim reset). MFA users sign in only with a backup code. Alert webhooks until each URL is re-entered (alerts re-read files from the top). Email until the SMTP password is re-entered. Older audit entries fail the integrity check. Backups without `BACKUP_ENCRYPTION_KEY` can't be opened. | Local accounts without MFA, roles, customers, folders, sources and rules, push-agent and local sources, system settings, audit log content. |
| The salt | The same as the key. PerchTail refuses to start while encrypted data exists (`startup.credential_salt_missing`), so you can put it back. | Backups: each holds the salt, and its encryption doesn't depend on it. Restore one, or take `credential_salt` from it. |
| `BACKUP_ENCRYPTION_KEY` | Backups made with it. | The running installation. Set a new key and back up at once. |
| SSH `known_hosts` | Pinning starts over: with `SSH_HOST_KEY_POLICY=tofu` keys are trusted again on next connection; with `strict`, SSH sources fail until keys are added. | Everything else. |

<!-- private -->
Details shortened in the table: SSO's issuer, client ID and client secret are stored encrypted together, so all three must be typed again (**Settings → Single sign-on**), and the scopes and group claim go back to their defaults. The SMTP password is re-entered in **Settings → Email**. Push-agent sources use their own token. For the salt: everything derived from the key and the salt can't be read; a backup's own encryption doesn't depend on the salt. `BACKUP_ENCRYPTION_KEY` isn't used by the running installation.
<!-- /private -->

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

<!-- private -->
What `verify` checks: every block, the manifest's format and file list, each file's SHA-256 against the manifest, that the database and the salt are there, and the database's `quick_check`, without restoring anything. A backup from the other engine (SQLite or PostgreSQL) is one this installation couldn't restore. It decrypts into a temporary folder in `BACKUP_DIR`, removed afterwards, hence the free space. `verify` proves the file is intact and opens with the backup key you have.
<!-- /private -->

`create`, `verify` and `restore` are audited as `backup.create`, `backup.verify` and `backup.restore` (file, reason, result).

## Restoring

A restore replaces the database, salt and `known_hosts` with the backup's, with PerchTail stopped. It changes nothing and refuses when:

- PerchTail runs on that `DATA_DIR` or, on PostgreSQL, that database;
- the backup is from the other engine, doesn't decrypt with the current key, or fails a `verify` check;
- the backup's revision is unknown to this version (made by a newer PerchTail: use that version) or, on PostgreSQL, isn't this version's ([PostgreSQL](#postgresql));
- the current `CREDENTIAL_ENCRYPTION_KEY` doesn't decrypt the credentials inside. Set the key the backup was made with; `--force` restores anyway, and every stored secret must then be re-entered (the file's own decryption and checks are never skipped).

<!-- private -->
The running check takes the same lock a second instance would. A SQLite backup is restored on SQLite, a PostgreSQL one on PostgreSQL. On PostgreSQL the database too must be at this version's revision. The secrets re-entered after `--force`: every source credential, SSO secret, MFA secret, alert webhook URL and the SMTP password.
<!-- /private -->

Docker:

```bash
docker compose stop perchtail
docker compose run --rm --no-deps -u perchtail --entrypoint python perchtail \
  -m app.backup restore /data/backups/<file>
docker compose up -d
```

<!-- private -->
`--entrypoint python` keeps the container from starting PerchTail itself; `docker compose run` reads the same `.env`.
<!-- /private -->

Kubernetes: see [kubernetes.md](kubernetes.md#restoring-a-backup).

<!-- private -->
On Kubernetes: stop the Deployment and run the restore in a pod of its own on the same data volume.
<!-- /private -->

Install from source:

```bash
sudo systemctl stop perchtail
sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.backup restore /var/lib/perchtail/backups/<file>
sudo systemctl start perchtail
```

The old `DATA_DIR` becomes `<DATA_DIR>.before-restore-<UTC time>` (e.g. `/data/db.before-restore-20261112T101500Z`); files that `DATABASE_URL`, `CREDENTIAL_SALT_PATH` or `SSH_KNOWN_HOSTS_PATH` put elsewhere get the same suffix next to themselves. When `DATA_DIR` is its own volume, which can't be renamed, its contents are moved instead. On PostgreSQL the database is replaced in place, without a copy. The restore is logged as `backup.restore` ([monitoring.md](monitoring.md#log-events-worth-alerting-on)), audited at the next start, and that start migrates the database to the running version.

<!-- private -->
The backup's files are written to a fresh `DATA_DIR`, without the old `-wal` and `-shm` files. Delete the `before-restore` copies once the restored instance works. The restored database can't hold the record of its own restore, so the first start on it writes the `backup.restore` audit entry. On start, the container's entrypoint (or the unit's `ExecStartPre` for an install from source) runs `alembic upgrade head`, as after any upgrade.
<!-- /private -->

### The before-restore copy

It is the instance just before the restore (database on SQLite, salt, `known_hosts`, audit chain marker, all of `DATA_DIR`), so you can undo the restore or look something up. PerchTail never reads, backs up or deletes it. It holds the same secrets as `DATA_DIR`: keep it readable by PerchTail's user only (created `0700`).

Delete it once you can sign in, sources connect and the audit check passes (Settings → Audit log, **Verify now**). Each restore makes its own copy.

<!-- private -->
Files that lived outside `DATA_DIR` get the same suffix next to themselves. The secrets it holds: stored credentials, SSO settings and MFA secrets (encrypted, readable with its salt and `CREDENTIAL_ENCRYPTION_KEY`), and the audit log. Until it's deleted it is the only way back to the state before the restore. A second restore leaves the earlier copies in place.
<!-- /private -->

## Restoring on a new machine

1. **Install the backup's version or newer** (the version is in the file name). An older one refuses it; on SQLite a newer one migrates it at start. On PostgreSQL, restore with the same revision into an empty database, then upgrade ([PostgreSQL](#postgresql)).
2. **Set the environment** as on the old host: the same `CREDENTIAL_ENCRYPTION_KEY`, `BACKUP_ENCRYPTION_KEY` if used, and the rest ([What a backup holds](#what-a-backup-holds)). A different `LOG_DIR` is fine (audited as `source.update`). The `LOCAL_SOURCE_ROOTS` directories must exist.
3. **Restore** with PerchTail stopped (commands below).
4. **Check**: `startup.complete` in the log, sign in with an account from the backup, open a file on a source with a stored credential (proves key and salt match).
5. **If the address changed**: set `PUBLIC_BASE_URL`, update the identity provider's redirect URI ([sso-setup.md](sso-setup.md)), and set each agent's `PERCHTAIL_SERVER_URL` and restart it ([agent-service.md](agent-service.md)). Agent and monitoring tokens keep working.

<!-- private -->
Use: moving PerchTail to another host, or rebuilding one that was lost. With a different `LOG_DIR`, the built-in application-log source follows it at start. Step 3: put the backup where PerchTail's user can read it. Agent tokens and the monitoring token are in the database.
<!-- /private -->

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

<!-- private -->
The first start creates an empty database and a new salt; the restore moves them aside to `/data/db.before-restore-<UTC time>`, which you can delete once the restored instance works. A new volume has no `/data/backups` until the first backup, hence the `install -d`; `docker compose cp` writes the file as root, hence the `chown`.
<!-- /private -->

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

The audit chain marker `DATA_DIR/.audit-chain-started` ([audit-events.md](audit-events.md#integrity)) isn't in the backup; the restore writes it again when the backup's database has a chain. Never delete it by hand: without it, an audit log stripped of its signatures would be signed again on the next start.

<!-- private -->
The marker records outside the database that the audit log's hash chain has started. The restore writes it in the new `DATA_DIR` when the backup's database has a chain, so stripping the restored log's signatures is still reported; when the backup has none (made before the chain existed), it's left out and the first start signs those entries once, as on an upgrade. The previous marker stays in the `before-restore` copy with the rest of the old `DATA_DIR`.
<!-- /private -->

## Rolling back an upgrade

The previous version refuses a migrated database (`startup.database_newer_than_app`), so roll back by restoring the pre-upgrade backup ([upgrade.md](upgrade.md#rolling-back)):

1. Stop PerchTail.
2. Put the previous version back (image tag in `docker-compose.yml`, or the previous tag installed as in [install-from-source.md](install-from-source.md#upgrading); Kubernetes: [kubernetes.md](kubernetes.md#rolling-back-an-upgrade)).
3. Restore the `pre-upgrade` backup (`python -m app.backup list`) as in [Restoring](#restoring). On PostgreSQL, first drop and re-create the database empty.
4. Start PerchTail.

Changes made since the upgrade are lost; on SQLite they stay in the `before-restore` copy, on PostgreSQL only in a backup made before you drop the database. Back to a release before 0.7.0: stop PerchTail, put back the `DATA_DIR` copy made before the upgrade, start the previous version.

<!-- private -->
An upgraded PerchTail migrates the database on its first start; migrations aren't undone with their data. On PostgreSQL the database is at the newer version's revision, which the previous version refuses, hence dropping it. Changes lost: new sources, rules, users, audit entries. Releases before 0.7.0 have no `app.backup` command.
<!-- /private -->

## PostgreSQL

The commands, file, encryption and checks are the same as on SQLite ([configuration.md](configuration.md#postgresql)).

- **Backup**: PerchTail copies its tables from one read-only snapshot into a SQLite file (no `pg_dump`), connecting as `DATABASE_URL` says and never logging its password. Run `create` with the version PerchTail runs: only this version's revision is backed up.
- **Not copied**: the trigram search index (rebuilt on restore), `alembic_version`, and anything else on the server (other databases, roles, extensions, settings, certificates).
- **Time and space**: slower than `pg_dump` for a large file-name index. `BACKUP_DIR` needs about twice PerchTail's data while it runs, once for `verify` and `restore`. The open snapshot holds back VACUUM: schedule large backups at a quiet time. Example: 157 MiB (500,000 index entries) backed up in 11 s to 73 MiB, restored in 35 s. Time yours once.
- **Restore**: PerchTail stopped; the database empty or at this version's revision, and the backup made at it. All in one transaction: on failure the database and `DATA_DIR` stay as they were, and the command exits with an error (`backup.restore`, `result` `failed`). A table locked by another session fails it after 30 seconds. The previous database content isn't kept: back up first. To restore an older version's backup, re-create the database empty, restore with that version, then start the one you want ([Rolling back an upgrade](#rolling-back-an-upgrade)).
- **Other engine**: refused. Move SQLite to PostgreSQL with `python -m app.migrate_database` ([upgrade.md](upgrade.md#moving-from-sqlite-to-postgresql)); there is no way back.
- **PostgreSQL's own backups**: make them too (`pg_dump`, WAL archiving, point-in-time recovery, snapshots). They don't hold `DATA_DIR`: keep PerchTail's backups or `DATA_DIR` (at least the salt) and the key with them.

<!-- private -->
How the database gets in and out of the file is what differs from SQLite. Backup: every table is read with each row's id from one `REPEATABLE READ READ ONLY` transaction, so the backup is consistent while PerchTail keeps writing, and written with the database's Alembic revision into a SQLite file, which is what the backup holds as its database, checked with `quick_check` like a SQLite one. The manifest says `"database": "postgresql"` and has format 2, which a PerchTail release without PostgreSQL support refuses as an unknown format. The command uses the same TLS options and checks as PerchTail itself; the scheduled backup is always at this version's revision.

What is copied: every table of PerchTail: configuration, users and roles, encrypted secrets, the audit log with its hash chain, alerts and the whole file-name index. The trigram index is rebuilt from the file-name index as rows are written back; the restore writes the backup's revision into `alembic_version`. Server roles include their passwords. Those belong to the PostgreSQL server's own backups.

Time and space: the copy goes through PerchTail row by row; the file-name index holds one row per rule-visible file, usually most of the database. While it runs, `BACKUP_DIR` holds the uncompressed SQLite copy, about the size of PerchTail's data in the database, and then the encrypted backup, about as large again. The snapshot keeps a transaction open on the server for as long as the copy takes, which holds back the cleanup (VACUUM) of rows changed meanwhile. The example was a laptop with PostgreSQL on the same host; most of the restore was rebuilding the trigram search index. Check that the scheduled backup ends well within its interval.

Restore: it takes the `DATA_DIR` lock and the database's own lock, and refuses while another PerchTail holds either. The database must be the one `DATABASE_URL` names; an empty one gets the schema created first. The backup must be at this version's revision since rows are written through this version's tables. In one transaction it empties every PerchTail table, writes the backup's rows with their ids, moves the id sequences past them and checks every table has the backup's number of rows; it swaps `DATA_DIR` as on SQLite, and only then commits. If anything fails, before or after the swap, the transaction is rolled back and `DATA_DIR` is put back, and the command says so in one line. The same goes for SQLite once `DATA_DIR` is being swapped. A locked table example: a `psql` left in a transaction; the timeout stops it holding the restore. There is no `before-restore` copy of the database, only of `DATA_DIR`. Rolling back: drop the database and create it again, empty; the version you start migrates it.

Other engine: `verify` and `restore` refuse a SQLite backup on PostgreSQL and a PostgreSQL backup on SQLite.

PostgreSQL's own backups (with its tools or your provider's) cover the server, which PerchTail's backup doesn't, and can restore to any moment; the secrets in the database can't be decrypted without the salt and `CREDENTIAL_ENCRYPTION_KEY`.
<!-- /private -->

## Keeping a copy off the host

Copy `BACKUP_DIR` elsewhere on a schedule (another server, object storage, your backup system), but never with the keys. Keep the keys themselves somewhere reachable when the host is gone: without `CREDENTIAL_ENCRYPTION_KEY` (and `BACKUP_ENCRYPTION_KEY`, when set) no backup can be restored.

<!-- private -->
A backup on the same disk as the database doesn't survive the loss of that disk or host. The files are encrypted, so the copy doesn't need to be trusted with their content; a backup is only as safe as the key stored next to it.
<!-- /private -->

## Testing a restore

Every few months, and after changing keys, restore a recent backup on a separate test instance (own host or containers, own `DATA_DIR`, same keys) as in [Restoring on a new machine](#restoring-on-a-new-machine): it must start, let you sign in and open a source. Only a restore proves the whole procedure, keys included. The test instance checks production's sources and calls the same alert webhooks: stop it afterwards.

<!-- private -->
A backup that has never been restored is a guess. Opening a source proves the credentials decrypt; `verify` only proves the file is intact and readable with the current keys. A test instance holds the same sources and alerts as production and, while it runs, checks those sources in the background.
<!-- /private -->
