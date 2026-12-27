# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.1.0] - 2026-12-27

PerchTail 1.1.0 adds a one-click server upgrade, maintenance mode, notifications by email and Slack, notifications of PerchTail's own problems, the audit log export and logs in the Elastic Common Schema. It also carries security fixes: upgrade the server and the push agents. Read Upgrading first.

### Upgrading

Make a backup first, upgrade the server, then the push agents. What can stop something from working comes first; [Upgrading to 1.1.0](docs/upgrade.md#upgrading-to-110) has the steps for each point. The guides' upgrade steps use `python -m app.maintenance` and `PERCHTAIL_IMAGE`, which 1.0.x doesn't have: from 1.0.x, leave out the `maintenance on` step, and use this version's Compose file or change the image in yours. With `docker-compose.postgres.yml`, put `COMPOSE_FILE=docker-compose.postgres.yml` in `.env` before any `docker compose` command ([Upgrading with Docker](docs/upgrade.md#upgrading-with-docker)): without it Compose starts PerchTail on an empty SQLite database.

- **An install from source needs Python 3.13**: create a virtual environment with it before the upgrade's `pip install`. The Docker image and the Helm chart bring it.
- **Samba servers that speak SMB 3.1.1** must answer FileNormalizedNameInformation; from one that doesn't, PerchTail reads nothing after the upgrade. Update it, or use the push agent. Windows servers need nothing.
- **WinRM sources over a WinRS shell** now run `Add-Type` on the host at each read: where AppLocker, WDAC or an antivirus blocks it, files can't be read any more, and Tail is slower everywhere. **Behind the JEA endpoint**, run `Register-PerchTailJea.ps1` again on each host, where `Add-Type` must be allowed too; until then it works as before, without this version's check.
- **Push agents that redact**: upgrade them right after the server. Until then, content of a source with redaction on isn't shown.
- **A `.zip` whose entries overlap can't be read** any more, on the server and on upgraded agents: make it again with another tool.
- **Delegated administrators**: only a super admin now changes a role with **Manage users** or **Manage roles** that an account holds, or anything on another account with such a role, its name and email address included.
- **Alerts on the age of the last backup**: the `backup` job's last success is now the last scheduled backup made, not the last check of the schedule. Set your threshold above the backup interval.
- **Reports and SIEM rules on the audit log** see fewer entries of failed sign-ins (add `similar_events_folded` and `failures_over_limit`, or count the application log's lines) and more `access.denied`, with the reason `not_found`. Everything on standard output is now a JSON line, the web server's lines included; its access lines now also go to `LOG_DIR/perchtail.log`, which fills faster.
- **Usernames**: a new local account takes at most 40 characters, `INITIAL_ADMIN_USERNAME` included, and a sign-in at most 254. Existing accounts keep theirs, but a local account with a name over 254 characters can't sign in: replace it before the upgrade.
- **Files with a Windows reserved name** (`aux.log`, `con.txt`) can't be opened or downloaded on SMB (Samba included) and WinRM sources, or on push agents on Windows: rename them.
- **SSH folders where files are created or removed all the time** can now answer "Not found on the source" when they change during three listings in a row: try again ([docs/troubleshooting.md](docs/troubleshooting.md)).
- **Docker Compose**: with this version's Compose files, `docker compose up` starts the published image, or the one `PERCHTAIL_IMAGE` names in `.env`; run `docker compose build` first to run your checkout.
- **Kubernetes**: nothing changes unless you install the updater's chart; then the startup probe and the updater's `readyTimeout` must cover the migrations and a restore ([docs/kubernetes.md](docs/kubernetes.md#one-click-upgrade)).
- **Outbound traffic**: once per new release, the update check also downloads its signed image manifest from `github.com`, which redirects to `objects.githubusercontent.com` or `release-assets.githubusercontent.com`; allow them if you filter outbound traffic.
- **YAML imports** with aliases (`*name`) are refused ([docs/bulk-import.md](docs/bulk-import.md#how-an-import-works)).
- **Opening a file on a push agent source** shows its total size and a progress bar only once the agent is upgraded.

### Security

This version carries security fixes for the server and the push agent. Upgrading both is recommended for every installation. These fixes are not in 1.0.x: upgrade to 1.1.0 to get them.

- SSH and local sources check, after opening a file or folder, that it is still the one the rules were checked on, and refuse it otherwise. On SSH this narrows the window of a change made on the server during a read, but doesn't close it; the push agent does ([docs/security-model.md](docs/security-model.md#what-perchtail-does-and-doesnt-do)).
- SMB and WinRM sources check, on the file they opened, that it is the path asked for, and refuse it otherwise. Before SMB 3.1.1 the check can't cover the folders above the file ([docs/source-setup.md](docs/source-setup.md#4-protocol-version-and-auth)).
- A `.zip` whose entries overlap, or whose member's own header names another member, is refused as unreadable, on the server and on the push agent.
- A folder ZIP checks access and rules again before each file. It ends there, incomplete and audited, when the user can no longer download from the source, or when its redaction rules or connection settings change; a file the rules no longer show is left out ([docs/audit-events.md](docs/audit-events.md#access-to-sources-and-files)).
- A folder ZIP leaves out, and lists in `SKIPPED.txt`, files whose names aren't safe to extract on every system. A drive letter at the start of an archive member's name is dropped.
- Content redacted on a push agent is shown only when the agent ran the same version of the redaction engine as the server ([docs/redaction.md](docs/redaction.md#where-content-is-redacted)).
- Sign-in attempts and single sign-on answers are checked more strictly.
- The access report and "Why can this user see…?" follow a delegated administrator's own access more strictly.
- An id that doesn't exist and one out of the caller's reach get the same answer, and both are now audited.
- Email addresses are checked more strictly: a value that isn't one plain address is refused.
- A webhook, Slack or SMTP address that PerchTail refuses gets one fixed message; the reason is only in the server's log. The SSO issuer's address is checked when it is saved, not only when it is used.
- The audit log's integrity check also detects the deletion of its most recent entries ([docs/audit-events.md](docs/audit-events.md#integrity)).

### Added

- **One-click server upgrade**, opt-in, for Docker Compose and for installs made with the Helm chart: a separate updater, the only part with the rights to replace PerchTail, checks the release's signatures, installs it by digest after a backup, and rolls back if the new version doesn't become ready. A super admin turns it on under Settings → Backups and updates; nothing changes without the updater. See [docs/upgrade.md](docs/upgrade.md#one-click-upgrade) and [docs/updater.md](docs/updater.md).
- **Maintenance mode**, from Settings → Backups and updates or with `python -m app.maintenance on|off|status`: users see a maintenance page, scheduled jobs pause, and open files reopen afterwards. See [docs/upgrade.md](docs/upgrade.md#maintenance-mode).
- **Notification channels** (Settings → Notifications): an alert notifies one to five webhook, email or Slack channels. By default an email or a Slack message says only the alert's name and how many lines matched. Each existing alert's webhook becomes a channel with the same URL and payload. See [docs/admin-guide.md](docs/admin-guide.md#notification-channels).
- **System event notifications**, off by default: super admins can be told when a source is unreachable, an agent is disconnected, a scheduled backup fails, the audit chain breaks, a new version is out or the encryption key is weak. See [docs/admin-guide.md](docs/admin-guide.md#system-events).
- **Audit log export** as CSV or JSON Lines, with the filters on screen. A JSON Lines export is signed and can be verified on the host with `python -m app.audit_verify_export`. See [docs/audit-events.md](docs/audit-events.md#exporting).
- **Logs in the Elastic Common Schema** with `LOG_FORMAT=ecs`, and a guide to sending the logs to a SIEM. See [docs/log-shipping.md](docs/log-shipping.md).
- **Session length, most sessions per user and a sign-in banner**, under Settings → Sign-in security. An upgraded install keeps `SESSION_TTL_HOURS` (now read as 1 to 720 hours), no limit and no banner until they are set. See [docs/configuration.md](docs/configuration.md#settings--sign-in-security).
- **Bookmark and tab shortcuts in the viewer**: F2, Shift+F2 and Ctrl+F2 for bookmarks, a bookmark column, copying the bookmarked lines, Alt+W and Alt+PageUp/PageDown for tabs, and tabs dragged to a new place. See [docs/user-guide.md](docs/user-guide.md#bookmarks).
- Each release publishes its source as `perchtail-<version>-source.tar.gz`, listed in the signed `SHA256SUMS`, and `python -m app.backup restore --replace-newer-schema` rolls a later PostgreSQL upgrade back without dropping the database (going back to 1.0.x still needs an empty one). See [docs/backup-and-restore.md](docs/backup-and-restore.md#rolling-back-an-upgrade).

### Changed

- The server runs on Python 3.13.
- The upgrade steps turn maintenance mode on before the backup, and end by confirming the new version with `/readyz`, which now names the version running. On Kubernetes the Updates card pins the image by its signed digest.
- Each user's access is kept in memory between requests, so browsing and Tail ask the database less. A change of access made in PerchTail still applies to the next request; `ACCESS_CACHE_ENABLED=false` turns this off.
- Opening or downloading a file that is still being written copies it up to the size it had when the copy started, and Tail brings the rest, so a fast-growing log opens sooner.
- Repeated failures of a sign-in, SSO or password recovery are folded into fewer audit entries: by locked address, by IPv6 /64, and at most 20 entries a minute in each of two groups of SSO callback failures. Every attempt still has its line in the application log. See [docs/audit-events.md](docs/audit-events.md#sign-in-and-sessions).
- A sign-in takes a username of at most 254 characters and a code of at most 64; a longer one is refused with 422.
- A password change no longer lengthens the session.
- The access log no longer carries the query string of each request.
- What a folder ZIP leaves out is audited in batches of 200. A folder ZIP, or a file redacted as it is sent, that is cancelled counts towards **Downloads per user** until its entries are saved. A folder ZIP being sent counts as use of the session at each file.
- A push agent refuses an archive member declared larger than `MAX_DECOMPRESSED_MB` before reading it, and stops reading a `.tar.gz` after 50,000 entries, as the server does.
- A YAML import refuses aliases, and takes at most 5000 folders, nested at most 32 deep. An alert's name is a single line.

### Fixed

- Reading a large file over SSH uses a bounded amount of memory: at most 4 MiB asked for and not yet written, whatever the file's size. Before, a read could now and then keep most of the file in memory and take much longer.
- An SSH source that stops answering while a file's content is read is reported as unreachable after one `REMOTE_READ_TIMEOUT_SECONDS`, not after two or as an internal error.
- An SSH connection the server closes before its banner, as sshd does over `MaxStartups`, is tried once more, and a failed connection is closed at once. A server that offers only refused algorithms no longer fills the log with tracebacks.
- A folder ZIP no longer stops short when one of its files is gone, has a name or path the source can't accept, or can't be read for lack of permission: the file is left out and listed in `SKIPPED.txt`. A file locked by another process still ends the ZIP.
- A path the source can't accept (a reserved or too long name, a link that loops, a file being deleted) answers as one that isn't there instead of a server or permission error. See [docs/audit-events.md](docs/audit-events.md#access-to-sources-and-files) for what is audited on each kind of source.
- Behind the JEA endpoint, a file deleted just before it is opened answers as one that isn't there instead of a server error.
- A name that isn't valid UTF-8 no longer breaks a folder listing: SSH sources and push agents leave it out, and it is hidden where a rule is a regular expression.
- A `.zip` that needs a newer zip version than PerchTail reads is refused as unreadable instead of failing with a server error.
- A failed scheduled backup stays failed in `/monitoring/health` and `/metrics` until one succeeds or scheduled backups are turned off.
- The update check no longer replaces the newest release seen with an older one.
- The sign-in page says again why an SSO sign-in failed.
- A sign-in with characters that can't be part of a password or code is refused instead of answering 500.
- On push agents that redact: loading earlier lines no longer shows a made-up redacted line, and a UTF-16 file cut in the middle of a character reads as on the server. A malformed answer from an agent is reported as a source error.
- Opening a file no longer fails, rarely, when another request removes one from scratch at the same moment.

## [1.0.1] - 2026-12-11

A security release. Upgrade the server, then the push agents from Settings → Agents.

### Security

- The push agent is built with `golang.org/x/net` 0.64.0, which fixes CVE-2026-97044 and CVE-2026-97047 (too much CPU spent on a very long host name, or on a response with very many trailers). Upgrade the agents from Settings → Agents once the server runs this version.
- The Docker image, and so the Helm chart, no longer carries setuid or setgid programs (`su`, `passwd`, `mount` and the like): a flaw in one of them, or in the glibc they load, can't give PerchTail's user more rights, even where `no-new-privileges` isn't set.

## [1.0.0] - 2026-12-11

The first stable release of PerchTail. It browses, opens, follows and downloads log files live from Linux and Windows servers, through a push agent or over SSH/SFTP and SMB, without keeping their content, with access scoped by environment, folder and source and redaction on the server or on the agent's host. What it does is in the [README](README.md) and the [guides](docs/).

### Upgrading
To upgrade an existing installation, make a backup first and read [Upgrading to 1.0.0](docs/upgrade.md#upgrading-to-100): among others, sessions unused for an hour end, everyone signs in again once, a weak `CREDENTIAL_ENCRYPTION_KEY` stops PerchTail from starting, and alert webhooks need `https://` when created or changed. Upgrade the push agents after the server.

## Before 1.0

The versions before 1.0.0 were development versions, and their notes are not reproduced here. To upgrade from one, see [Upgrading to 1.0.0](docs/upgrade.md#upgrading-to-100).
