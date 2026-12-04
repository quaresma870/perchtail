# Upgrading PerchTail

How to upgrade the server (Docker, Kubernetes or an install from source) and its push agents, what happens to the database, and how to roll back.

Related guides: [backup-and-restore.md](backup-and-restore.md), [configuration.md](configuration.md), [agent-service.md](agent-service.md), [troubleshooting.md](troubleshooting.md) and [install-from-source.md](install-from-source.md).

**Contents:** [Before you upgrade](#before-you-upgrade) · [Upgrading with Docker](#upgrading-with-docker) · [Upgrading on Kubernetes](#upgrading-on-kubernetes) · [Upgrading an install from source](#upgrading-an-install-from-source) · [Database migrations](#database-migrations) · [Moving from SQLite to PostgreSQL](#moving-from-sqlite-to-postgresql) · [Upgrading push agents](#upgrading-push-agents) · [The Updates card](#the-updates-card) · [Rolling back](#rolling-back) · [Upgrading to 1.0.0](#upgrading-to-100) · [Upgrading to 0.7.1](#upgrading-to-071) · [Upgrading to 0.7.0](#upgrading-to-070)

Which releases still get fixes: [Support and end of life](../SECURITY.md#support-and-end-of-life).

<!-- private -->
Written for the administrators who run PerchTail. Also related: [admin-guide.md](admin-guide.md), [monitoring.md](monitoring.md) and [user-guide.md](user-guide.md); agent-service.md covers the push agent as a service. SECURITY.md also says for how long each release gets fixes.
<!-- /private -->

## Before you upgrade

1. **Read the release notes** in [CHANGELOG.md](../CHANGELOG.md) (or on the [GitHub release page](https://github.com/quaresma870/perchtail/releases)) for every release between yours and the target: its `### Upgrading` section lists what to do beyond replacing the version. The sections below go through them.
2. **Check which version runs**: **Settings → Backups and updates → Updates → Running** (super admins), or `version` in `/monitoring/health`.
3. **Make a backup** while the old version still runs:

   ```bash
   # Docker, in the folder with docker-compose.yml:
   docker compose exec -u perchtail perchtail python -m app.backup create --reason pre-upgrade

   # Install from source:
   sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
     -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
     /opt/perchtail-venv/bin/python -m app.backup create --reason pre-upgrade
   ```

   The last 3 `pre-upgrade` backups are kept apart, so scheduled backups never push them out. The command refuses to run as root ([backup-and-restore.md](backup-and-restore.md)). Before 0.7.0 it doesn't exist: stop PerchTail and copy `DATA_DIR` (and the database and salt if they live elsewhere), e.g. `sudo cp -a /var/lib/perchtail/db "/var/lib/perchtail/db.backup-$(date +%F)"`.

You can skip releases: the migrations run in order.

<!-- private -->
An `### Upgrading` section exists when an upgrade needs more than replacing the version: a setting to add, a behaviour that changed, an agent to upgrade by hand. For example, 0.7.0's notes say `/healthz` and `/readyz` now need authorization and that agents older than 0.7 must be upgraded by hand once ([Upgrading to 0.7.0](#upgrading-to-070)). Keeping `pre-upgrade` backups apart is so the one needed to roll back is never pushed out; `-u perchtail` is there because the command refuses root. The migrations run from the database's revision to the new version's.
<!-- /private -->

## Upgrading with Docker

With a published image (`image: ghcr.io/quaresma870/perchtail:<version>` in `docker-compose.yml`):

```bash
# In the folder with docker-compose.yml:
docker compose exec -u perchtail perchtail python -m app.backup create --reason pre-upgrade
docker compose stop perchtail
# Set the image to ghcr.io/quaresma870/perchtail:<new version> in docker-compose.yml, then:
docker compose pull && docker compose up -d
docker compose logs -f perchtail
```

With an image built from a checkout (`build: .`, the default in `docker-compose.yml`):

```bash
docker compose exec -u perchtail perchtail python -m app.backup create --reason pre-upgrade
git fetch --tags && git checkout v<new version>
docker compose build
docker compose up -d
```

Such an image has no signed agent binaries, so portal agent upgrades download them from GitHub ([AGENT_BINARIES_DIR](configuration.md#updates-and-agent-upgrades)).

On start, the container fixes the ownership of `/data`, drops root, moves a pre-0.5.0 data layout into `/data/db` (`python -m app.data_layout`), migrates the database (`python -m alembic upgrade head`) and starts PerchTail. The upgrade is done when the log shows `startup.complete` and **Updates** shows the new version; if the container stops instead, the log says why ([troubleshooting.md](troubleshooting.md)).

<!-- private -->
These steps are the entrypoint's, `backend/docker-entrypoint.sh`: as root it gives everything under `/data` to the unprivileged `perchtail` user, then drops root. A pre-0.5.0 layout has the database, salt and `known_hosts` directly in `/data`. troubleshooting.md covers the startup refusals.
<!-- /private -->

## Upgrading on Kubernetes

With the Helm chart: make a `pre-upgrade` backup with `kubectl exec`, then `helm upgrade` to the new chart version (from the OCI registry, the release asset or a checkout) with your own values file. The steps are in [kubernetes.md](kubernetes.md#upgrading), and rolling back in [kubernetes.md](kubernetes.md#rolling-back-an-upgrade).

## Upgrading an install from source

With the paths of [install-from-source.md](install-from-source.md):

```bash
PERCHTAIL_TAG=v<new version>
cd ~/perchtail-build
git fetch --tags && git checkout "$PERCHTAIL_TAG"
(cd frontend && npm ci && npm run build)

sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.backup create --reason pre-upgrade
sudo systemctl stop perchtail
sudo rsync -a --chown=root:root --delete --exclude .git --exclude frontend/node_modules ~/perchtail-build/ /opt/perchtail/
sudo /opt/perchtail-venv/bin/pip install --require-hashes -r /opt/perchtail/backend/requirements.txt
sudo systemctl start perchtail
```

`systemctl start` migrates the database first (the unit's `ExecStartPre`). To migrate by hand, with PerchTail stopped:

```bash
sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m alembic upgrade head
```

In a development checkout, run `python -m alembic upgrade head` in `backend/` with PerchTail's environment. Check `sudo journalctl -u perchtail` for `startup.complete`.

<!-- private -->
The unit's `ExecStartPre` lines run `python -m app.data_layout`, then `python -m alembic upgrade head`.
<!-- /private -->

## Database migrations

- **PerchTail doesn't migrate by itself**: the Docker entrypoint and the systemd unit run `alembic upgrade head` first. Started another way, run it yourself.
- **One process per `DATA_DIR`**: the migration refuses to run while PerchTail runs (`startup.instance_lock_held`); on PostgreSQL it also takes the database's own lock, so it refuses while any PerchTail uses that database. Stop PerchTail first.
- **An older version refuses a database a newer one migrated** (`startup.database_newer_than_app`), changing nothing: run the newer version, or [roll back](#rolling-back).
- **An interrupted upgrade is fixed by running it again**; a half-done table rebuild is finished without losing rows ("An interrupted rebuild of table ... was finished"). "Table ... is missing" stops it. If it still fails, roll back and report the error.
- **Migrations can drop tables, rewrite rows or rebuild a table** (slow on large tables, with free disk needed for a second copy): read the `### Upgrading` notes.

<!-- private -->
- "Another way" means starting `uvicorn` by hand.
- `alembic upgrade` takes PerchTail's own lock, `DATA_DIR/.perchtail.lock`; `startup.instance_lock_held` names the host, PID, version and start time of the process running.
- PerchTail and `alembic upgrade` both check the database's revision first and stop at one this version doesn't know. That is what happens when the previous image is put back after an upgrade; rolling back means restoring the backup made before it.
- Interruptions are a killed container or a restarted host: start the new version again or rerun `alembic upgrade head`. A half-done rebuild is finished or cleaned up on the next run. "Table ... is missing" means a table is gone and can't be recovered; nothing more is changed. If it still fails, restore the `pre-upgrade` backup with the previous version.
- Examples: 0.7.0 drops the content index's tables, gives `manage_source` to existing grants, and rebuilds the audit log table (slow on a large audit log).
<!-- /private -->

## Moving from SQLite to PostgreSQL

`python -m app.migrate_database` copies a SQLite installation (everything, audit chain and encrypted secrets included) into an empty PostgreSQL database, in one transaction checked before it commits. The SQLite file is only read.

<!-- private -->
What is copied: users, roles and grants, customers, folders, sources and their encrypted credentials, rules, settings, alerts, the file-name index and the audit log with its hash chain, each row with its own id. The transaction is on PostgreSQL; the SQLite file is never changed.
<!-- /private -->

### Before you start

- **Upgrade first** and start PerchTail once on SQLite: only a database at this version's revision is copied.
- **Make a backup** and `verify` it ([backup-and-restore.md](backup-and-restore.md)): `docker compose exec -u perchtail perchtail python -m app.backup create`. Keep it with the SQLite file while you may go back: backups restore only on the engine they were made on.
- **Create the database**: empty, PostgreSQL 18+, UTF8, owned by PerchTail's role, which must be able to create the `pg_trgm` extension ([configuration.md](configuration.md#postgresql)): `CREATE DATABASE perchtail OWNER perchtail ENCODING 'UTF8' LOCALE_PROVIDER builtin BUILTIN_LOCALE 'C.UTF-8' TEMPLATE template0;`. Plan room for the whole database.
- **Check the audit chain**: **Settings → Audit log → Verify now**; record known breaks with **Mark as known**. Any other break blocks the migration.
- **Keep `DATA_DIR`** (salt, SSH host keys) and the same `CREDENTIAL_ENCRYPTION_KEY`.

<!-- private -->
- Starting once on SQLite is what migrates the file to this version's revision.
- Make the backup while PerchTail still runs.
- The `C.UTF-8` locale of the `builtin` provider is the recommended one, not required. The command creates the schema itself. A large file-name index takes a while to copy.
- The command refuses a database whose chain doesn't verify; run **Verify now** on the SQLite installation, and a super admin marks the known breaks.
- The audit chain marker also stays in `DATA_DIR`, and the command refuses to run without the salt.
<!-- /private -->

### Running it

Stop PerchTail, set `DATABASE_URL` (or `DATABASE_URL_FILE`) to the PostgreSQL database with its TLS options ([configuration.md](configuration.md#postgresql)), and run the command as PerchTail's user with its environment (it refuses root). `--from` is the SQLite file, `/data/db/perchtail.db` in Docker.

Docker, in the folder with `docker-compose.yml`:

```bash
docker compose stop perchtail
# Set DATABASE_URL in .env, then:

# Does everything, checks included, then rolls back: writes nothing.
docker compose run --rm --no-deps -u perchtail --entrypoint python perchtail \
  -m app.migrate_database --from sqlite:////data/db/perchtail.db --dry-run

# The migration.
docker compose run --rm --no-deps -u perchtail --entrypoint python perchtail \
  -m app.migrate_database --from sqlite:////data/db/perchtail.db
```

Install from source ([install-from-source.md](install-from-source.md)), with `DATABASE_URL` set in `/etc/perchtail/perchtail.env` and `<DATA_DIR>` the folder the SQLite file is in:

```bash
sudo systemctl stop perchtail
sudo systemd-run --pty --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.migrate_database --from sqlite:///<DATA_DIR>/perchtail.db --dry-run
# then the same command without --dry-run
```

It refuses, writing nothing, when:

- PerchTail, `alembic upgrade` or another migration is running on this `DATA_DIR` or on the PostgreSQL database;
- `--from` isn't a SQLite database file at this version's revision ("start this version of PerchTail on it once");
- `DATABASE_URL` isn't PostgreSQL, or the server is older than 18, not UTF8, or reached over the network without a verified certificate while `DATABASE_REQUIRE_VERIFIED_TLS` is `true`;
- the salt isn't where `CREDENTIAL_SALT_PATH` says;
- a PerchTail table there already holds rows: the message names them; drop and recreate the database (there is no option to overwrite).

Before committing, it checks row counts, that the current key decrypts every stored secret, and the audit chain, then records `database.migrate` in the audit log. On any failure it rolls back and says what failed. Secrets and the database password are never printed or logged. The log's `database.migrate` event has the result (`ok`, `dry_run`, `refused` with `reason`, or `failed`).

<!-- private -->
In its one transaction it creates the schema, copies every table with its ids and moves the id sequences past them. The checks: each table has as many rows as in the SQLite file; the secrets decrypted are source credentials, SSO provider settings, MFA secrets, the SMTP password and webhook URLs; the schema's revision is the file's. `database.migrate` is chained after the copied entries ([audit-events.md](audit-events.md)), then the chain is verified again and the transaction committed. After a rollback the PostgreSQL database is as it was. Secrets are copied encrypted, as stored. A row PostgreSQL refuses (one pointing at a row that is gone, which SQLite doesn't check) is reported by its table and the kind of error, never with its values.
<!-- /private -->

### Checking it

Start PerchTail (`startup.complete` in the log). Then check that **Settings → Audit log** shows `database.migrate` and no integrity problem; sign in (local and SSO), open a file on a source of each protocol, and search a file name; make and `verify` a backup ([backup-and-restore.md](backup-and-restore.md#postgresql)). Keep the SQLite file and its backup until you won't go back.

<!-- private -->
`GET /readyz` also confirms it runs. The `database.migrate` entry lists the rows copied per table, and the integrity problem would show at the top of the page. Opening a file on each protocol proves its credential decrypts. The backup is `python -m app.backup create`.
<!-- /private -->

### Going back

The SQLite file wasn't changed: stop PerchTail, remove `DATABASE_URL` from `.env` (or point it at the SQLite file again), and start PerchTail. Everything done on PostgreSQL in between (sources, rules, users, audit entries) isn't in the SQLite file and is lost.

## Upgrading push agents

Agents aren't upgraded with the server, and only ever to the server's version: upgrade the server first. Older agents keep connecting and are flagged as outdated in **Settings → Agents**.

From 0.7, files are read only from agents of 0.7 or later. Older agents can be browsed, but opening, Tail, downloads and archives are refused (409, "This source's agent must be updated before its files can be read…", audited `agent_update_required`) and alerts wait, until they are upgraded [by hand](#by-hand). Plan it right after the server.

<!-- private -->
The source's page also shows the agent's version. The reason: from 0.7 the server reads only from an agent that says where links lead, the `links/1` feature agents announce from 0.7 on ([agent-service.md](agent-service.md#what-the-agent-tells-the-server)). Folder ZIPs are refused too, alerts wait where they are, and **Settings → Agents** shows "Update required" under such an agent's version.
<!-- /private -->

### By hand

Required once for agents older than 0.7; possible for any agent.

1. Download `perchtail-agent-<version>-<os>-<arch>` (Linux amd64 or arm64, Windows amd64), `SHA256SUMS` and `SHA256SUMS.sig` from the [GitHub release](https://github.com/quaresma870/perchtail/releases), and check them as in [agent/README.md](../agent/README.md#download).
2. Stop the agent's service, replace its binary with the new one (keep the same file name and location), and start the service again. On Linux, make the new file executable (`chmod 755`).
3. Check in **Settings → Agents** that the agent reconnected with the new version.

[agent-service.md](agent-service.md) describes the service on each system.

<!-- private -->
Agents older than 0.7 don't know the upgrade command, hence by hand.
<!-- /private -->

### From the portal

From 0.7, **Settings → Agents** (users with `create_source`; upgrading an agent also needs `manage_source` on its source; the settings need system-settings rights, [configuration.md](configuration.md#settings--agents)):

- **Remote upgrades**: **Off** (default), **Manual** (an **Upgrade** button per agent and **Upgrade all outdated agents**) or **Automatic** (inside the window). Each agent can **Follow the system** or have its own policy.
- **Automatic window**: days, start time and length (1 to 24 hours) in the server's time zone (`TZ`, UTC in Docker), a few agents at a time (**At once**, 5).
- **Failure limit** (3): after that many failures in a row, automatic upgrades skip the agent until **Resume**.
- **History**: every attempt with who asked, versions, times and result, audited as `agent.upgrade`.

The agent downloads the release from the server (`AGENT_BINARIES_DIR`) or GitHub, installs it only if the signature and checksum verify and the version is newer, keeps the previous binary as `<binary>.old`, and restarts. A failure leaves the current version running; no reconnection within 10 minutes counts as failed.

On the agent's host:

- The agent's account must be able to write to the folder its binary is in.
- The service must restart the agent: `Restart=always` with systemd; on Windows, a wrapper that restarts it when it exits with code 3.
- `PERCHTAIL_REMOTE_UPGRADE=false` refuses every upgrade from the portal on that host.

See [agent/README.md](../agent/README.md#upgrades-from-the-portal) for the details and examples.

<!-- private -->
- The **Upgrade** button is on each outdated agent; **Automatic** upgrades connected outdated agents. **Follow the system** is the default, set in the agent's row.
- The time zone is shown on the page; a window may run past midnight. In one window, an agent whose upgrade didn't work isn't asked again.
- Failures counted are failed, refused or timed-out upgrades; a manual **Upgrade** still works on a skipped agent.
- Who asked is a user or the schedule; click an agent's last result to see its history.
- Release images fill `AGENT_BINARIES_DIR`; GitHub is used when the server has no valid copy. The page shows why an upgrade failed. An upgrade counts as done only when the agent reconnects with the new version.
<!-- /private -->

## The Updates card

**Settings → Backups and updates → Updates** (super admins) says when a release is out and how to install it; PerchTail never upgrades itself. Once a day (unless switched off or `UPDATE_CHECK=false`) it asks the GitHub releases API for the latest release, sending nothing about the installation; pre-releases are never offered. It shows **Running** (version and install method, from `PERCHTAIL_INSTALL`), **Latest release** with its notes, **Last check** (errors log `update_check.failed`), the upgrade steps when a newer release exists, and **Check now**.

The steps shown for Docker:

```text
# In the folder with docker-compose.yml:
docker compose exec -u perchtail perchtail python -m app.backup create --reason pre-upgrade
docker compose stop perchtail
# Set the image to:
#   ghcr.io/quaresma870/perchtail:<version>
docker compose pull && docker compose up -d
```

They assume `docker-compose.yml` uses the published image. If yours builds from a checkout (`build: .`), follow [Upgrading with Docker](#upgrading-with-docker) instead.

The steps shown on Kubernetes, with a link to [kubernetes.md](kubernetes.md#upgrading):

```text
# A backup to roll back to:
kubectl -n <namespace> exec deploy/perchtail -- python -m app.backup create --reason pre-upgrade
# With the values file you installed with:
helm upgrade perchtail oci://ghcr.io/quaresma870/charts/perchtail --version <version> -n <namespace> -f <your values file>
```

The steps shown for an install from source follow [Upgrading an install from source](#upgrading-an-install-from-source), with the paths of [install-from-source.md](install-from-source.md) and `pip install --require-hashes`; adjust them if your paths differ.

<!-- private -->
What the card shows, in detail:

- **Running**: "Docker image", "Kubernetes, Helm chart" or "installed from source"; the image sets `PERCHTAIL_INSTALL=docker`, the Helm chart `kubernetes`.
- **Latest release**: version, publication date and a **release notes** link, or "not known yet".
- **Last check**: when it ran, "couldn't check" with the error, or "off".
- With a newer release: "Version X is available" and a reminder to read its release notes first; otherwise "This is the latest release."
- **Check now** runs the check at once.
<!-- /private -->

## Rolling back

Don't use `alembic downgrade`: data an upgrade dropped can't come back. Restore the pre-upgrade backup with the previous version:

1. Stop PerchTail.
2. Put the previous version back: the previous image tag in `docker-compose.yml`, or the previous tag checked out and installed.
3. Restore the `pre-upgrade` backup ([backup-and-restore.md](backup-and-restore.md#rolling-back-an-upgrade)). On PostgreSQL, re-create the database empty first, then restore the pre-upgrade backup with the previous version.
4. Start PerchTail.

Changes since the upgrade are lost, but kept in the `before-restore` copy next to `DATA_DIR`. On Kubernetes, see [kubernetes.md](kubernetes.md#rolling-back-an-upgrade). To a release before 0.7.0: stop PerchTail, put the copy of `DATA_DIR` back and start the previous version. Agents never downgrade themselves: reinstall an older one by hand.

<!-- private -->
Migrations aren't undone with their data. What is lost: sources, rules, users, audit entries changed since; the restore leaves the `before-restore` copy. On Kubernetes the restore runs in a pod of its own while the Deployment is stopped. A release before 0.7.0 has no restore command, hence the copy of `DATA_DIR` made before the upgrade. Push agents upgraded in between stay on the newer version.
<!-- /private -->

## Upgrading to 1.0.0

- **Sessions unused for an hour end** (**End unused sessions after**, Settings → Sign-in security, 60 minutes on every install). 0 keeps the old behaviour.
- **MFA for every local account** stays off on upgraded installs; Settings → Sign-in security reminds you until a super admin turns it on.
- **A weak `CREDENTIAL_ENCRYPTION_KEY` stops PerchTail** (`CREDENTIAL_KEY_REFUSE_WEAK` defaults to `true`). If 0.7 warned about it (`startup.weak_credential_encryption_key` in the log, or "CREDENTIAL_ENCRYPTION_KEY is weaker than recommended." on the settings pages), rotate it with `python -m app.rotate_credential_key` before upgrading ([credential-key-rotation.md](credential-key-rotation.md), commands in [troubleshooting.md](troubleshooting.md#perchtail-doesnt-start-weak-credential-key)), or set `CREDENTIAL_KEY_REFUSE_WEAK=false` meanwhile. If your `.env` still sets `CREDENTIAL_KEY_REFUSE_WEAK=false`, remove the line once the key is strong.
- **Alert webhooks need `https://`** when created or changed. Existing `http://` ones keep sending, flagged in the alerts list and logged `alert.webhook_insecure`: move them to `https://` (a TLS proxy for HTTP-only receivers).
- **A `.zip` with more than 50,000 entries can't be read** ("This archive can't be read…"): split it, and [upgrade agents](#upgrading-push-agents) too.
- **At most 100 alerts per account**; one with more keeps them but can't add another.
- **Alerts stay on after the upgrade; new installs start with them off** (**Allow alerts**, Settings → Alerts, super admins only). The **Alerts** menu now shows only to super admins and roles with Manage alerts.
- **Everyone signs in again once**: with `SESSION_COOKIE_SECURE=true` the cookies are renamed `__Host-perchtail_session` and `__Host-perchtail_sso_state`. An SSO sign-in spanning the upgrade fails once (`sso.callback.state_cookie_mismatch`). Update proxy or monitoring rules that name the cookie.
- **Every API answer is `Cache-Control: no-store`**; static files are unchanged.
- **A YAML import setting `search_indexing_enabled` is refused**: remove the key ([bulk-import.md](bulk-import.md#format)).
- **Downloads and folder ZIPs never take a source's last connector slot**: with **At once on one source** at 8 (the default), an eighth download or folder ZIP at the same time from one source is answered 503 "This source is busy", keeping the last slot for listings, opens and Tail.
- **More source operations run at once by default**: **Listings and downloads at once** and **At once on one source** (Settings → Explorer and limits) default to 32 and 8 instead of 16 and 4 where the limits were never saved; **Downloads per user** stays at 2, as in 0.7. Saving the limits card stores all of its values, so if the page still shows 16, 4 and 2 after the upgrade, set 32, 8 and 2. The three limits now go up to 32, 16 and 8: a value saved above them is read as 32, 16 and 8 (logged once as `system_settings.value_clamped`), and the page shows that value. Scratch can now pass `SCRATCH_MAX_GB` by up to `concurrency_global × MAX_FETCH_MB` (64 GiB with the defaults instead of 32): give the scratch volume that room, or keep the old values ([sizing.md](sizing.md)).
- **The file-name index runs every 30 minutes** (**List each source's files every**, Settings → Source defaults) where the interval was never saved, instead of 15; the shortest interval is now 15 minutes, and a saved value below it is read as 15.
- **WinRM is deprecated**: WinRM sources keep working through 1.x and will be removed in a later major release; [move them](source-setup.md#moving-a-winrm-source) to the push agent, SMB or OpenSSH.
- **Temporary access starts off on every install**, upgraded or new, until a super admin turns on **Allow temporary access** (Settings → Sign-in security).
- **SQLite now uses a connection pool too**, sized by `DATABASE_POOL_SIZE` (10) and `DATABASE_MAX_OVERFLOW` (20), as PostgreSQL does ([configuration.md](configuration.md)).
- **PostgreSQL** is now supported; to move an existing SQLite installation, see [Moving from SQLite to PostgreSQL](#moving-from-sqlite-to-postgresql).

<!-- private -->
- Sessions: a session left unused for longer is no longer valid and its user signs in again; 0 keeps sessions until they expire.
- MFA: new installs require it of every local account; the setting is **Require MFA for local accounts**.
- Weak key: remove `CREDENTIAL_KEY_REFUSE_WEAK=false` once the key is rotated.
- Webhooks: the alerts list says under each such alert that its calls aren't encrypted; `alert.webhook_insecure` is a WARNING, once per call.
- Large `.zip`: refused when expanded, or when a file is opened or downloaded from it. An agent from before this release still lists the first 50,000 entries.
- Alerts: an account over 100 can add again once under 100.
- Cookies: `true` is the default. A browser's cookie from before the upgrade is ignored, so each user lands on the sign-in page at their next request; older sessions still expire as usual. Starting the SSO sign-in again works. With `SESSION_COOKIE_SECURE=false` nothing changes.
- `no-store`: a reverse proxy that cached API answers no longer does.
- `search_indexing_enabled` no longer exists since 0.7.
<!-- /private -->

## Upgrading to 0.7.1

Upgrade the server, then the agents. An `.env` copied from an older `.env.example` sets `LOG_QUIET_THIRD_PARTY=false`: delete the line. `true` is now the default and keeps the protocol libraries, whose `DEBUG` messages can include source content before redaction, at `INFO` ([configuration.md](configuration.md)). While it is `false`, PerchTail logs `logging.third_party_debug` at startup.

<!-- private -->
The same goes for a `perchtail.env`; setting the line to `true` works too. It matters with `LOG_LEVEL=DEBUG`; the libraries are SMB, SSH, WinRM and HTTP.
<!-- /private -->

## Upgrading to 0.7.0

0.7.0 changes more than a usual release; each item is one entry of its `### Upgrading` notes in [CHANGELOG.md](../CHANGELOG.md).

<!-- private -->
Except the closing note on redaction, which isn't one of those entries. Each item says what to do and where it is explained.
<!-- /private -->

### Before and during the upgrade

- **Back up first**; coming from before 0.7.0, copy `DATA_DIR` ([Before you upgrade](#before-you-upgrade)).
- **The audit log table is rebuilt**: slow on a large log, needs free disk for a second copy; rerun if interrupted ([Database migrations](#database-migrations)).
- **Alert webhook URLs are encrypted**, so the migration needs PerchTail's key and salt (the entrypoint and unit provide them). Alerts then show only the URL's scheme, host and port.
- **Test hooks are refused**: a deployment sets neither `PERCHTAIL_TEST_PATCH_MODULE` nor `PERCHTAIL_TEST_MODE` ([configuration.md](configuration.md#other-variables)).

<!-- private -->
- From 0.7.0 on, the backup is `python -m app.backup create --reason pre-upgrade`.
- The rebuild is so entry ids are never reused after a purge; the hash chain is unchanged.
- Editing an alert without typing a new URL keeps the stored one.
- `PERCHTAIL_TEST_PATCH_MODULE` is honoured only with `PERCHTAIL_TEST_MODE=true`, which only the end-to-end test server sets; set without it, PerchTail refuses to start, and the Docker image refuses both.
<!-- /private -->

### Network, reverse proxy and monitoring

- **`/healthz` and `/readyz` need authorization**: a local caller without proxy headers, the monitoring token, or an address in `PROBE_ALLOWED_NETWORKS`. Update load balancer and Kubernetes probes ([monitoring.md](monitoring.md#who-may-call-them)).
- **Set `TRUSTED_PROXIES`** behind a proxy in another container or host, or every client has the proxy's address (audit log, allowlists, and a lockout for everyone after five failures). A forwarded header from an untrusted peer logs `client_address.untrusted_forwarded_header` and sets `trusted_proxies_suspect: true` ([configuration.md](configuration.md#monitoring-and-reverse-proxy), [troubleshooting.md](troubleshooting.md#too-many-failed-login-attempts-try-again-later)).
- **uvicorn runs with `--no-proxy-headers`**: add it to an install from source's `ExecStart` ([install-from-source.md](install-from-source.md#6-run-it-as-a-service)).
- **`docker-compose.yml` publishes on `127.0.0.1` only**, read-only and with capabilities dropped; reach it through a TLS proxy, or use `"8080:8000"` to publish on every address ([README](../README.md#quick-start)).
- **`/docs`, `/redoc` and `/openapi.json` answer 404** unless `API_DOCS=true` ([configuration.md](configuration.md#keys-security-and-sessions)).

<!-- private -->
- The local caller is the Docker `HEALTHCHECK`. A probe without the token stops working until it sends it or its network is listed.
- `TRUSTED_PROXIES` decides whose `X-Forwarded-For` is believed; the sign-in lockout now also counts failures per client address. The default is loopback only. The warning is logged once, and `trusted_proxies_suspect` stays `true` in `/monitoring/health` until the next restart.
- With `--no-proxy-headers`, PerchTail alone reads `X-Forwarded-For`; the Docker image does it already.
- The compose file also sets `no-new-privileges` and drops every capability but the few the entrypoint needs. With your own compose file or `docker run`, the README lists the settings.
<!-- /private -->

### Sign-in and accounts

- **Administrators must use MFA**: super admins and roles with a global capability set it up at their first sign-in. SSO accounts aren't affected ([admin-guide.md](admin-guide.md#users)).
- **The first super admin's temporary password is no longer logged** but written to `DATA_DIR/initial-admin-password`; one logged earlier stays in old rotated logs ([README](../README.md#quick-start)).
- **SSO accounts lose any PerchTail password** (audited `user.password_cleared`, reason `sso_account`; [audit-events.md](audit-events.md#administration)).
- **The SSO issuer must be `https://`** and match the discovery document's `issuer` ([sso-setup.md](sso-setup.md#1-register-perchtail-as-an-oidc-client-at-your-idp)).
- **The identity provider must be on a public address** (`sso.login.discovery_failed` otherwise; [sso-setup.md](sso-setup.md#1-register-perchtail-as-an-oidc-client-at-your-idp)).
- **SSO accounts no mapping matches drop to No Access**: check every SSO user who should keep access is in a mapped group ([sso-setup.md](sso-setup.md#2-group-claim-to-role-mapping-optional)).
- **Only a super admin deletes or turns off the SSO provider**; other admins with **Manage SSO settings** manage only mappings within their authority ([sso-setup.md](sso-setup.md#2-group-claim-to-role-mapping-optional)).
- **A new SSO account takes its username from `email` only when `email_verified: true`** ([sso-setup.md](sso-setup.md#how-a-sign-in-maps-to-an-account)).

<!-- private -->
- MFA applies to local accounts; at the first sign-in after the upgrade they are taken to **Set up two-factor authentication** and can do nothing else until it is done, so each needs an authenticator app at hand.
- The password file is written by a fresh install; existing installs aren't affected, and a logged password stays until the rotated logs expire.
- The password cleared is one an admin's reset may have left on the SSO account.
- The endpoints the discovery document names must be `https://` too; the issuer match is exact, a trailing slash aside. A provider saved with an `http://` issuer stops signing in until changed; **Test connection** checks it.
- Not public means a private, loopback or link-local address.
- The drop happens at the account's next sign-in; check the groups before upgrading.
- The mappings such an admin manages are those whose role is within their authority.
- Existing accounts keep their usernames.
<!-- /private -->

### Roles, customers and grants

- **Manage sources is a capability of its own**: grants with `manage_rules` in roles with **Create new sources** get `manage_source`; adjust afterwards ([admin-guide.md](admin-guide.md#grant-capabilities)).
- **Only a super admin creates customers**; other roles see only the customers and folders their grants reach ([admin-guide.md](admin-guide.md#customers-and-folders)).
- **Duplicate grants are merged** (audited `role_grant.delete`, reason `duplicate_scope`): check those roles ([audit-events.md](audit-events.md#administration)).
- **Sources take their folder's customer** (audited `source.update`, reason `folder_customer`): check their grants ([admin-guide.md](admin-guide.md#customers-and-folders)).
- **Test connection and status checks need Manage sources** ([admin-guide.md](admin-guide.md#grant-capabilities)).
- **Only a super admin acts on other user or role admins** (reason `peer_admin`; [admin-guide.md](admin-guide.md#delegated-administrators)).

<!-- private -->
- Adjusting means taking `manage_source` off where a role should only edit rules, and giving it where a role should add sources.
- The roles concerned are those with **Create new sources**, which see and change only the customers and folders their grants reach.
- Duplicates are several grants of a role on the same customer, folder or source; the one with the lowest id is kept, and each deleted one is audited.
- A source saved in a folder with another customer, or none, gets the folder's; its id is in the migration log and the `source.update` has no user.
- A role with only **View** no longer sees **Test connection** nor can click a status to check it again; give `manage_source` to the grants that should keep it.
- Acting means resetting the password of, deactivating or changing the role of an account whose role has `manage_users` or `manage_roles`; others are refused, audited as `access.denied`.
<!-- /private -->

### Audit log

- **Audit retention is at least 90 days**, or `0` to keep entries forever: the migration raises a shorter retention to 90 and records it as a `system_settings.update`. Only a super admin can shorten it from now on ([admin-guide.md](admin-guide.md#retention)).
- **The audit chain is checked every day**: `AUDIT_INTEGRITY_CHECK_INTERVAL_DAYS` now defaults to 1 ([admin-guide.md](admin-guide.md#integrity)).

### Keys and backups

- **A weak `CREDENTIAL_ENCRYPTION_KEY` is warned about**: rotate it with `python -m app.rotate_credential_key` ([credential-key-rotation.md](credential-key-rotation.md)); from 1.0.0 it stops PerchTail ([configuration.md](configuration.md#keys-security-and-sessions)).
- **Scheduled backups are on for new installs** (every 24 hours); existing installs keep them off: turn them on in **Settings → Backups and updates → Backups** ([configuration.md](configuration.md#backups-card)).

<!-- private -->
The warning is in the log and at the top of the system settings pages (for example **Settings → Explorer and limits**). In 0.7, `CREDENTIAL_KEY_REFUSE_WEAK=true` refuses to start with a weak key; from 1.0.0 that is the default.
<!-- /private -->

### Sources, rules and archives

- **Push agents must be upgraded before their files can be read**, by hand for agents older than 0.7 ([Upgrading push agents](#upgrading-push-agents)).
- **Agents of 0.7+ can be upgraded from the portal**: the account must write to the binary's folder and the service must restart it ([agent/README.md](../agent/README.md#upgrades-from-the-portal)).
- **An agent checks `PERCHTAIL_BASE_PATH` at startup** and exits with code 1 if it is missing or unreadable (a restarting service loops): check it before upgrading ([agent/README.md](../agent/README.md#configuration)).
- **Links are judged by where they lead** on local, SSH and agent sources: a link to something the rules hide is no longer shown. Check rules where logs are reached through links ([source-setup.md](source-setup.md#principles-that-apply-to-every-protocol)).
- **Exclude rules ignore letter case on every source**, glob and `re:`; include rules are unchanged ([admin-guide.md](admin-guide.md#rules)).
- **SMB signing is a per-source setting**, still required by default ([source-setup.md](source-setup.md#4-protocol-version-and-auth)).
- **A WinRM source reads only drive paths**: change UNC or device paths, or use SMB ([source-setup.md](source-setup.md#base-path)).
- **A `.tar.gz` lists at most 50,000 entries**: split larger ones ([user-guide.md](user-guide.md#archives)).
- **Severity regexes use RE2** (at most 1000 characters); older patterns keep working until their pattern is changed ([admin-guide.md](admin-guide.md#severity-indicators)).

<!-- private -->
- Restarting means `Restart=always` with systemd, and a restart on exit for a Windows service.
- The agent stops when its folder doesn't exist, isn't a folder or can't be read by its account, with a message naming the problem.
- A link is a symbolic link, or a junction on a Windows agent; one to a hidden file or folder is neither listed nor read, even when its own name is visible.
- A source whose server can't sign can turn **Require signing** off.
- UNC is `\\server\share`, device paths are `\\?\` and `\\.\`; such a source stops being read. Use a drive path of the WinRM host, or read the share through an SMB source.
- Members past the first 50,000 can't be opened.
- An older severity pattern with lookaround, a backreference or more characters can still be switched off, given another level or switches, or deleted; only a change to its pattern must follow the new rules.
<!-- /private -->

### Search and alerts

- **The content index and the Search page are gone** (tables dropped; `SEARCH_INDEX_*` ignored, [configuration.md](configuration.md#other-variables); `search_indexing_enabled` in YAML refused from 1.0.0, [bulk-import.md](bulk-import.md#format)). File names are searched with the [file-name index](admin-guide.md#file-name-index).
- **Alerts read new lines live**, restarting at the end of each file; queries are plain text or a regular expression, so rewrite ones using `AND` or quotes ([admin-guide.md](admin-guide.md#creating-an-alert)).
- **Webhook calls changed shape**: each hit has `source_id`, `source_name`, `file_path`, `offset` and `line` instead of `line_number` and `snippet_html` ([admin-guide.md](admin-guide.md#webhook-calls)).

<!-- private -->
- Nothing of the content index can be kept. In 0.7 a YAML import setting `search_indexing_enabled` applies with a warning.
- `AND` and quotes were the full-text operators.
- Update receivers that read `snippet_html`.
<!-- /private -->

### Redaction

Redaction is new in 0.7.0 and off by default. Once a super admin turns it on (**Settings → Redaction**), it applies to every user, also to downloads while **Redact downloads too** is on (the default), and 0.7+ agents redact on their host ([redaction.md](redaction.md), [configuration.md](configuration.md#settings--redaction)).

<!-- private -->
So the upgrade changes nothing until it is turned on. Every user includes super admins; agents redact on their host on push-agent sources.
<!-- /private -->
