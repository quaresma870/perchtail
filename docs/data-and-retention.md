# Data and retention

This page lists what PerchTail keeps, where, how it is protected, how long it stays, how it is removed, and what leaves the installation. Nothing from the logs PerchTail gives access to is kept: file content only passes through a short-lived scratch file ([Scratch](#scratch)). Encryption of stored secrets: [security-model.md](security-model.md#cryptography).

## How the data is classified

| Class | What it covers | How it is protected |
|---|---|---|
| Secrets | Source credentials, the SSO client secret, the SMTP password, notification channel URLs and recipients, TOTP secrets, `CREDENTIAL_ENCRYPTION_KEY`, `BACKUP_ENCRYPTION_KEY`, the credential salt; passwords, backup codes and tokens, kept only as hashes | Encrypted or hashed; never returned by the API or written to the logs or the audit log; keys outside the database (preferably outside the host); files readable by PerchTail's user only; backups encrypted |
| File content | What users open, follow and download, and the lines an alert sends | Never stored: passes through scratch and is sent with `Cache-Control: no-store`; reached only through a grant and the source's rules; redacted when redaction applies; a pending notification (webhook, Slack or email) keeps its lines one hour at most |
| Personal data | About PerchTail's users: username, display name, email, identity provider identifiers, sign-in times, each session's browser, and in the audit log what they did and from which address | Shown only to the user and to admins whose capabilities cover it (`manage_users`, `view_audit_log`, `view_access_report`); kept as [Users](#users) says; sent outside only in emails to that user |
| Configuration | Customers, folders, sources, rules, roles, groups and their members, grants (role, group, own and temporary), group mappings, severity patterns, redaction rules, system settings | Read and changed only within a role's grants and capabilities, every change audited; in the database and its encrypted backups; a temporary grant is deleted within a minute of its end (`access.expired` in the audit log) |
| Metadata | The file-name index, alert reading positions, job runs, the audit chain's state, application logs | Not encrypted by PerchTail (encrypt the disk); the index is filtered by grants and current rules at every search; logs readable by PerchTail's user, and in the web interface by super admins only |

## The database

The database is `DATA_DIR/perchtail.db` (SQLite) unless `DATABASE_URL` points elsewhere. `DATA_DIR` and its files are readable by PerchTail's user only.

| What | Contents | Protection | How long | How it is removed |
|---|---|---|---|---|
| Configuration | Customers, folders, sources, rules, severity patterns, redaction rules, system settings, the SSO provider and group mappings, the SMTP server | Secrets in it encrypted | Until changed or deleted | Deleting it in Settings, at once |
| Source credentials | Usernames, passwords, SSH keys | Encrypted (Fernet) | Until replaced or the source is deleted | With the source |
| SSO provider and SMTP secrets | OIDC client secret, SMTP password | Encrypted (Fernet) | Until replaced or removed | Removing the provider or the SMTP server |
| User accounts | Username, display name, email, role, sign-in method, SSO subject and issuer, last sign-in, MFA state, preferences | Passwords and backup codes as argon2id hashes; TOTP secrets encrypted | Accounts are deactivated, never deleted ([Users](#users)) | Not removed |
| Previous passwords | argon2id hashes | Hash | Only as many as the password-history rule needs | Dropped as the history moves on, or when the rule is off |
| MFA backup codes | argon2id hashes, with when each was used | Hash | Until regenerated or MFA is turned off | Replaced as a set |
| Sessions | SHA-256 of the token, User-Agent, created, last seen and expiry times | Hash | `session_lifetime_hours` (**Sessions last**, 1 to 720; `SESSION_TTL_HOURS`, 12, until one is saved) at most from sign-in, kept through a password change | Sign-out, unused past `session_idle_minutes` (60), ended by the user or an admin, password change or reset (the current session gets a new token), MFA turned on or off (the user's other sessions), account deactivated, ended at a sign-in past `session_max_per_user` (the ones used longest ago), made to end sooner when the lifetime is shortened, hourly purge once expired |
| Password-reset links | SHA-256 of the token, fingerprints of the password and email, expiry | Hash | 5 to 60 minutes (30 by default) | When used or replaced, and by the hourly purge once expired |
| Agent and monitoring tokens | SHA-256 of each agent's enrollment token and of the monitoring token | Hash | Until regenerated | Regenerating; an agent's goes with its source |
| Audit log | Who did what, when, from which address, User-Agent and session, on which target, with details (file paths, search queries, the username of a failed sign-in, old and new values) | HMAC hash chain; never passwords, tokens or file content | 365 days (Settings → Audit log, at least 90, `0` for ever) | Daily purge, itself recorded ([audit-events.md](audit-events.md#retention)) |
| File-name index | Path, size and modification time of each rule-visible file | Not encrypted; filtered by grants and current rules at every search | While the file exists and is visible; refreshed every 30 minutes by default | A rule change drops what it hides at once; turning a source's index off, disabling the source, changing its host or folders or deleting it drops all its names; turning the index off in Settings → Source defaults stops passes and searches but keeps what was indexed |
| Alerts | Name, query, scope, file glob, owner, last run and errors, the channels they notify | Not encrypted | Until deleted | Deleting the alert or what it watches |
| Notification channels | Name, kind, owner, the URL (webhook, Slack) or the recipients (email, PerchTail users), whether names and lines are sent, last delivery and errors | URL and recipients encrypted, never returned by the API (only the URL's scheme, host and port); not in the YAML export | Until deleted | Deleting the channel |
| Alert reading position | Per alert and file: path, byte offset, keyed hash of the first 64 bytes | Not encrypted; never content | While the alert exists | With the alert, or when its source changes host or folders |
| Pending notifications | One per channel, and one per recipient of an email channel (with that recipient's user id): up to 50 matching lines of up to 2,000 characters, source name and file path, or a count of matches held back | Not encrypted; redacted when redaction applies | Until sent, or one hour of retries | Sent or given up, channel or alert off or deleted, or its owner may no longer create alerts or view the source of its lines (the latter audited as `alert.delivery_dropped`) |
| Agent upgrade history | Who asked, versions, times, result | Not encrypted | While the source exists | With the source |
| Operational state | Last run of each job, last release check, audit chain anchor and last verification | Not encrypted | Overwritten at each run | Replaced in place |

## Files next to the database

| Where | What | How long | How it is removed |
|---|---|---|---|
| `DATA_DIR/credential_salt` | The per-install salt the keys are derived from | Life of the installation; never lose it | Never; it goes with the database |
| `DATA_DIR/ssh_known_hosts` | Pinned SSH host keys | While a source uses the host | When the last source using it is deleted or changes host or port (`source.pins_removed`) |
| `DATA_DIR/winrm_ca/` | CA certificates of WinRM sources | While a source uses it | When the last source using it is deleted or changes it |
| `DATA_DIR/initial-admin-password` | The first super admin's temporary password, on a fresh install | Until that password is changed | Deleted then |
| `DATA_DIR/.audit-chain-started` | When the audit chain started, with the first signed entry's id | Life of the installation | Never; a restore puts it back |
| `DATA_DIR/.perchtail.lock` | The running instance's host, PID, version and start time | While PerchTail runs | Released when the process ends |

## Scratch

`SCRATCH_DIR` holds the content of files users open, follow or download, while they do; the folder and its files are readable by PerchTail's user only. When redaction applies, only the redacted copy stays there, and a push agent of 0.7.0 or later sends only redacted content.

A scratch file is deleted when the viewer closes it and no one else holds it, after `SCRATCH_IDLE_SECONDS` (5 minutes) unused, when scratch exceeds `SCRATCH_MAX_GB` (oldest unused first), and at every start; never while it is still being fetched, redacted or sent. Scratch isn't encrypted: keep `SCRATCH_DIR` on a disk only the host can read, or in memory.

## Logs

### Application logs

`LOG_DIR` holds PerchTail's own logs: requests, background jobs, errors, and one line per audit event. They never hold passwords, tokens, request bodies or file content; they do hold file paths, source names and error messages. The folder is readable by PerchTail's user only, and in the web interface by super admins only.

The active file rotates at `LOG_MAX_FILE_MB` (100) or at midnight; rotated files are compressed and deleted after `LOG_RETENTION_DAYS` (30) or once all logs exceed `LOG_MAX_TOTAL_MB` (2048), oldest first. Logs also go to standard output, kept by the container runtime or journal under its own retention.

### Every log, layer by layer

| Log | What it records | Where | Who can read it | How long |
|---|---|---|---|---|
| Audit log | Who did what, when, from where, on which target ([audit-events.md](audit-events.md)); database rows in an HMAC hash chain | The database | Roles with `view_audit_log`, in Settings → Audit log | 365 days by default (at least 90, or for ever) |
| Application log | Requests worth noting, jobs, connector and delivery errors, settings warnings, one line per audit entry, and the web server's start, stop and unexpected errors and one line per HTTP request (method, path without its query string, status, HTTP version, and the address of the connection: the proxy's, behind one); never secrets, request bodies, query strings or content; JSON lines in the `LOG_FORMAT` format | Standard output and `LOG_DIR/perchtail.log` | PerchTail's user; super admins in the web interface; whoever reads the container's or service's output | `LOG_DIR`: 30 days or 2,048 MB; standard output: the runtime's or journal's |
| Reverse proxy | Each request as the proxy logs it, usually with client address and URL | The proxy's host | Its administrators | Its configuration |
| Push agent | Connection, upgrades, errors, one plain-text line each; never file content | Standard error on its host, kept by the service manager (journal, or a file with NSSM) | The host's administrators | The host's configuration |
| PostgreSQL, when used | What the server is set to log | The database server | Its administrators | Its configuration |

To keep a copy off the PerchTail host, send standard output, or `LOG_DIR`, to a syslog server or SIEM ([hardening.md](hardening.md#sending-logs-off-the-host)).

## Backups

`BACKUP_DIR` holds encrypted backups of the database, the salt and the pinned SSH host keys, made by `python -m app.backup create` or on a schedule (every 24 hours on a new install). They hold everything the database does: the last `BACKUP_KEEP` (7) manual and scheduled backups and the last 3 `pre-upgrade` ones are kept, older ones deleted. Copies off the host follow the retention you give them. A restore keeps the replaced data in `<DATA_DIR>.before-restore-<time>` until you delete it ([backup-and-restore.md](backup-and-restore.md)).

## The browser

PerchTail keeps no token and no file content in the browser's storage; the session cookie is `HttpOnly`. Local storage holds only the viewer panel's height; session storage (emptied when the tab closes) holds the Settings tables' sort and filters. Every API answer, file content included, is sent with `Cache-Control: no-store`; what a user downloads is theirs to keep or delete.

## Users

PerchTail keeps only the personal data listed above about its users. It keeps nothing about the people whose data may appear in the logs it gives access to, beyond file paths in the index and the audit log.

Accounts are deactivated, not deleted, so every audit entry keeps pointing at its account. Deactivating (Settings → Users) ends all its sessions, stops sign-in and its alerts, and voids any password-reset link. Its username, name and email stay; an admin can edit a local account's name and email (an SSO account's come from the identity provider). Its audit entries go with the retention purge like everyone else's. The access report flags accounts that haven't signed in for a chosen number of days ([admin-guide.md](admin-guide.md#access-review)).

## What leaves the installation

PerchTail sends no telemetry, usage statistics or crash reports, and the web interface loads nothing from other sites. These are its only connections:

| Connection | When | What is sent | How to turn it off |
|---|---|---|---|
| Release check: `https://api.github.com/repos/quaresma870/perchtail/releases/latest` | At most once a day, on by default | One unauthenticated GET, nothing about the installation | **Settings → Backups and updates**, card **Updates**, or `UPDATE_CHECK=false` (the request is then never made) |
| A new release's signed image manifest: `https://github.com/quaresma870/perchtail/releases/download/v<version>/perchtail-image.json` and `.sig`, redirected to `objects.githubusercontent.com` or `release-assets.githubusercontent.com` | Once per newer release the release check finds, until it verifies | Two unauthenticated GETs, nothing about the installation | As for the release check |
| One-click upgrade, optional: PerchTail's [updater](updater.md), installed apart | PerchTail asks the updater when a super admin opens **Settings → Backups and updates** or upgrades from there, and around the restart of an upgrade. The updater connects out when it prepares an upgrade, and from its first one on refreshes Sigstore's root once a day until it restarts | To the updater, at `UPDATER_URL`: its token and the version to install. From the updater: unauthenticated downloads of the release from `github.com` and GitHub's download hosts, `ghcr.io` and `pkg-containers.githubusercontent.com`, and of Sigstore's root from `tuf-repo-cdn.sigstore.dev`; on Kubernetes it also calls the cluster's API server, at each of PerchTail's requests and during the upgrade. Nothing about the installation | Don't install it, and leave `UPDATER_URL` unset ([network access](updater.md#network-access)) |
| Sources | Browsing and opening, the reachability check (10 minutes) and the file-name index (30 minutes) | The source's credentials and read commands, over its protocol | Disable or delete the source; the check and index have switches in Settings → Source defaults and on each source |
| Alert webhooks | When an alert matches | Up to 50 matching lines (redacted when it applies), source name and file path, to the owner's `https://` URL; public addresses only, checked before each call, no redirects | Disable or delete the alert or the channel, or take `manage_alerts` away |
| Slack (`hooks.slack.com`) | When an alert with a Slack channel matches, and its tests | The alert's name and how many lines matched; source names and file paths, and up to 5 lines of 500 characters (redacted), only when the channel's owner turns them on. Slack keeps them, outside this installation | Disable or delete the channel or the alert, or take `manage_alerts` away |
| System event notifications | While **Send system notifications** is on (off by default), when a [system event](admin-guide.md#system-events) a system channel is subscribed to opens, is reminded or closes, and its tests | The event, since when, ids and a link; never log content. A webhook also gets the source's name; Slack only when the channel turns source names on; a system email never names a source and goes to the addresses a super admin typed, one per message | Turn **Send system notifications** off, or disable or delete the system channel or its subscriptions |
| SSO identity provider | Each SSO sign-in and **Test connection** | Discovery and key requests and the code exchange with the client secret, over `https://` to public addresses only | Remove or disable the provider |
| SMTP server | Password-reset links, the notice to a user's previous email address, test messages, and the emails of alerts' email channels | The message, always over TLS. An alert's email goes only to PerchTail users, each with only the lines of the sources they can view, and says the alert's name and how many lines matched; source names, file paths and up to 5 lines only when the channel's owner turns them on | Turn email off under **Settings → Email**; a user turns off the emails others' channels send them in **My profile** |

An alert saved before with `http://` keeps sending without encryption, with a warning in the alerts list and `alert.webhook_insecure` in the log. `SSO_ALLOW_HTTP_LOCALHOST=true` allows plain HTTP to an identity provider on localhost, for local development only.

`HTTPS_PROXY` is honoured for the release check. A push agent opens its own connection to PerchTail; when PerchTail has no copy of a newer agent release, an agent asked to upgrade downloads it from the project's GitHub releases from its own host, which `PERCHTAIL_REMOTE_UPGRADE=false` on that host prevents.
