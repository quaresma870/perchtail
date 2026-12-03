<p align="center">
  <img src="frontend/public/favicon.svg" alt="PerchTail logo" width="96" height="96">
</p>

<h1 align="center">PerchTail</h1>

> Live, rule-scoped log browsing across Linux and Windows servers — agentless by default, nothing mirrored, nothing left behind.

[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Status](https://img.shields.io/badge/status-v0.7.1%20%28pre--1.0%29-blue.svg)](#status)
[![CI](https://github.com/quaresma870/perchtail/actions/workflows/ci.yml/badge.svg)](https://github.com/quaresma870/perchtail/actions/workflows/ci.yml)

**Contents:** [Status](#status) · [What it is](#what-it-is) · [Why not just use X](#why-not-just-use-x) · [Feature comparison](#feature-comparison) · [Screenshots](#screenshots) · [Requirements](#requirements) · [Installation](#installation) · [Quick start](#quick-start) · [Deployment: reverse proxy + TLS](#deployment-reverse-proxy-nginx--tls) · [Documentation](#documentation) · [License](#license)

## Status

🟢 **v0.7.1** is the current release: usable today, still pre-1.0.

- **Sources:** a Go push agent for Linux and Windows that dials out, or SSH/SFTP and SMB with nothing installed; WinRM is deprecated ([source setup](docs/source-setup.md#choosing-how-to-reach-a-host)).
- **Viewer:** one explorer across every source, tabs, Tail, find over files of any size, compare, file-name search, live alerts to a webhook, and [redaction](docs/redaction.md) of secrets and personal data.
- **Access:** roles scoped by customer, folder and source; local accounts with a password policy and TOTP; OIDC single sign-on; an access report ([admin guide](docs/admin-guide.md)).
- **Deployment:** SQLite or PostgreSQL 18; Docker Compose or a Helm chart.
- **Operations:** health probes, Prometheus metrics, a hash-chained audit log, YAML import and export, encrypted scheduled backups.
- **Security:** see [docs/security-model.md](docs/security-model.md) and [docs/hardening.md](docs/hardening.md).
- **Security work so far:** login lockout, CSP and security headers, `__Host-` session cookies (with the default `SESSION_COOKIE_SECURE=true`), `Cache-Control: no-store` on every API answer, credential encryption with key rotation and the key readable from a file (`CREDENTIAL_ENCRYPTION_KEY_FILE`), SSH host-key pinning, session revocation, a DNS-rebind-safe webhook fetcher that requires `https://` for new and changed alert webhook URLs (older `http://` ones keep sending, with a warning, until edited), limits on `.zip` entries and on alerts per account, encrypted online backups, push agents upgraded from the portal only to binaries signed with the release key, signed images and release files, CodeQL, gosec, Bandit, zizmor, fuzz and property tests in CI.

<!-- private -->
Status details: the push agent needs no inbound port and no stored login, redacts on the host and takes signed upgrades from the portal. WinRM will be removed in a later major release. A source can read several folders. Every open is a fresh fetch; nothing is mirrored.

Viewer: the explorer works as a list or a tree, with each file's size, a status dot per source, folders that refresh themselves and an advanced filter across sources and folders. A CodeMirror editor with tabs from several servers, Tail that fetches only the new lines, one find bar with Find all, beautify, highlights and bookmarks. One search box finds sources and file names across every source, from a file-name index that stores no content. Live alerts read only what was appended. Redaction hides secrets, card numbers and personal data in what users open, Tail and download, on the server or on the push agent's host.

Access: the password policy (NIST defaults) refuses common and leaked passwords; TOTP is required for administrators and, on new installs, for every local account; optional password recovery by email; sessions end after an idle timeout (60 minutes by default) and admins can end them for a user or for everyone; SSO maps groups to roles and to groups; the access report shows who holds what, where, with flags for privileged, inactive and MFA-less accounts, on its own Settings page and as JSON or CSV, for access reviews.

Deployment: `python -m app.migrate_database` moves a SQLite installation to PostgreSQL; Docker Compose files for both, and the Helm chart is published with every release.

Operations: settings in a sidebar in five sections (Sources, Access, Content, Operations, Audit), with an icon for each page, edited in popups, an update check, liveness and readiness probes, a detailed health endpoint with Prometheus metrics and Zabbix templates, an audit log that is hash-chained, verified daily and records where each action came from, including refused requests, bulk YAML import and export, server-side limits on listings and downloads running at once (Settings → Explorer and limits), and a system SMTP server for email, always over verified TLS (Settings → Email).

**What's next.** 0.7 is the last feature release before 1.0. 1.0 adds PostgreSQL 18 next to SQLite, a Helm chart for Kubernetes, user groups, temporary access and the sign-in, session and security changes above, and otherwise validates what is there: a load-test kit and a sizing guide, and security controls in CI and releases. High availability, notifications, API tokens and an external pentest come after 1.0. See [ROADMAP.md](ROADMAP.md).
<!-- /private -->

Fixes and support periods: [SECURITY.md](SECURITY.md#support-and-end-of-life); changes per release: [CHANGELOG.md](CHANGELOG.md). Every release candidate is tested against real Linux, Windows and push-agent sources. SAML isn't built (OIDC covers Entra ID, Okta, Google Workspace and Keycloak), and PerchTail hasn't seen production traffic beyond the maintainer's own use.

<!-- private -->
Tested with `pytest` (backend), `vitest` (frontend units) and a Playwright suite that drives the real UI against real SSH and SMB servers, and every release candidate is retested in a lab with Linux, Windows and push-agent sources before the release.
<!-- /private -->

## What it is

One place for support and ops engineers to browse, open and download log files live from Linux and Windows servers, without installing anything on them and without keeping a copy of their content.

You configure **sources** (a host and how to reach it) and **rules** (glob or regex, in order) that decide which files and folders are visible. Files open in a code-editor-style viewer and download singly or as zipped folders; `.zip`, `.tar.gz` and `.tgz` archives open as folders under the same rules. Every open is a fresh fetch. Access is scoped per customer and environment, so someone working on one account can't browse another's production logs.

<!-- private -->
How to reach a host: a push agent, SSH/SFTP, SMB, or WinRM, which is deprecated. Rules are evaluated in order. PerchTail lists and fetches matching files live; the viewer is Notepad++/VS-Code-style. An archive with a file whose last matching rule is an exclude can't be downloaded whole (its other files still open and download one by one; with [redaction](docs/redaction.md) applied to downloads, it is rebuilt without them instead), and a folder's ZIP leaves it out and lists it in `SKIPPED.txt`. Nothing is proactively mirrored or cached across views, because the logs behind it are still being written. RBAC was built in from day one, scoped per customer/environment and not just per user, so a support engineer can't *accidentally* browse another account's logs.
<!-- /private -->

## Why not just use X

- **Graylog / OpenSearch / Wazuh**: search over an ingested copy of your data.
- **rclone / rsync**: copy remote files by rule, with no viewer.
- **Filebrowser / Filestash / code-server**: viewers without rule-scoped, multi-source access and RBAC.

PerchTail is the middle: rule-scoped live access plus a real viewer, with nothing left behind.

<!-- private -->
Graylog / OpenSearch / Wazuh are built around search over an ingested, indexed copy: great if you want that, overkill if you just want to look at what's actually on the box right now, and archiving-to-disk is often gated behind enterprise tiers. rclone / rsync are excellent at rule-based selective access to remote files, but built to copy rather than to browse-and-discard. Filebrowser / Filestash / code-server are good viewers, but lack cross-protocol access. Nothing sits around afterward for someone to leak or for disk to fill up with.
<!-- /private -->

## Feature comparison

| | PerchTail | Graylog | Wazuh | rclone + a file browser | Loki |
|---|---|---|---|---|---|
| Live view, nothing stored | ✅ | ❌ ingests a copy | ❌ ingests a copy | ❌ mirrors to disk | ❌ ingests a copy |
| Agentless Linux + Windows | ✅ SSH/SFTP, SMB (WinRM deprecated) | needs Beats/NXLog agents | needs an agent | rclone remotes | needs Promtail agent |
| Customer/environment-scoped RBAC | ✅ built in | limited / enterprise | role-based, not scoped this way | ❌ | limited |
| SSO | ✅ OIDC (SAML 🚧 if needed) | enterprise tier | ✅ | ❌ | via Grafana |
| Code-editor-style viewer | ✅ CodeMirror | search UI, not a file viewer | search UI | depends which browser | Grafana Explore |
| Setup | Docker Compose or a Helm chart | multi-service | multi-service | multiple tools glued together | multi-service |

As of this writing; check each project's current docs.

<!-- private -->
This table reflects the design as of this writing and each project evolves — verify anything that matters to your decision.
<!-- /private -->

## Screenshots

![Settings, Sources: the sidebar of Settings sections on the left, and the Sources title with its Help button over a table of sources for the customers Northwind, Contoso and Fabrikam over SSH, SMB and a push agent, plus the built-in application log source, each reachable or, for the push agent, never connected, with the age of its credential, its rules and Edit and Delete buttons](docs/images/screenshot-sources.png)

![Viewer: the explorer lists the sources with a status dot each and the files of web-01 with their sizes; app.log is open with its ERROR line tinted, the find bar searching ERROR, and the Find all panel below listing the 65 matching lines with their line numbers](docs/images/screenshot-viewer.png)

![Role editor in a popup over the roles list: the name Support engineers, switches for the global capabilities with View audit log and Create and edit alerts turned on, and access grants for the customers Northwind and Contoso, the folder Production and the source files-01, with their capabilities](docs/images/screenshot-role-editor.png)

![Settings, Explorer and limits: the sidebar with the Sources, Access, Content, Operations and Audit sections and an icon for each page, the page title with its Help button, the Explorer card with the connections view, file order, folder refresh and Tail interval, and the Limits card with the concurrency limits and entries per listing](docs/images/screenshot-settings.png)

![Help panel open over Settings, Sources: the Sources section of the administrator guide, opened from the page's Help button, with its links to other help sections and Open in Help and Close buttons at the bottom](docs/images/screenshot-help.png)

<!-- private -->
Captions: sources, with their customer and folder, protocol, status and credential age, and the actions on each row. The viewer: the explorer with file sizes and a status dot per source, a log open with its error line tinted, the find bar ("1 of 65") and Find all listing every matching line below. A role in its editor, opened over the roles list: global capabilities and access grants, the most specific scope winning, from customer down to a single source. Settings, in five sections in the sidebar, each page with its own icon and a Help button by its title, here Explorer and limits. The help panel: a Settings page's Help button opens that page's section of the guides beside it, here for Sources.

A grant gives, in its customer, folder or source, any of `view` (browse and open files), `download` (whole files and folder ZIPs), `manage_rules` (edit the visibility rules) and `manage_source` (shown as "Manage sources": change the sources and folders there). The `create_source` global capability adds sources and folders where the role has `manage_source`; changing, moving or deleting an existing source (its settings, agent token, saved credential and agent upgrades), or moving or deleting a folder, also needs `manage_source` on it (and, to move it, where it goes), and a move can't give the person moving it more access than they had; renaming a folder needs `manage_source` on it, and renaming or deleting a customer needs `manage_source` in a grant on that customer. Only a super admin creates customers, and everyone else sees only the customers and folders their grants reach. `manage_rules` only governs the rules. Short of super admin, someone with `manage_users` or `manage_roles` can't change their own role or edit the role they hold, and can only hand out roles and grants within their own: no global capability they lack, and no capability in a customer, folder or source that they don't hold there themselves.
<!-- /private -->

Who can do what (grants, capabilities, delegated administrators): [docs/security-model.md](docs/security-model.md) and [docs/admin-guide.md](docs/admin-guide.md).

## Requirements

- **To run it:** Docker with Docker Compose, or Kubernetes 1.29+ with Helm 3.8+ (amd64 and arm64); without Docker, [docs/install-from-source.md](docs/install-from-source.md).
- **A database:** SQLite (default) on a local disk, not a network share; or an empty PostgreSQL 18 database in UTF8, with a verified certificate when on another host.
- **In front of it:** a TLS-terminating reverse proxy for anything beyond its own host ([below](#deployment-reverse-proxy-nginx--tls)).
- **Sources:** the push agent on Linux (amd64, arm64) or Windows (amd64), recommended ([agent/README.md](agent/README.md)); or SSH/SFTP or SMB with an account that can read the logs ([docs/source-setup.md](docs/source-setup.md#choosing-how-to-reach-a-host)).

<!-- private -->
SSH/SFTP or SMB must be reachable from PerchTail; WinRM is deprecated.
<!-- /private -->

## Installation

- **Docker Compose with SQLite:** `docker-compose.yml`, the [Quick start](#quick-start) below.
- **Docker Compose with PostgreSQL:** `docker-compose.postgres.yml` ([below](#running-on-postgresql-with-docker-compose)); for your own PostgreSQL server, [docs/configuration.md](docs/configuration.md#postgresql); to move a SQLite installation, `python -m app.migrate_database` ([docs/upgrade.md](docs/upgrade.md#moving-from-sqlite-to-postgresql)).
- **Kubernetes with Helm:** the chart at `oci://ghcr.io/quaresma870/charts/perchtail` and on each release ([docs/kubernetes.md](docs/kubernetes.md)).

<!-- private -->
`docker-compose.yml` runs PerchTail with its SQLite database in the `perchtail-data` volume, port 8080 on `127.0.0.1` only. `docker-compose.postgres.yml` runs it with a PostgreSQL 18 server of its own, the database's password and connection URL in secret files. The chart is published with every release, also as a release asset: one pod with its data volume, the encryption key (and optionally the PostgreSQL URL) from Secrets you create, and an optional Ingress and NetworkPolicy.
<!-- /private -->

## Quick start

```bash
git clone https://github.com/quaresma870/perchtail.git
cd perchtail
cp .env.example .env
```

In `.env`, set `CREDENTIAL_ENCRYPTION_KEY` (it encrypts source credentials) to a new random value:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

To try it over plain `http://localhost:8080`, also set `SESSION_COOKIE_SECURE=false`; otherwise sign-in just returns to the sign-in page. Keep the default `true` in any real deployment, behind TLS.

<!-- private -->
Don't ship the placeholder; the credentials are SSH/SMB/WinRM ones. Browsers silently drop a `Secure` session cookie over plain HTTP, with no error. See [Deployment: reverse proxy + TLS](#deployment-reverse-proxy-nginx--tls) for running it for real with the secure default.
<!-- /private -->

```bash
docker compose up -d
```

Port 8080 is published on `127.0.0.1` only; other machines go through a TLS reverse proxy. For a test without a proxy, use `"8080:8000"` in `docker-compose.yml`.

The container runs with a read-only root filesystem, `no-new-privileges` and almost every capability dropped. Better: uncomment `user: "10001:10001"` in `docker-compose.yml` and remove `cap_add`; first, for a volume from an older release, fix ownership once while `cap_add` is still there:

```bash
docker compose run --rm --user root --entrypoint chown perchtail -R 10001:10001 /data
```

With `docker run`: `--user 10001:10001 --cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp`, volumes owned by uid 10001.

<!-- private -->
PerchTail writes only under `/data` and to a `/tmp` in memory. The capabilities kept are the few the entrypoint needs for one step: handing `/data` over to PerchTail's user (uid 10001) when the container starts as root, before it drops them all and starts the app. Running as that user from the start skips the step. A new volume already belongs to that user; one made by an older release may hold files that belong to root.
<!-- /private -->

This builds from the checkout; to run a release, replace `build: .` with its image, for example:

```yaml
    image: ghcr.io/quaresma870/perchtail:0.7.1
```

Release images, signed agent binaries, checksums and SBOMs: [docs/verifying-releases.md](docs/verifying-releases.md). `latest` moves only to the newest full release, never to a pre-release.

<!-- private -->
The image is built for amd64 and arm64. Each [GitHub release](https://github.com/quaresma870/perchtail/releases) also carries the push-agent binaries, their `SHA256SUMS`, `SHA256SUMS.sig` (its Ed25519 signature with the release key), the image's SBOM, and `perchtail-image.json` with `perchtail-image.json.sig`, which name the release's image by digest and are signed with the same key, all attached before the release is published. The image carries the same signed agent binaries, for upgrading agents from the portal. `latest` and `X.Y` tags only move when a full release is published; a fix for an older line (for example a 0.6.x after 0.7.0) moves its own `X.Y` tag and leaves `latest` where it is.
<!-- /private -->

On first start with no users, PerchTail creates a super admin (`admin`, or `INITIAL_ADMIN_USERNAME` set before that start) with a random password, never logged, in `/data/db/initial-admin-password`:

```bash
docker compose exec perchtail cat /data/db/initial-admin-password
```

Sign in at `http://localhost:8080`, choose a new password (the file is then deleted) and set up TOTP. Then **Settings → Sources → + Add source** ([docs/source-setup.md](docs/source-setup.md)), add a rule (a source with no rules shows nothing) and open **Viewer**.

<!-- private -->
The account is a break-glass one. The file is in `DATA_DIR`, readable only by PerchTail's user, and the log says where. The password change is forced immediately. TOTP is required of super admins and every local account whose role has a global capability, before they can do anything else. Add a rule so something is actually visible: zero rules show nothing, by design.
<!-- /private -->

**Data and backups.** State lives in the `perchtail-data` volume (`/data`); only `docker compose down -v` discards it:

| Directory | Setting | Contents | Back up? |
|---|---|---|---|
| `/data/db` | `DATA_DIR` | SQLite database, credential-encryption salt (`credential_salt`), SSH `known_hosts`, the first super admin's temporary password (`initial-admin-password`, until it is changed) | yes |
| `/data/logs` | `LOG_DIR` | the app's own logs, rotated by size and day | optional |
| `/data/scratch` | `SCRATCH_DIR` | short-lived fetches, purged on close and emptied at startup | no |
| `/data/backups` | `BACKUP_DIR` | encrypted backups made by `python -m app.backup` | copy them off the host |

In production mount each as its own volume (ready to uncomment in `docker-compose.yml`) and keep `/data/db` on a local disk. A new fetch is refused (HTTP 507) when scratch is full or its disk is down to `SCRATCH_MIN_FREE_GB` / `SCRATCH_MIN_FREE_PERCENT` free (1 GiB or 5%, whichever is larger).

<!-- private -->
The state is the SQLite database, rotated application logs and the ephemeral scratch cache; it survives `docker compose down`/`up`. With separate volumes, a burst of downloads filling scratch, or of DEBUG logging, can't fill the database's disk. `/data/db` must be local because the database runs in SQLite's WAL mode, which needs one. Upgrading from a release before 0.5.0 moves the database, salt and `known_hosts` from `/data` into `/data/db` on first start; see the CHANGELOG's upgrade notes.

SQLite is the default. PerchTail can also use an empty PostgreSQL 18 database, with `DATABASE_URL=postgresql://...` (or `DATABASE_URL_FILE` for a secret) and the server's certificate verified over a network; `/data/db` then still holds the salt and `known_hosts`. See [docs/configuration.md](docs/configuration.md#postgresql); `docker-compose.postgres.yml` runs PerchTail with a PostgreSQL of its own. `python -m app.backup` backs up either; a backup is restored on the engine it was made on.
<!-- /private -->

`python -m app.backup` makes an encrypted, checked backup while PerchTail runs, and Settings → Backups and updates makes one every 24 hours on a new install. Backups are always encrypted, with a key derived from `CREDENTIAL_ENCRYPTION_KEY`, or from `BACKUP_ENCRYPTION_KEY` when it is set. Keep a copy of `CREDENTIAL_ENCRYPTION_KEY` (and `BACKUP_ENCRYPTION_KEY`, if set) somewhere you can reach without this host: the database and salt are useless without it. Before an upgrade, make a `pre-upgrade` backup; restoring it with the previous image rolls back:

```bash
docker compose exec -u perchtail perchtail python -m app.backup create --reason pre-upgrade
docker compose stop perchtail
# set the new image tag in docker-compose.yml, then:
docker compose pull && docker compose up -d
```

Upgrading from a release before 0.7.0: the command doesn't exist there yet, so stop PerchTail and copy `DATA_DIR` (and, for a source install, the database and salt files if they live outside it) as before.

Details, restores and older releases: [docs/backup-and-restore.md](docs/backup-and-restore.md) and [docs/upgrade.md](docs/upgrade.md).

<!-- private -->
The backup puts a consistent copy of the database, the salt and `known_hosts` into one file, always encrypted , checks it, and restores it with PerchTail stopped. The database and `credential_salt` are useless without each other, and so is the salt without the key. backup-and-restore.md covers scheduled backups, the keys, checking and restoring a backup, rolling back an upgrade, copies off the host and testing a restore.
<!-- /private -->

Only one PerchTail runs per `DATA_DIR`; a second instance, an `alembic upgrade` while one runs, or an older image on a newer database refuses to start ([docs/monitoring.md](docs/monitoring.md#log-events-worth-alerting-on)).

**Update check.** Once a day, one unauthenticated request to the GitHub releases API (nothing about your installation is sent); shown to super admins in Settings → Backups and updates. Turn it off there or with `UPDATE_CHECK=false`. `HTTPS_PROXY` is honoured.

<!-- private -->
It asks which release is the latest; pre-releases are never offered. The **Updates** card shows the upgrade steps for how this instance was installed. `UPDATE_CHECK=false` makes sure PerchTail never makes that request (for example on a network without internet access). The source overview also shows each push agent's version, and flags agents older than the server.
<!-- /private -->

**Push-agent upgrades.** Settings → Agents upgrades agents to the server's version (off by default; manual or in a weekly window), installing only releases whose signature verifies. A host refuses with `PERCHTAIL_REMOTE_UPGRADE=false`. Agents older than 0.7 are upgraded by hand once ([docs/agent-service.md](docs/agent-service.md#upgrading-by-hand)); until then their folders can still be browsed, but none of their files can be opened, followed or downloaded, and Settings → Agents marks them "Update required". See [agent/README.md](agent/README.md#upgrades-from-the-portal).

<!-- private -->
Settings → Agents (for roles with **Create new sources**) lists the push agents of the sources where the role holds **Manage sources**, which every action on an agent also needs, with their version. Manually: one agent, or every outdated one; automatically: inside a weekly window in the server's time zone, a few at a time. Each agent can follow that policy or have its own; after a number of failed upgrades in a row (3 by default) automatic upgrades skip an agent until it's resumed, and every attempt is kept with who asked, the versions and the result. The agent downloads the release from the server (the Docker image carries the signed agent binaries) or from GitHub, installs it only if the release signature and checksum verify and the version is newer than its own, and restarts into it; anything that fails leaves the current version running. agent/README.md says what the host needs (a writable binary folder, a service that restarts the agent).
<!-- /private -->

## Running on PostgreSQL with Docker Compose

`docker-compose.postgres.yml` runs PerchTail and a PostgreSQL 18 `postgres` service (data in the `perchtail-postgres` volume, no published port) with the same restrictions as `docker-compose.yml`. Use it instead of `docker-compose.yml` for a new installation; to move a SQLite one, see [docs/upgrade.md](docs/upgrade.md#moving-from-sqlite-to-postgresql).

<!-- private -->
One Compose project; PerchTail has the same settings and restrictions as `docker-compose.yml` (port 8080 on `127.0.0.1`, read-only root filesystem, `no-new-privileges`, capabilities dropped, the `perchtail-data` volume) and starts once the database answers.
<!-- /private -->

Prepare `.env` as in the [Quick start](#quick-start), without `DATABASE_URL`, then create the password and URL secret files and start it:

```bash
mkdir -m 700 secrets && pw=$(python3 -c "import secrets; print(secrets.token_hex(32))") && printf '%s' "$pw" > secrets/db_password && printf 'postgresql://perchtail:%s@postgres:5432/perchtail' "$pw" > secrets/database_url && chmod 644 secrets/db_password secrets/database_url
```

```bash
docker compose -f docker-compose.postgres.yml up -d
docker compose -f docker-compose.postgres.yml exec perchtail cat /data/db/initial-admin-password
```

- **Secrets:** the password is read from `secrets/db_password` (`POSTGRES_PASSWORD_FILE`) and the URL from `secrets/database_url` (`DATABASE_URL_FILE`), never from `.env` or the environment, and never logged. Keep the files 0644 in the 0700 folder, or PerchTail stops with "DATABASE_URL_FILE can't be read". A hexadecimal password needs no percent-encoding in the URL; any other must be percent-encoded there. To change the password: `ALTER ROLE perchtail PASSWORD '...'`, update both files, restart PerchTail.
- **TLS:** inside the project the connection isn't verified (`DATABASE_REQUIRE_VERIFIED_TLS=false`, warning `startup.database_tls_not_verified`). For a database on another host, drop the `postgres` service and its `depends_on`, add `sslmode=verify-full` and `sslrootcert=` to the URL, and remove that line ([docs/configuration.md](docs/configuration.md#postgresql)).
- **Role:** PerchTail connects as the server's superuser; on a shared server give it a role of its own that owns its database.
- **`/data` is still needed:** salt, SSH host keys, audit chain marker, instance lock, logs, scratch and backups; a copy of the database is useless without the salt and key.
- **Backups:** `python -m app.backup` works as on SQLite; also back up the server, for example `docker compose -f docker-compose.postgres.yml exec -T postgres pg_dump -U perchtail -Fc perchtail > perchtail.dump` ([docs/backup-and-restore.md](docs/backup-and-restore.md#postgresql)).
- **Upgrades:** as in the Quick start; a new PostgreSQL major version needs `pg_upgrade` or a dump restored into a new volume.

<!-- private -->
Secrets detail: the password is in neither `.env` nor the containers' environment. `secrets/` is in `.gitignore`. Compose mounts these files as they are on the host, owner and mode included, and PerchTail reads its file as uid 10001. `POSTGRES_PASSWORD_FILE` is only read when the database is created on the first start: to change the password later, change it in PostgreSQL and write it into both files.

TLS detail: the two containers talk over the project's own network, and the `postgres` image has no certificate. The warning comes from the migration and from the app, at every start, and the system settings pages say that the connection to the database doesn't verify its certificate. `sslrootcert=` is the server's CA certificate, mounted into the container (for example as one more secret); removing the `DATABASE_REQUIRE_VERIFIED_TLS` line makes PerchTail refuse a connection it can't verify.

Role: `POSTGRES_USER` is the server's superuser; that suits a server that holds nothing but PerchTail's database ([docs/configuration.md](docs/configuration.md#postgresql)). `/data`: the `perchtail-data` volume holds the credential salt, the pinned SSH host keys, the audit chain marker, the instance lock and the first super admin's password (`/data/db`), the logs (`/data/logs`), scratch (`/data/scratch`) and `/data/backups`; the salt and `CREDENTIAL_ENCRYPTION_KEY` decrypt the secrets stored in the database. Backups: the scheduled backup (Settings → Backups and updates) works too; the encrypted backup in `/data/backups` holds PerchTail's tables, copied from one consistent snapshot, with the salt and `known_hosts`; keep the `perchtail-data` volume (at least `/data/db`) and the key with the server's backup. Upgrades: the `postgres` image is pinned by digest, so a newer 18.x image is a new digest in the file; the 18 image keeps its data in a folder per major version under `/var/lib/postgresql`.
<!-- /private -->

## Deployment: reverse proxy (nginx) + TLS

**Never expose PerchTail to the public internet without TLS and a proxy in front**: it holds every source's credentials and reaches all their logs, behind only the session cookie.

1. Keep the published port on loopback (`"127.0.0.1:8080:8000"`).
2. Set `PUBLIC_BASE_URL` in `.env` to the real `https://` URL (used by [SSO](docs/sso-setup.md) and [push agents](docs/source-setup.md#agent-push-agent-for-hosts-not-reachable-inbound)); keep `SESSION_COOKIE_SECURE=true`.
3. Terminate TLS in nginx and proxy everything to the app:

   ```nginx
   server {
       listen 80;
       server_name perchtail.example.com;
       return 301 https://$host$request_uri;
   }

   server {
       listen 443 ssl http2;
       server_name perchtail.example.com;

       ssl_certificate     /etc/letsencrypt/live/perchtail.example.com/fullchain.pem;
       ssl_certificate_key /etc/letsencrypt/live/perchtail.example.com/privkey.pem;

       location / {
           proxy_pass http://127.0.0.1:8080;
           proxy_set_header Host $host;
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
           proxy_set_header X-Forwarded-Proto $scheme;

           # WebSocket for push agents (wss://.../agent/connect);
           # without the longer timeout nginx drops idle agents every minute.
           proxy_http_version 1.1;
           proxy_set_header Upgrade $http_upgrade;
           proxy_set_header Connection "upgrade";
           proxy_read_timeout 3600s;
       }
   }
   ```

4. `docker compose up -d`, reload nginx and sign in at `https://perchtail.example.com`.

<!-- private -->
The proxy is needed for anything beyond this host; `docker-compose.yml` already publishes on `127.0.0.1:8080` only, reachable through nginx but not directly from outside the host. `PUBLIC_BASE_URL` builds the OIDC `redirect_uri` and the agent protocol's `wss://` endpoint; the cookie default works because nginx terminates real TLS, so the browser has an `https://` origin to set the cookie on.

The nginx comment in full: the WebSocket lines are harmless no-ops for ordinary HTTP requests, which never carry an Upgrade header; without `proxy_read_timeout` raised, nginx's 60s default would silently drop an agent's otherwise-idle connection every minute (it reconnects on its own, but there's no reason to make it); skip the block if you don't use the Agent protocol.

PerchTail doesn't need `X-Forwarded-Proto` trusted to behave correctly: its CSRF Origin check only ever compares `Host`, deliberately never the scheme, so it works the same whether or not a proxy sits in front (see the CSRF notes in [docs/design-decisions.md](docs/design-decisions.md#sessions-and-csrf)). It's sent anyway as a useful signal for nginx's own access logs. Step 4 picks up the port-binding change; the break-glass account from the Quick start still works.
<!-- /private -->

With nginx in a container, share a Docker network with `perchtail`, `proxy_pass` to `http://perchtail:8000` and drop the host port publish. With nginx in a container or on another host, set `TRUSTED_PROXIES` (loopback by default) to its address, or the audit log records the proxy's address instead of the client's ([docs/audit-events.md](docs/audit-events.md#client-address)).

<!-- private -->
PerchTail only believes `X-Forwarded-For` from a proxy listed in `TRUSTED_PROXIES`, set in `.env`; the audit log records each request's client address.
<!-- /private -->

## Documentation

Installing and running: [install from source](docs/install-from-source.md) · [Kubernetes](docs/kubernetes.md) · [upgrading](docs/upgrade.md) · [verifying releases](docs/verifying-releases.md) · [configuration](docs/configuration.md) · [backup and restore](docs/backup-and-restore.md) · [monitoring](docs/monitoring.md) · [key rotation](docs/credential-key-rotation.md) · [high availability](docs/high-availability.md) · [sizing](docs/sizing.md) · [troubleshooting](docs/troubleshooting.md)

Security: [security model](docs/security-model.md) · [hardening checklist](docs/hardening.md) · [data and retention](docs/data-and-retention.md) · [audit events](docs/audit-events.md)

Sources: [source setup](docs/source-setup.md) · [JEA endpoint for WinRM](docs/examples/jea/README.md) · [push agent](agent/README.md) · [agent as a service](docs/agent-service.md) · [bulk import](docs/bulk-import.md)

Administration and use: [admin guide](docs/admin-guide.md) · [redaction](docs/redaction.md) · [SSO setup](docs/sso-setup.md) · [user guide](docs/user-guide.md)

Project: [contributing](CONTRIBUTING.md) · [frontend development](frontend/README.md) · [security policy](SECURITY.md) · [changelog](CHANGELOG.md)

<!-- private -->
What each guide covers:

- install-from-source.md — running PerchTail on a Linux host without Docker, with a systemd unit
- kubernetes.md — running PerchTail on Kubernetes with the Helm chart: the encryption key's Secret, the main values, ingress and TLS, backups, upgrading
- verifying-releases.md — checking a release before you run it: the image's cosign signature, the build provenance of the image and the agent binaries, the signed checksums and the SBOMs
- configuration.md — environment variables and the system settings in each Settings section
- backup-and-restore.md — encrypted backups, scheduled backups, restoring, rolling back an upgrade and testing a restore
- monitoring.md — the liveness and readiness probes and who may call them, the detailed health endpoint and its token, Prometheus `/metrics`, the Zabbix 7.0 and 8.0 templates, and the log events worth alerting on
- credential-key-rotation.md — rotating `CREDENTIAL_ENCRYPTION_KEY` without losing access to what's already encrypted
- high-availability.md — whether and how to run PerchTail behind a load balancer or on Kubernetes, and what lives in the process
- sizing.md — CPU, memory and disks to give one instance for up to 10, 50 and about 60 people at once, and what drives each
- troubleshooting.md — troubleshooting and FAQ
- security-model.md — the trust boundaries, who can do what (capabilities, grants and the rule that administrators never widen access), sign-in, sessions and browser protections, keys and encryption, connections to sources, and what PerchTail expects from its environment
- hardening.md — a production checklist: keys, reverse proxy and TLS, `TRUSTED_PROXIES`, outbound connections, file permissions, NTP, sources, emergency accounts, MFA, monitoring and backups
- data-and-retention.md — everything PerchTail keeps (database, files, scratch, logs, backups, the browser), how long and how it is removed, users' personal data, and every connection that leaves the installation and how to turn it off
- audit-events.md — every event the audit log records, the fields of an entry, the client address behind a proxy, retention and integrity checks
- source-setup.md — choosing how to reach a host, preparing a Linux or Windows server for the push agent, SSH/SFTP, SMB or WinRM (deprecated), local-disk sources, and moving a WinRM source
- examples/jea — the read-only JEA endpoint for WinRM sources without a remote shell or administrator account
- agent/README.md — the push agent: configuration, download, upgrades from the portal and building it
- bulk-import.md — creating and updating customers, folders, sources and rules from a YAML file, and exporting them
- redaction.md — redaction of secrets, card numbers and personal data in file content: the built-in and custom rules, their false positives, where content is redacted and what redaction doesn't cover
- sso-setup.md — registering PerchTail as an OIDC client and mapping groups to roles, with notes for Entra ID, Okta, Google Workspace and Keycloak/Authentik
- user-guide.md — using the explorer and the viewer
- CONTRIBUTING.md — how to get a dev environment running and submit changes
- frontend/README.md — developing the web interface: dev server, checks, tests and build
- SECURITY.md — how to report a vulnerability, and how fast fixes ship
- CHANGELOG.md — what's shipped, release by release
- [CLAUDE.md](CLAUDE.md) — architecture brief for contributors
- [docs/design-decisions.md](docs/design-decisions.md) — why PerchTail is built the way it is, including decisions that were later replaced, and the open items
- [ROADMAP.md](ROADMAP.md) — milestones and what's next
<!-- /private -->

## License

PerchTail is free software under the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only), from 0.7.0 on. You can use, change and share it, including running it for others; if you change it and let people use your changed version over a network, you have to offer them its source under the same license. Releases up to 0.6.4 were published under the MIT license and stay under it.

Contributions are accepted under the [Contributor License Agreement](CLA.md) (see [CONTRIBUTING.md](CONTRIBUTING.md)).

The PerchTail name and logo are trademarks; [TRADEMARKS.md](TRADEMARKS.md) says how they can be used, including by forks and modified versions.
