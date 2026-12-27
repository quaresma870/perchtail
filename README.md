<p align="center">
  <img src="frontend/public/favicon.svg" alt="PerchTail logo" width="96" height="96">
</p>

<h1 align="center">PerchTail</h1>

> Live, rule-scoped log browsing across Linux and Windows servers — agentless over SSH and SMB, or through a light push agent for redaction on the host and more speed. Nothing mirrored, nothing left behind.

[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/quaresma870/perchtail?label=release)](https://github.com/quaresma870/perchtail/releases/latest)
[![CI](https://github.com/quaresma870/perchtail/actions/workflows/ci.yml/badge.svg)](https://github.com/quaresma870/perchtail/actions/workflows/ci.yml)

PerchTail gives you one place to browse, open and download log files live from Linux and Windows servers. You add **sources** (a host and how to reach it) and **rules** that decide which files and folders are visible. Files open in a code-editor-style viewer, follow as they grow and download on their own or as zipped folders. No file content is kept: every open is a fresh read from the server, and access is scoped per environment, folder and source.

![Viewer: the explorer lists the sources with a status dot each and the files of web-01 with their sizes; app.log is open with its ERROR line tinted, the find bar searching ERROR, and the Find all panel below listing the 65 matching lines with their line numbers](docs/images/screenshot-viewer.png)

## Features

- **Sources:** a push agent for Linux and Windows that dials out, recommended for redaction on the host, faster reads and signed upgrades from the portal; or SSH/SFTP and SMB with nothing installed ([source setup](docs/source-setup.md#choosing-how-to-reach-a-host)).
- **Viewer:** one explorer across every source, tabs, Tail, find over files of any size, compare, file-name search, `.zip` and `.tar.gz` archives opened as folders, live alerts to webhooks, Slack or email, and [redaction](docs/redaction.md) of secrets and personal data.
- **Access:** roles scoped by environment, folder and source, user groups, temporary access, local accounts with TOTP, OIDC single sign-on and an access report ([admin guide](docs/admin-guide.md)).
- **Operations and security:** SQLite or PostgreSQL 18, Docker Compose or a Helm chart, Prometheus metrics, [system event notifications](docs/admin-guide.md#system-events) (unreachable sources, disconnected agents, failed backups, a broken audit chain, new versions), a hash-chained audit log that can be exported and verified, logs ready for a SIEM ([log shipping](docs/log-shipping.md)), encrypted scheduled backups, an optional [one-click server upgrade](docs/upgrade.md#one-click-upgrade), MFA for local accounts, and signed images and release files ([security model](docs/security-model.md), [hardening checklist](docs/hardening.md)).

## Quick start

With Docker and Docker Compose (amd64 or arm64):

```bash
git clone https://github.com/quaresma870/perchtail.git
cd perchtail
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Put that value in `.env` as `CREDENTIAL_ENCRYPTION_KEY`; it encrypts the sources' credentials, so keep a copy somewhere other than this host. To try it over plain `http://localhost:8080`, also set `SESSION_COOKIE_SECURE=false` (keep `true` behind TLS). `docker-compose.yml` runs the published image of its own version, or the one `PERCHTAIL_IMAGE` names in `.env` (run `docker compose build` first to build it from the checkout instead). Then:

```bash
docker compose up -d
docker compose exec perchtail cat /data/db/initial-admin-password
```

Sign in at `http://localhost:8080` as `admin` with that password, choose a new one and set up TOTP. Then **Settings → Sources → + Add source** ([source setup](docs/source-setup.md)), add a rule (a source with no rules shows nothing) and open **Viewer**.

## Running it for real

- **A fixed version.** Use the image of one release (`PERCHTAIL_IMAGE=ghcr.io/quaresma870/perchtail:1.1.0` in `.env`) instead of `:latest`, so it only changes when you upgrade, after a backup ([verifying releases](docs/verifying-releases.md), [upgrading](docs/upgrade.md)).
- **Behind TLS.** Never expose PerchTail without TLS and a reverse proxy in front: it holds every source's credentials. Port 8080 is published on `127.0.0.1` only; the [hardening checklist](docs/hardening.md) has the nginx configuration, `PUBLIC_BASE_URL`, `TRUSTED_PROXIES` and running the container as an unprivileged user.
- **PostgreSQL.** `docker-compose.postgres.yml` runs PerchTail with a PostgreSQL 18 service ([configuration](docs/configuration.md#docker-compose-with-postgresql)); a SQLite installation moves over with `python -m app.migrate_database` ([upgrading](docs/upgrade.md#moving-from-sqlite-to-postgresql)).
- **Kubernetes.** The Helm chart is at `oci://ghcr.io/quaresma870/charts/perchtail` ([Kubernetes](docs/kubernetes.md)).
- **Without Docker.** [Install from source](docs/install-from-source.md) on a Linux host, with a systemd unit.
- **Backups and upgrades.** Settings → Backups and updates makes an encrypted backup every 24 hours; make one before each upgrade ([backup and restore](docs/backup-and-restore.md), [upgrading](docs/upgrade.md)).
- **Outbound.** Once a day PerchTail asks the GitHub releases API for the latest release, sending nothing about the installation, and, once per new release, downloads its signed image manifest from GitHub; turn it off with `UPDATE_CHECK=false` or in Settings.

## Documentation

Installing and running: [install from source](docs/install-from-source.md) · [Kubernetes](docs/kubernetes.md) · [upgrading](docs/upgrade.md) · [verifying releases](docs/verifying-releases.md) · [configuration](docs/configuration.md) · [backup and restore](docs/backup-and-restore.md) · [monitoring](docs/monitoring.md) · [log shipping](docs/log-shipping.md) · [key rotation](docs/credential-key-rotation.md) · [high availability](docs/high-availability.md) · [sizing](docs/sizing.md) · [troubleshooting](docs/troubleshooting.md)

Security: [security model](docs/security-model.md) · [hardening checklist](docs/hardening.md) · [data and retention](docs/data-and-retention.md) · [audit events](docs/audit-events.md)

Sources: [source setup](docs/source-setup.md) · [push agent](agent/README.md) · [agent as a service](docs/agent-service.md) · [bulk import](docs/bulk-import.md)

Administration and use: [admin guide](docs/admin-guide.md) · [redaction](docs/redaction.md) · [SSO setup](docs/sso-setup.md) · [user guide](docs/user-guide.md)

Project: [contributing](CONTRIBUTING.md) · [architecture](ARCHITECTURE.md) · [frontend development](frontend/README.md) · [security policy](SECURITY.md) · [changelog](CHANGELOG.md)

## License

PerchTail is free software under the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only): you can use, change and share it, including running it for others; if you let people use a changed version over a network, you have to offer them its source under the same license. Contributions are accepted under the [Contributor License Agreement](CLA.md). The PerchTail name and logo are trademarks ([TRADEMARKS.md](TRADEMARKS.md)).

