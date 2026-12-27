# Upgrading PerchTail

How to upgrade the server (Docker, Kubernetes or an install from source) and its push agents, what happens to the database, and how to roll back.

Related guides: [backup-and-restore.md](backup-and-restore.md), [configuration.md](configuration.md), [agent-service.md](agent-service.md), [troubleshooting.md](troubleshooting.md) and [install-from-source.md](install-from-source.md).

**Contents:** [Before you upgrade](#before-you-upgrade) · [Upgrading with Docker](#upgrading-with-docker) · [Upgrading on Kubernetes](#upgrading-on-kubernetes) · [Upgrading an install from source](#upgrading-an-install-from-source) · [Database migrations](#database-migrations) · [Confirming the version](#confirming-the-version) · [Maintenance mode](#maintenance-mode) · [A maintenance page on the reverse proxy](#a-maintenance-page-on-the-reverse-proxy) · [Moving from SQLite to PostgreSQL](#moving-from-sqlite-to-postgresql) · [Upgrading push agents](#upgrading-push-agents) · [The Updates card](#the-updates-card) · [One-click upgrade](#one-click-upgrade) · [Rolling back](#rolling-back) · [Upgrading to 1.1.0](#upgrading-to-110) · [Upgrading to 1.0.0](#upgrading-to-100) · [Upgrading to 0.7.1](#upgrading-to-071) · [Upgrading to 0.7.0](#upgrading-to-070)

Which releases still get fixes: [Support and end of life](../SECURITY.md#support-and-end-of-life).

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

## Upgrading with Docker

**From 1.0.x**, first replace your Compose file with this version's, with your changes carried over: a file from before 1.1.0 doesn't read `PERCHTAIL_IMAGE`, so the steps below would start the old version again ([Upgrading to 1.1.0](#upgrading-to-110)).

**If you use `docker-compose.postgres.yml`**, put `COMPOSE_FILE=docker-compose.postgres.yml` in `.env` before anything else, unless `.env` already names it there, so that every `docker compose` command in these guides reads that file. Without it, Compose reads `docker-compose.yml`, which starts PerchTail on an empty SQLite database, and the audit chain can then be reported as broken.

With the published image, the default of `docker-compose.yml` (`image: ${PERCHTAIL_IMAGE:-ghcr.io/quaresma870/perchtail:<version>}`):

```bash
# In the folder with docker-compose.yml:
# From 1.1.0 on; leave it out when upgrading from an earlier version
docker compose exec -u perchtail perchtail python -m app.maintenance on
docker compose exec -u perchtail perchtail python -m app.backup create --reason pre-upgrade
docker compose stop perchtail
# Set PERCHTAIL_IMAGE=ghcr.io/quaresma870/perchtail:<new version> in .env, then:
docker compose pull && docker compose up -d
docker compose logs -f perchtail
# Once /readyz names the new version (Confirming the version):
docker compose exec -u perchtail perchtail python -m app.maintenance off
```

With an image built from a checkout (`build: .`; `docker compose build` tags it with the `image` name):

```bash
# From 1.1.0 on; leave it out when upgrading from an earlier version
docker compose exec -u perchtail perchtail python -m app.maintenance on
docker compose exec -u perchtail perchtail python -m app.backup create --reason pre-upgrade
git fetch --tags && git checkout v<new version>
docker compose build
docker compose up -d
docker compose exec -u perchtail perchtail python -m app.maintenance off
```

[Maintenance mode](#maintenance-mode) keeps users out from before the backup until the new version answers, so nothing is written after the backup; the new container starts in maintenance, as the marker is in the `/data` volume.

Such an image has no signed agent binaries, so portal agent upgrades download them from GitHub ([AGENT_BINARIES_DIR](configuration.md#updates-and-agent-upgrades)).

On start, the container fixes the ownership of `/data`, drops root, moves a pre-0.5.0 data layout into `/data/db` (`python -m app.data_layout`), migrates the database (`python -m alembic upgrade head`) and starts PerchTail. The upgrade is done when the log shows `startup.complete` and `/readyz` answers with the new version ([Confirming the version](#confirming-the-version)); if the container stops instead, the log says why ([troubleshooting.md](troubleshooting.md)).

## Upgrading on Kubernetes

With the Helm chart: make a `pre-upgrade` backup with `kubectl exec`, then `helm upgrade` to the new chart version (from the OCI registry, the release asset or a checkout) with your own values file. The steps are in [kubernetes.md](kubernetes.md#upgrading), and rolling back in [kubernetes.md](kubernetes.md#rolling-back-an-upgrade).

## Upgrading an install from source

With the paths of [install-from-source.md](install-from-source.md):

```bash
PERCHTAIL_VERSION=X.Y.Z          # the new release
mkdir -p ~/perchtail-build && cd ~/perchtail-build
for f in "perchtail-$PERCHTAIL_VERSION-source.tar.gz" SHA256SUMS SHA256SUMS.sig; do
  curl -fsSLO "https://github.com/quaresma870/perchtail/releases/download/v$PERCHTAIL_VERSION/$f"
done
openssl pkeyutl -verify -pubin -inkey /opt/perchtail/agent/internal/agent/upgrade_signing_key.pub \
  -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig
sha256sum --ignore-missing -c SHA256SUMS
rm -rf "perchtail-$PERCHTAIL_VERSION" && tar -xzf "perchtail-$PERCHTAIL_VERSION-source.tar.gz"
(cd "perchtail-$PERCHTAIL_VERSION/frontend" && npm ci && npm run build)

# From 1.1.0 on; leave it out when upgrading from an earlier version
sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.maintenance on
sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.backup create --reason pre-upgrade
sudo systemctl stop perchtail
sudo rsync -a --chown=root:root --delete --exclude frontend/node_modules "perchtail-$PERCHTAIL_VERSION/" /opt/perchtail/
# From a release before 1.1.0 only: a Python 3.13 venv first (see "Upgrading to 1.1.0" below)
sudo /opt/perchtail-venv/bin/pip install --require-hashes -r /opt/perchtail/backend/requirements.txt
sudo systemctl start perchtail          # migrates on start
curl -s http://127.0.0.1:8000/readyz    # ready when it names the new version
sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.maintenance off
```

The release's source archive is checked before anything is installed: `openssl` checks the release key's signature over `SHA256SUMS` with the key of the version installed now, and `sha256sum` the archive against it. Both must print `OK` (`Signature Verified Successfully` for `openssl`); stop otherwise. A release signed with the reserve key verifies with `upgrade_signing_key_reserve.pub` next to it. The archive holds the release's code under `perchtail-<version>/`; the frontend is built from it. Releases before 1.1 have no source archive: for those, check out the tag in a clone as [install-from-source.md](install-from-source.md) does.

`systemctl start` migrates the database first (the unit's `ExecStartPre`). To migrate by hand, with PerchTail stopped:

```bash
sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m alembic upgrade head
```

In a development checkout, run `python -m alembic upgrade head` in `backend/` with PerchTail's environment. Check `sudo journalctl -u perchtail` for `startup.complete`, then [confirm the version](#confirming-the-version).

## Confirming the version

Once ready, `GET /readyz` names the version that runs, so you can tell the new version took over and not a container or service left from before. It answers a caller on the same host without the monitoring token ([monitoring.md](monitoring.md#who-may-call-them)):

```bash
# Docker, in the folder with docker-compose.yml:
docker compose exec perchtail python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/readyz').read().decode())"

# Kubernetes:
kubectl -n perchtail exec deploy/perchtail -- python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/readyz').read().decode())"

# Install from source, on the PerchTail host:
curl -s http://127.0.0.1:8000/readyz
```

The answer is `{"status":"ready","version":"<new version>"}`. A `503` names what isn't ready yet; an older version means the previous one still runs. Before 1.1.0 the answer has no version: after rolling back to an earlier one, check **Settings → Backups and updates → Updates → Running**.

## Maintenance mode

While maintenance mode is on, PerchTail answers every request with `503` and `Retry-After: 5`, pauses its scheduled jobs (alerts, index passes, backups, purges), and sends every signed-in user to a page that says only "PerchTail is under maintenance." within 10 seconds. The page reloads by itself once maintenance is over, and the files open in the viewer reopen, read again from their sources with the rules and permissions of then: a file opened from its end opens from its end again, and Tail goes on from the current end. Nothing of their content is kept meanwhile. `/healthz`, `/readyz`, `/metrics` and `/monitoring/health` keep answering; `/readyz` stays ready.

Turn it on before an upgrade by hand and off once the new version answers, as the steps above do; it keeps users out from before the backup until the new version runs, so nothing is written after the backup. It is kept in `DATA_DIR` (`maintenance.json`), so it outlasts a restart, a container swap and a version change: the new version starts in maintenance until someone turns it off.

- **From Settings**: **Settings → Backups and updates → Maintenance mode** (super admins), with your password and authentication code.
- **From the command line**, with PerchTail running or stopped, as PerchTail's user (it refuses root):

  ```bash
  # Docker:
  docker compose exec -u perchtail perchtail python -m app.maintenance on|off|status
  # Kubernetes:
  kubectl -n perchtail exec deploy/perchtail -- python -m app.maintenance on|off|status
  # Install from source:
  sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
    -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
    /opt/perchtail-venv/bin/python -m app.maintenance status
  ```

  `status` prints `on (via settings|cli, since …)` and exits 0, or `off` and exits 4 (3 while an upgrade is in progress). A change made with the command counts within a second.

While it is on, nobody signs in, locally or with SSO: the sign-in page shows only the maintenance page, and a sign-in request gets the same `503` whatever the name, before the password is checked. When a super admin turns it on in Settings, that browser session, and only that one, keeps working: under the maintenance page it sees the state, makes a backup (**Back up now…**) and turns maintenance off, each with the password and authentication code; every other session, also another one of the same super admin or of another super admin, gets the maintenance page. Turned on with the command, no session keeps working: make the backup with `python -m app.backup create` ([backup-and-restore.md](backup-and-restore.md)) and turn it off with `python -m app.maintenance off` on the host. If the session that turned it on ends (signing out, the session lifetime or the idle limit), nobody gets back in through the web until maintenance is turned off with `python -m app.maintenance off`; the maintenance page itself doesn't count as use of the session. Push agents are disconnected while it is on and reconnect on their own once it is off. Turning it on and off is audited as `system.maintenance_started` and `system.maintenance_ended` ([audit-events.md](audit-events.md)).

## A maintenance page on the reverse proxy

While the container or service is swapped, PerchTail doesn't answer, and a browser that opens or reloads a page gets the proxy's error. A page already open treats that error as "still in maintenance". For the others, the proxy can serve a static page with the same text, but only for errors of its own, when it can't reach PerchTail: PerchTail's own `503` answers (maintenance mode, a busy source) are JSON with `Retry-After` that the web interface reads, and must reach it unchanged.

Save the page as `perchtail-maintenance.html` where the proxy serves files from:

```html
<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>PerchTail</title><meta http-equiv="refresh" content="10"></head>
<body><p>PerchTail is under maintenance.</p><p>This page reloads by itself when it's back.</p></body>
</html>
```

nginx: `error_page` without `proxy_intercept_errors`, so that it applies only to the errors nginx makes itself (PerchTail refused or timed out):

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    error_page 502 503 504 /perchtail-maintenance.html;
}
location = /perchtail-maintenance.html {
    root /var/www/perchtail;
    internal;
}
```

Caddy: `handle_errors` runs only for Caddy's own errors, not for the answers of the upstream:

```caddy
perchtail.example.com {
    reverse_proxy 127.0.0.1:8080
    handle_errors 502 503 504 {
        rewrite * /perchtail-maintenance.html
        file_server {
            root /var/www/perchtail
        }
    }
}
```

Traefik: the `errors` middleware also replaces the upstream's answers, so the example takes only `502` and `504`, which PerchTail's maintenance never sends; with the Docker provider a stopped container takes its router away (a `404`), so a second router with a low priority serves the page for the same rule:

```yaml
http:
  routers:
    perchtail:
      rule: Host(`perchtail.example.com`)
      service: perchtail
      middlewares: [perchtail-maintenance]
    perchtail-down:
      rule: Host(`perchtail.example.com`)
      priority: 1
      service: maintenance-page
  middlewares:
    perchtail-maintenance:
      errors:
        status: ["502", "504"]
        service: maintenance-page
        query: /perchtail-maintenance.html
  services:
    perchtail:
      loadBalancer:
        servers: [{ url: "http://127.0.0.1:8080" }]
    maintenance-page:
      loadBalancer:
        servers: [{ url: "http://127.0.0.1:8081" }]  # serves perchtail-maintenance.html
```

The Helm chart and `docker-compose.yml` don't change for this.

## Database migrations

- **PerchTail doesn't migrate by itself**: the Docker entrypoint and the systemd unit run `alembic upgrade head` first. Started another way, run it yourself.
- **One process per `DATA_DIR`**: the migration refuses to run while PerchTail runs (`startup.instance_lock_held`); on PostgreSQL it also takes the database's own lock, so it refuses while any PerchTail uses that database. Stop PerchTail first.
- **An older version refuses a database a newer one migrated** (`startup.database_newer_than_app`), changing nothing: run the newer version, or [roll back](#rolling-back).
- **An interrupted upgrade is fixed by running it again**; a half-done table rebuild is finished without losing rows ("An interrupted rebuild of table ... was finished"). "Table ... is missing" stops it. If it still fails, roll back and report the error.
- **Migrations can drop tables, rewrite rows or rebuild a table** (slow on large tables, with free disk needed for a second copy): read the `### Upgrading` notes.

## Moving from SQLite to PostgreSQL

`python -m app.migrate_database` copies a SQLite installation (everything, audit chain and encrypted secrets included) into an empty PostgreSQL database, in one transaction checked before it commits. The SQLite file is only read.

### Before you start

- **Upgrade first** and start PerchTail once on SQLite: only a database at this version's revision is copied.
- **Make a backup** and `verify` it ([backup-and-restore.md](backup-and-restore.md)): `docker compose exec -u perchtail perchtail python -m app.backup create`. Keep it with the SQLite file while you may go back: backups restore only on the engine they were made on.
- **Create the database**: empty, PostgreSQL 18+, UTF8, owned by PerchTail's role, which must be able to create the `pg_trgm` extension ([configuration.md](configuration.md#postgresql)): `CREATE DATABASE perchtail OWNER perchtail ENCODING 'UTF8' LOCALE_PROVIDER builtin BUILTIN_LOCALE 'C.UTF-8' TEMPLATE template0;`. Plan room for the whole database.
- **Check the audit chain**: **Settings → Audit log → Verify now**; record known breaks with **Mark as known**. Any other break blocks the migration.
- **Keep `DATA_DIR`** (salt, SSH host keys) and the same `CREDENTIAL_ENCRYPTION_KEY`.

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

### Checking it

Start PerchTail (`startup.complete` in the log). Then check that **Settings → Audit log** shows `database.migrate` and no integrity problem; sign in (local and SSO), open a file on a source of each protocol, and search a file name; make and `verify` a backup ([backup-and-restore.md](backup-and-restore.md#postgresql)). Keep the SQLite file and its backup until you won't go back.

### Going back

The SQLite file wasn't changed: stop PerchTail, remove `DATABASE_URL` from `.env` (or point it at the SQLite file again), and start PerchTail. Everything done on PostgreSQL in between (sources, rules, users, audit entries) isn't in the SQLite file and is lost.

## Upgrading push agents

Agents aren't upgraded with the server, and only ever to the server's version: upgrade the server first. Older agents keep connecting and are flagged as outdated in **Settings → Agents**.

From 0.7, files are read only from agents of 0.7 or later. Older agents can be browsed, but opening, Tail, downloads and archives are refused (409, "This source's agent must be updated before its files can be read…", audited `agent_update_required`) and alerts wait, until they are upgraded [by hand](#by-hand). Plan it right after the server.

### By hand

Required once for agents older than 0.7; possible for any agent.

1. Download `perchtail-agent-<version>-<os>-<arch>` (Linux amd64 or arm64, Windows amd64), `SHA256SUMS` and `SHA256SUMS.sig` from the [GitHub release](https://github.com/quaresma870/perchtail/releases), and check them as in [agent/README.md](../agent/README.md#download).
2. Stop the agent's service, replace its binary with the new one (keep the same file name and location), and start the service again. On Linux, make the new file executable (`chmod 755`).
3. Check in **Settings → Agents** that the agent reconnected with the new version.

[agent-service.md](agent-service.md) describes the service on each system.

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

## The Updates card

**Settings → Backups and updates → Updates** (super admins) says when a release is out and how to install it; PerchTail never upgrades itself. Once a day (unless switched off or `UPDATE_CHECK=false`) it asks the GitHub releases API for the latest release, sending nothing about the installation; pre-releases are never offered. It shows **Running** (version and install method, from `PERCHTAIL_INSTALL`), **Latest release** with its notes, **Last check** (errors log `update_check.failed`), the upgrade steps when a newer release exists, and **Check now**.

The steps shown for Docker:

```text
# In the folder with docker-compose.yml:
docker compose exec -u perchtail perchtail python -m app.maintenance on
docker compose exec -u perchtail perchtail python -m app.backup create --reason pre-upgrade
docker compose stop perchtail
# Set PERCHTAIL_IMAGE in .env to:
#   ghcr.io/quaresma870/perchtail:<version>
docker compose pull && docker compose up -d
# Once /readyz names the new version:
docker compose exec -u perchtail perchtail python -m app.maintenance off
```

They assume `docker-compose.yml` uses the published image, its default. If you build from a checkout (`docker compose build`), follow [Upgrading with Docker](#upgrading-with-docker) instead.

The steps shown on Kubernetes, with a link to [kubernetes.md](kubernetes.md#upgrading):

```text
# Maintenance mode, then a backup to roll back to:
kubectl -n <namespace> exec deploy/perchtail -- python -m app.maintenance on
kubectl -n <namespace> exec deploy/perchtail -- python -m app.backup create --reason pre-upgrade
# With the values file you installed with:
helm upgrade perchtail oci://ghcr.io/quaresma870/charts/perchtail --version <version> -n <namespace> -f <your values file> --set image.digest=sha256:<digest>
# Wait for the new pod; /readyz then names the new version:
kubectl -n <namespace> rollout status deploy/perchtail
kubectl -n <namespace> exec deploy/perchtail -- python -m app.maintenance off
# Optional, check the image and the chart yourself (docs/verifying-releases.md):
#   cosign verify ghcr.io/quaresma870/perchtail@sha256:<digest> --certificate-oidc-issuer ...
#   gh attestation verify oci://ghcr.io/quaresma870/charts/perchtail:<version> --repo quaresma870/perchtail
```

The digest is the one the release signed: once a newer release is known, PerchTail downloads its `perchtail-image.json` and `perchtail-image.json.sig` from the release on GitHub and checks the signature with the release keys it carries, the same keys the push agents trust ([verifying-releases.md](verifying-releases.md#the-signed-image-manifest)). It does this once per release and logs `update_check.manifest_verified` or `update_check.manifest_unverified`. When the check fails, or GitHub's release downloads can't be reached, the card shows the steps without `image.digest` and the cosign lines, and says "Couldn't verify the release from here: check it as in Verifying releases."

Every set of steps turns [maintenance mode](#maintenance-mode) on before the backup and off once the new version answers. The steps shown for an install from source follow [Upgrading an install from source](#upgrading-an-install-from-source), with the paths of [install-from-source.md](install-from-source.md) and `pip install --require-hashes`; adjust them if your paths differ.

## One-click upgrade

With an updater installed, a super admin can upgrade the server from **Settings → Backups and updates → Updates** with **Upgrade now**. PerchTail itself never replaces its own version: the updater, a small service installed apart from PerchTail, is the only one that can, and PerchTail only ever tells it which version to install. The updater's API and what it checks are in [updater.md](updater.md).

### Turning it on

**Upgrade now** appears only when all three hold:

1. An updater is set up: `UPDATER_URL`, with `UPDATER_TOKEN` or `UPDATER_TOKEN_FILE` ([configuration.md](configuration.md#updates-and-agent-upgrades)). Only the operator can set this.
2. A super admin turned on the switch next to it (off by default). An admin who manages system settings but isn't a super admin can't change it.
3. `ONE_CLICK_UPGRADE=off` isn't set on the server. With it, the switch is shown off and locked whatever was saved, and the upgrade can't be started; removing the variable brings back what was saved.

Without an updater, or with the switch off, the card shows the steps by hand as before and says which of the three is missing.

### What happens

1. **Prechecks**, each shown with ✓ or ✗: the three conditions above; the updater answers, upgrades this kind of install, and isn't out of date; the updater supports this install (on Kubernetes, a Helm release that isn't managed by GitOps: otherwise it says "This install wasn't made with Helm: upgrade it as described in the Kubernetes guide.", "This install is managed by GitOps: upgrade it through your repository." or "The updater doesn't recognize this install's layout."), and the updater can tell which version runs, which it reads from the running image, never from PerchTail (on Docker, the image it installed last, as its signed state file records it, or the image's `org.opencontainers.image.version` label, which published images carry; otherwise "The updater can't tell which version this install runs: upgrade it by hand."); the updater can start another upgrade today (at most 5 in 24 hours); the version is the latest final release, of the same major version and newer than this one; no other upgrade runs; no restore waits to be recorded; maintenance mode is off; `BACKUP_DIR` has room for twice the larger of the last backup and the database; with SQLite, the database's disk has room for its size again; the last audit chain check passed.
2. **The request**: **Start upgrade** asks for the password and authentication code again, checks everything again and asks the updater to prepare the version. It is audited as `system.upgrade_requested`.
3. **Preparing**: the updater checks the release's signatures and downloads it while PerchTail keeps serving. A failure here changes nothing.
4. **Maintenance and backup**: once the updater is ready, PerchTail turns on [maintenance mode](#maintenance-mode) (signed-in users see the maintenance page within 10 seconds), pauses its scheduled jobs, lets running requests finish for up to 30 seconds, makes a `pre-upgrade` backup and writes `upgrade-in-progress.json` in `DATA_DIR`. If the backup fails, maintenance ends and the attempt is dropped.
5. **The switch**: the updater stops PerchTail and starts the new version on the same data; its entrypoint migrates the database. On Kubernetes it runs `helm upgrade` of PerchTail's release instead.
6. **The health check**: the new version must answer `/readyz` in time, running the image of the verified digest. It starts in maintenance and leaves it once the updater says the upgrade succeeded (`system.upgrade_succeeded`).
7. **Rollback**: if the new version doesn't start or isn't ready in time, the updater starts the previous version again, which restores the `pre-upgrade` backup before it starts (`system.upgrade_rolled_back`). If that fails too, follow [Rolling back](#rolling-back).

Only the session that asked for the upgrade sees its progress and can cancel it, up to the moment PerchTail is stopped; every other user sees the maintenance page and nobody can sign in. An attempt left before PerchTail was stopped (PerchTail restarted in between, or the updater didn't hear the cancel after a failed backup) is cancelled on the updater the next time a super admin opens the Updates card or the upgrade dialog, and shows as failed (`interrupted`); the upgrade can then be asked for again. The last result stays on the card. `/metrics` has `perchtail_upgrade_in_progress` and `perchtail_upgrade_last_result_timestamp_seconds{result}`.

### One-click upgrade with Docker

The updater for Docker Compose is the `perchtail-updater` service of `docker-compose.updater.yml`, an overlay of `docker-compose.yml` or `docker-compose.postgres.yml`. It is the only container with the Docker socket; PerchTail keeps none.

The Compose files come from the version you run, and must be those of 1.1.0 or later: `docker-compose.updater.yml` and a `docker-compose.yml` (or `docker-compose.postgres.yml`) that takes its image from `PERCHTAIL_IMAGE`. If you installed from a clone of the repository, check out that version's tag: `git fetch --tags && git checkout v<version>`. If you only have the files, download them from the tag, e.g. `curl -fsSLO https://raw.githubusercontent.com/quaresma870/perchtail/v<version>/docker-compose.updater.yml`, and the same for your main Compose file; if you changed yours, compare it with the downloaded one first and carry your changes over.

To set it up, once, in the folder with your Compose file:

```bash
# The token PerchTail and the updater share; keep it as secret as CREDENTIAL_ENCRYPTION_KEY.
mkdir -p -m 700 secrets
openssl rand -base64 32 > secrets/updater_token
chmod 644 secrets/updater_token
# The updater rewrites the PERCHTAIL_IMAGE line of .env: let its group write the file.
sudo chgrp 65532 .env && sudo chmod g+rw .env
# The running image by digest, the socket's group and the overlay, in .env
# (docker-compose.postgres.yml:docker-compose.updater.yml if you use that file):
docker compose images perchtail          # note the running version, then:
docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/quaresma870/perchtail:<that version>
# It prints ghcr.io/quaresma870/perchtail@sha256:...: use it as it is.
cat >> .env <<EOF
PERCHTAIL_IMAGE=<what it printed>
DOCKER_SOCKET_GID=$(stat -c %g /var/run/docker.sock)
COMPOSE_FILE=docker-compose.yml:docker-compose.updater.yml
EOF
docker compose up -d
```

Then a super admin turns on the switch under **Settings → Backups and updates → Updates** ([Turning it on](#turning-it-on)).

On **Upgrade now**, the updater finds the PerchTail container of its own Compose project (by the `com.docker.compose.project` and `com.docker.compose.service` labels), stops it with its `stop_grace_period`, renames it `<name>-previous` and starts a copy of it on the new image, by digest: the same environment, labels, volumes, networks, secrets, ports, restart policy and security options; only the image changes, with that image's own defaults. Once the new version answers `/readyz` with its version (within `PERCHTAIL_UPDATER_READY_TIMEOUT`, [updater.md](updater.md#configuration)), the updater removes the previous container and writes `PERCHTAIL_IMAGE=ghcr.io/quaresma870/perchtail@sha256:<digest>` in `.env`, so the next `docker compose up -d` keeps the new version. Otherwise it removes the new container, gives the previous one its name back and starts it; its entrypoint restores the `pre-upgrade` backup first. On PostgreSQL it does the same; it never touches the `postgres` service, and the backup and the restore are PerchTail's.

A later `docker compose up -d` may re-create the PerchTail container once with the same image, because Compose's hash of its configuration differs from the copy's; the data isn't affected.

Each upgrade makes a `pre-upgrade` backup in `BACKUP_DIR` about the size of the database (the last 3 are kept, older ones deleted as a new one is made), and the `backup_space` precheck counts it. Each rollback also leaves the data as it was before the restore next to `DATA_DIR`, in the same volume, as `db.before-restore-<time>` (`DATA_DIR` is `/data/db` in the image); PerchTail never deletes it. Delete those copies, and backups you no longer need, once you are sure you won't need them.

To turn the one-click upgrade off, set `ONE_CLICK_UPGRADE=off` in `.env`, or take `docker-compose.updater.yml` out of `COMPOSE_FILE` and run `docker compose up -d --remove-orphans`.

Docker Swarm, Podman, `docker run` without Compose and a Compose project with more than one PerchTail container keep the steps by hand ([Upgrading with Docker](#upgrading-with-docker)): the updater refuses them with `unsupported_layout`.

### One-click upgrade with Kubernetes

On an install made with the Helm chart, the updater is the `perchtail-updater` chart, a second release in PerchTail's namespace, and PerchTail's chart takes two values to reach it (`updater.url`, `updater.existingSecret`). Its pod and not PerchTail's has the rights to run `helm upgrade` and `helm rollback` of PerchTail's release, in that namespace only. The steps, what it can do, GitOps (refused: such an install keeps the steps by hand) and how to upgrade the updater itself are in [kubernetes.md](kubernetes.md#one-click-upgrade). The switch and the rollback are `helm upgrade` and `helm rollback` ([updater.md](updater.md#kubernetes)); the `pre-upgrade` backup, the maintenance mode and the restore at the previous version's start are the same as with Docker. The `pre-upgrade` backup is in the data volume (`/data/backups`), and a rollback leaves the data as it was before the restore next to the database, as `db.before-restore-<time>`, in the same volume.

## Rolling back

Don't use `alembic downgrade`: data an upgrade dropped can't come back. Restore the pre-upgrade backup with the previous version:

1. Stop PerchTail.
2. Put the previous version back: the previous image in `PERCHTAIL_IMAGE` in `.env` (or in `docker-compose.yml` if yours names the image itself), or the previous tag checked out and installed.
3. Restore the `pre-upgrade` backup with the previous version ([backup-and-restore.md](backup-and-restore.md#rolling-back-an-upgrade)). On PostgreSQL, add `--replace-newer-schema` when the new version has already migrated the database (the restore otherwise refuses it, naming the option); from a version before 1.1, which doesn't have the option, re-create the database empty first. With Docker Compose, PerchTail is stopped, so list the backups with `docker compose run --rm --no-deps -u perchtail --entrypoint python perchtail -m app.backup list`. With the Compose PostgreSQL service, once that list shows the backup, re-create the database with `docker compose exec postgres dropdb -U perchtail perchtail` and `docker compose exec postgres createdb -U perchtail perchtail`.
4. Start PerchTail.

Changes since the upgrade are lost, but kept in the `before-restore` copy next to `DATA_DIR`. On Kubernetes, see [kubernetes.md](kubernetes.md#rolling-back-an-upgrade). To a release before 0.7.0: stop PerchTail, put the copy of `DATA_DIR` back and start the previous version. Agents never downgrade themselves: reinstall an older one by hand.

On Kubernetes, if the updater's state was reset (`UPDATER_RESET_STATE`) while a rollback of the one-click upgrade was under way, the updater leaves the release as it is and logs `updater.state_reset_pending_rollback` with the pending revision and, when Helm's history names it, the revision that rollback was going back to (`target_revision`). Read the release's history (`helm history <release> -n <namespace>`), check that this revision runs the version from before the upgrade, and roll back to it by hand (`helm rollback <release> <revision> -n <namespace>`); its entrypoint restores the `pre-upgrade` backup as in an automatic rollback ([updater.md](updater.md#the-state-file)).

## Upgrading to 1.1.0

1.1.0 carries security fixes: upgrade the server, then the push agents. What can stop something from working comes first.

**The steps, from 1.0.x**: `python -m app.maintenance` is new in 1.1.0. Leave out the `maintenance on` step, and make the backup when nobody is working: what is changed after it is lost if you roll back. With Docker Compose, a `docker-compose.yml` from before 1.1.0 doesn't read `PERCHTAIL_IMAGE`: keep a copy of yours, get this version's file (`curl -fsSLO https://raw.githubusercontent.com/quaresma870/perchtail/v1.1.0/docker-compose.yml`; or, in a clone, put yours back with `git checkout -- docker-compose.yml`, then `git fetch --tags && git checkout v1.1.0`) and carry your changes over, or change the image in yours. If yours is `docker-compose.postgres.yml`, that is the file to put back and to get, and `.env` must name it in `COMPOSE_FILE` ([Upgrading with Docker](#upgrading-with-docker)); with `docker-compose.yml` and a `DATABASE_URL` of your own, the file to get is still `docker-compose.yml`.

### Installs from source: Python 3.13

PerchTail 1.1.0 runs on Python 3.13 instead of 3.12. The Docker image and the Helm chart bring it with them: nothing to do there.

An install from source needs a virtual environment with Python 3.13 before the upgrade's `pip install`. Ubuntu 24.04 has no Python 3.13 package: get uv as in [install-from-source.md](install-from-source.md#1-prerequisites) (`UV` names its binary), then, in the [upgrade steps](#upgrading-an-install-from-source), between `rsync` and `pip install`, move the old environment aside and create the new one:

```bash
sudo mv /opt/perchtail-venv /opt/perchtail-venv-3.12
sudo UV_PYTHON_INSTALL_DIR=/opt/perchtail-python "$UV" python install 3.13
sudo UV_PYTHON_INSTALL_DIR=/opt/perchtail-python "$UV" venv --seed --python 3.13 /opt/perchtail-venv
```

To [roll back](#rolling-back), put the old one back first (`sudo rm -rf /opt/perchtail-venv && sudo mv /opt/perchtail-venv-3.12 /opt/perchtail-venv`). Delete `/opt/perchtail-venv-3.12` once 1.1.0 runs as it should.

### SMB sources on Samba

SMB sources need nothing on Windows. A Samba server that negotiates SMB 3.1.1 must answer FileNormalizedNameInformation on the files PerchTail opens; one that doesn't now reads nothing, with an error that says so ([source-setup.md](source-setup.md#4-protocol-version-and-auth)). Before you upgrade, update such a server or plan to reach the host with the [push agent](agent-service.md); after it, open a file on each Samba source.

### WinRM sources

Sources over a WinRS shell (no JEA endpoint): each read, each Tail poll included, now runs `Add-Type` on the host, which compiles a small C# type there to check the file it opened. Nothing is installed, but a host where that can't run (`Add-Type` not allowed, or the C# compiler or the account's `%TEMP%` folder blocked by AppLocker, WDAC or an antivirus) can't read files over WinRS any more after the upgrade; make sure it can, or move the source to the [push agent](agent-service.md), an SMB share or OpenSSH ([source-setup.md](source-setup.md#moving-a-winrm-source)). The compilation takes about half a second per read, so Tail on such a source is slower; the push agent is recommended.

Sources behind the read-only JEA endpoint: the role's functions now check, on each file they open, that it is the path asked for, and they say when a path asked for as a file is a folder, which PerchTail then audits as `not_a_file`. A registered endpoint keeps the role it was registered with, so on each such host, as an administrator, run `Register-PerchTailJea.ps1` again from this version's [`docs/examples/jea`](examples/jea) with the same `-Group`, `-Roots` and `-Name` ([source-setup.md](source-setup.md#2-create-a-dedicated-account)). `Get-Module -ListAvailable PerchTail.Jea` then shows version 1.1.0. The new role also runs `Add-Type`, once, when the endpoint loads: where AppLocker, WDAC or an antivirus blocks it, the source can't read files once the role is registered again, so allow it first or move the source ([source-setup.md](source-setup.md#moving-a-winrm-source)). Until then the endpoint works as before, without that check.

### Push agents

Push agents that redact on their host must be upgraded to 1.1.0 right after the server: a 1.1.0 server shows content redacted on an agent only when the agent names the version of the redaction engine it ran, which agents before 1.1.0 don't. Until then, opening, Tail and downloads of a source with redaction on fail with "The content couldn't be redacted on the agent, so it isn't shown", and its alerts wait where they are; sources without redaction aren't affected. Upgrade them from [Settings → Agents](#from-the-portal) or [by hand](#by-hand).

Upgrade the other agents too: they get this version's checks of archives and names only then, and say the total size of a file being opened.

### Archives and file names

- **A `.zip` whose entries overlap**, or whose member's own header names another member, is refused as unreadable ("This archive can't be read…", 409 `archive_unreadable`). A well-formed archive never does that: make such a file again with another tool ([admin-guide.md](admin-guide.md#archives-and-large-folders)).
- **Windows reserved names** (`aux.log`, `con.txt`, `NUL`…) are refused on every SMB and WinRM source and every push agent on Windows, a Samba share served from Linux included: such a file can't be opened, followed or downloaded, and a folder ZIP leaves it out. Rename it on the source, or read it over SSH.
- **SSH folders where files are created or removed all the time** can now answer "Not found on the source" when they change during three listings in a row: try again ([troubleshooting.md](troubleshooting.md#ssh--sftp)).

### Administrators and accounts

- **Delegated administrators**: only a super admin now changes, deletes or changes the grants of a role with **Manage users** or **Manage roles** while an account holds it, and changes anything on another account with such a role (name, email address and reactivation included). Others are refused, audited as `access.denied` with the reason `peer_admin`. Have a super admin make those changes ([admin-guide.md](admin-guide.md#delegated-administrators)).
- **Usernames**: a new local account takes at most 40 characters, `INITIAL_ADMIN_USERNAME` included (a longer one stops a first start). Existing accounts keep theirs and SSO accounts keep their email address, but a sign-in takes at most 254 characters: replace a local account whose username is longer with a new one before you upgrade.
- **Session length**: `SESSION_TTL_HOURS` is now read as 1 to 720 hours; a value outside is taken as the nearest of the two.

### Monitoring, reports and logs

- **Alerts on the age of the last backup**: the `backup` job's last success (`last_success_age_seconds`, `perchtail_job_last_success_timestamp_seconds`) is now the last scheduled backup made, not the last check of the schedule, so its age reaches the backup interval, and keeps growing while scheduled backups are off. Raise your own alerts' threshold above the interval ([monitoring.md](monitoring.md)). The time kept from before the upgrade is only right from the first scheduled backup on.
- **Reports and SIEM rules on the audit log** see fewer entries of failed sign-ins: one a minute for a locked address (`user.login_throttled` with `scope` `address`), failures of one IPv6 /64 folded together, and at most 20 SSO callback failures a minute in each of two groups. Add `similar_events_folded` and `failures_over_limit`, or count the application log's lines, which still has one per attempt. They see more `access.denied`: an id that doesn't exist is recorded with the reason `not_found` where one out of reach already was. Two refused role changes now have the reasons `own_role` and `super_admin_role` instead of a sentence ([audit-events.md](audit-events.md)).
- **Standard output holds only JSON lines**: the web server's own lines, its access log included, used to be plain text. Update whatever parses them ([log-shipping.md](log-shipping.md)). The access lines now also go to `LOG_DIR/perchtail.log`, which fills faster.
- **Outbound traffic**: once per new release, the update check also downloads its signed image manifest from `github.com`, which redirects to `objects.githubusercontent.com` or `release-assets.githubusercontent.com`; allow them if you filter outbound traffic.

### Docker Compose, Kubernetes and imports

- **Docker Compose**: this version's `docker-compose.yml` and `docker-compose.postgres.yml` name the published image next to `build: .`, so `docker compose up` starts that image, or the one `PERCHTAIL_IMAGE` names in `.env`. To keep running an image built from your checkout, run `docker compose build` before it ([Upgrading with Docker](#upgrading-with-docker)).
- **Kubernetes**: nothing changes unless you install the `perchtail-updater` chart. If you do, PerchTail's startup probe and the updater's `readyTimeout` must cover the migrations and, after a rollback, the restore of the backup, and a later `helm upgrade --reuse-values` by hand keeps the image the updater pinned ([kubernetes.md](kubernetes.md#one-click-upgrade)).
- **YAML imports** with aliases (`*name`) are refused, and a file holds at most 5000 folders, nested at most 32 deep ([bulk-import.md](bulk-import.md#how-an-import-works)).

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
- **WinRM is deprecated**, as the protocol itself makes reads slow: WinRM sources keep working through 1.x and will be removed in a later major release; [move them](source-setup.md#moving-a-winrm-source) to the push agent, SMB or OpenSSH.
- **Temporary access starts off on every install**, upgraded or new, until a super admin turns on **Allow temporary access** (Settings → Sign-in security).
- **SQLite now uses a connection pool too**, sized by `DATABASE_POOL_SIZE` (10) and `DATABASE_MAX_OVERFLOW` (20), as PostgreSQL does ([configuration.md](configuration.md)).
- **PostgreSQL** is now supported; to move an existing SQLite installation, see [Moving from SQLite to PostgreSQL](#moving-from-sqlite-to-postgresql).

## Upgrading to 0.7.1

Upgrade the server, then the agents. An `.env` copied from an older `.env.example` sets `LOG_QUIET_THIRD_PARTY=false`: delete the line. `true` is now the default and keeps the protocol libraries, whose `DEBUG` messages can include source content before redaction, at `INFO` ([configuration.md](configuration.md)). While it is `false`, PerchTail logs `logging.third_party_debug` at startup.

## Upgrading to 0.7.0

0.7.0 changes more than a usual release; each item is one entry of its `### Upgrading` notes in [CHANGELOG.md](../CHANGELOG.md).

### Before and during the upgrade

- **Back up first**; coming from before 0.7.0, copy `DATA_DIR` ([Before you upgrade](#before-you-upgrade)).
- **The audit log table is rebuilt**: slow on a large log, needs free disk for a second copy; rerun if interrupted ([Database migrations](#database-migrations)).
- **Alert webhook URLs are encrypted**, so the migration needs PerchTail's key and salt (the entrypoint and unit provide them). Alerts then show only the URL's scheme, host and port.
- **Test hooks are refused**: a deployment sets neither `PERCHTAIL_TEST_PATCH_MODULE` nor `PERCHTAIL_TEST_MODE` ([configuration.md](configuration.md#other-variables)).

### Network, reverse proxy and monitoring

- **`/healthz` and `/readyz` need authorization**: a local caller without proxy headers, the monitoring token, or an address in `PROBE_ALLOWED_NETWORKS`. Update load balancer and Kubernetes probes ([monitoring.md](monitoring.md#who-may-call-them)).
- **Set `TRUSTED_PROXIES`** behind a proxy in another container or host, or every client has the proxy's address (audit log, allowlists, and a lockout for everyone after five failures). A forwarded header from an untrusted peer logs `client_address.untrusted_forwarded_header` and sets `trusted_proxies_suspect: true` ([configuration.md](configuration.md#monitoring-and-reverse-proxy), [troubleshooting.md](troubleshooting.md#too-many-failed-login-attempts-try-again-later)).
- **uvicorn runs with `--no-proxy-headers`**: add it to an install from source's `ExecStart` ([install-from-source.md](install-from-source.md#6-run-it-as-a-service)).
- **`docker-compose.yml` publishes on `127.0.0.1` only**, read-only and with capabilities dropped; reach it through a TLS proxy, or use `"8080:8000"` to publish on every address ([README](../README.md#quick-start)).
- **`/docs`, `/redoc` and `/openapi.json` answer 404** unless `API_DOCS=true` ([configuration.md](configuration.md#keys-security-and-sessions)).

### Sign-in and accounts

- **Administrators must use MFA**: super admins and roles with a global capability set it up at their first sign-in. SSO accounts aren't affected ([admin-guide.md](admin-guide.md#users)).
- **The first super admin's temporary password is no longer logged** but written to `DATA_DIR/initial-admin-password`; one logged earlier stays in old rotated logs ([README](../README.md#quick-start)).
- **SSO accounts lose any PerchTail password** (audited `user.password_cleared`, reason `sso_account`; [audit-events.md](audit-events.md#administration)).
- **The SSO issuer must be `https://`** and match the discovery document's `issuer` ([sso-setup.md](sso-setup.md#1-register-perchtail-as-an-oidc-client-at-your-idp)).
- **The identity provider must be on a public address** (`sso.login.discovery_failed` otherwise; [sso-setup.md](sso-setup.md#1-register-perchtail-as-an-oidc-client-at-your-idp)).
- **SSO accounts no mapping matches drop to No Access**: check every SSO user who should keep access is in a mapped group ([sso-setup.md](sso-setup.md#2-group-claim-to-role-mapping-optional)).
- **Only a super admin deletes or turns off the SSO provider**; other admins with **Manage SSO settings** manage only mappings within their authority ([sso-setup.md](sso-setup.md#2-group-claim-to-role-mapping-optional)).
- **A new SSO account takes its username from `email` only when `email_verified: true`** ([sso-setup.md](sso-setup.md#how-a-sign-in-maps-to-an-account)).

### Roles, customers and grants

- **Manage sources is a capability of its own**: grants with `manage_rules` in roles with **Create new sources** get `manage_source`; adjust afterwards ([admin-guide.md](admin-guide.md#grant-capabilities)).
- **Only a super admin creates customers**; other roles see only the customers and folders their grants reach ([admin-guide.md](admin-guide.md#customers-and-folders)).
- **Duplicate grants are merged** (audited `role_grant.delete`, reason `duplicate_scope`): check those roles ([audit-events.md](audit-events.md#administration)).
- **Sources take their folder's customer** (audited `source.update`, reason `folder_customer`): check their grants ([admin-guide.md](admin-guide.md#customers-and-folders)).
- **Test connection and status checks need Manage sources** ([admin-guide.md](admin-guide.md#grant-capabilities)).
- **Only a super admin acts on other user or role admins** (reason `peer_admin`; [admin-guide.md](admin-guide.md#delegated-administrators)).

### Audit log

- **Audit retention is at least 90 days**, or `0` to keep entries forever: the migration raises a shorter retention to 90 and records it as a `system_settings.update`. Only a super admin can shorten it from now on ([admin-guide.md](admin-guide.md#retention)).
- **The audit chain is checked every day**: `AUDIT_INTEGRITY_CHECK_INTERVAL_DAYS` now defaults to 1 ([admin-guide.md](admin-guide.md#integrity)).

### Keys and backups

- **A weak `CREDENTIAL_ENCRYPTION_KEY` is warned about**: rotate it with `python -m app.rotate_credential_key` ([credential-key-rotation.md](credential-key-rotation.md)); from 1.0.0 it stops PerchTail ([configuration.md](configuration.md#keys-security-and-sessions)).
- **Scheduled backups are on for new installs** (every 24 hours); existing installs keep them off: turn them on in **Settings → Backups and updates → Backups** ([configuration.md](configuration.md#backups-card)).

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

### Search and alerts

- **The content index and the Search page are gone** (tables dropped; `SEARCH_INDEX_*` ignored, [configuration.md](configuration.md#other-variables); `search_indexing_enabled` in YAML refused from 1.0.0, [bulk-import.md](bulk-import.md#format)). File names are searched with the [file-name index](admin-guide.md#file-name-index).
- **Alerts read new lines live**, restarting at the end of each file; queries are plain text or a regular expression, so rewrite ones using `AND` or quotes ([admin-guide.md](admin-guide.md#creating-an-alert)).
- **Webhook calls changed shape**: each hit has `source_id`, `source_name`, `file_path`, `offset` and `line` instead of `line_number` and `snippet_html` ([admin-guide.md](admin-guide.md#webhook-calls)).

### Redaction

Redaction is new in 0.7.0 and off by default. Once a super admin turns it on (**Settings → Redaction**), it applies to every user, also to downloads while **Redact downloads too** is on (the default), and 0.7+ agents redact on their host ([redaction.md](redaction.md), [configuration.md](configuration.md#settings--redaction)).

