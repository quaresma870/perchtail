# Security model

How PerchTail protects the logs it gives access to: what it trusts, what it stores, who can do what, and what it expects from its environment. Setup: [hardening.md](hardening.md); what is kept and for how long: [data-and-retention.md](data-and-retention.md); every recorded event: [audit-events.md](audit-events.md).

## What PerchTail does and doesn't do

- **It only reads from sources.** No connector writes, deletes, renames or changes anything on a source; its service accounts need read access only ([source-setup.md](source-setup.md)).
- **It keeps nothing of the logs.** Opening or downloading always fetches fresh from the source into a private scratch folder (a plain local file is read in place), emptied when the file is closed, after a few minutes unused and at every start. The database holds only names, sizes and modification times of rule-visible files and how far each alert has read each file; an alert notification (webhook, Slack or email) waiting to be sent holds its matching lines for at most an hour ([data-and-retention.md](data-and-retention.md#the-database)).
- **Rules decide what exists.** A path no rule makes visible can't be listed, opened, downloaded, searched or watched by an alert, by anyone, super admins included. A source with no rules shows nothing. On local, SSH and push-agent sources a link to something hidden, or out of the source's folders, is neither listed nor read; SMB and WinRM follow no link, and check on the file they opened that it is the path asked for (on SMB before 3.1.1 the check can't cover the folders above the file, see [source-setup.md](source-setup.md#4-protocol-version-and-auth)). Local and SSH sources check that what they opened is still what the rules were checked on; on SSH this narrows, but doesn't close, the window of a change made on the server itself during a read, as SFTP gives no way to open a file without following a link: where someone who must not see some files can write to a folder PerchTail reads, use the push agent. Rules are by path, so a hard link counts as the file it names ([source-setup.md](source-setup.md#principles-that-apply-to-every-protocol)).
- **Access is denied unless a grant allows it**, checked on the server for every request.
- **Redaction**, when a super admin turns it on for a source, replaces secrets, card numbers and personal data in what the viewer, Tail, alerts and downloads send, for every user; a push agent redacts on its own host, so the original never reaches PerchTail; the server trusts the agent's binary to do it, and shows its answer only when it names the rules sent and the server's own redaction engine version. Best effort ([redaction.md](redaction.md)).

## Trust boundaries

| Boundary | What crosses it | What protects it |
|---|---|---|
| Browser → reverse proxy | Requests and log content | TLS and HSTS at the proxy; `Secure`, `SameSite=Strict` session cookie ([hardening.md](hardening.md)) |
| Reverse proxy → PerchTail | The same, in plain HTTP | PerchTail on loopback or a private network only; `X-Forwarded-For` believed only from `TRUSTED_PROXIES` |
| PerchTail → sources | Credentials and read commands out, listings and content in | Each protocol's authentication and encryption ([Connections to sources](#connections-to-sources)); credentials encrypted at rest |
| Push agent → PerchTail | An outbound WebSocket from the agent; PerchTail never connects to it | `wss://` with the certificate checked, one enrollment token per agent, the agent confined to its base path |
| PerchTail → outside services | Only what an administrator configures (alerts' channels, and system event notifications, off by default, which never carry log content), plus the daily release check ([data-and-retention.md](data-and-retention.md#what-leaves-the-installation)) | `https://` for the release check, the identity provider and new webhook URLs; webhooks, Slack and the identity provider limited to public addresses, no redirects followed; email only over TLS |
| PerchTail host and `/data` | Database, salt, pinned host keys, backups, logs, scratch | Folders readable by PerchTail's user only; secrets encrypted with a key kept outside `/data` |

Anyone who controls the PerchTail host, or holds both the database and `CREDENTIAL_ENCRYPTION_KEY`, can read every stored credential and re-sign the audit log. Protect both.

## Who can do what

### Roles and grants

Each user has one role. A role carries **global capabilities** (everywhere) and **grants**, which give **scoped capabilities** on a customer, folder or source and everything below it, including sources added later. A user can also be in **groups**, have **grants of their own** and hold **temporary grants** (until a set time, with a reason); these carry scoped capabilities only.

| Global capability | What it allows |
|---|---|
| `manage_users` | Users, their groups, own grants and temporary access, within the admin's authority. |
| `manage_roles` | Roles, groups and their grants, within the admin's authority. |
| `manage_sso` | The SSO provider and its group mappings. |
| `create_source` | With `manage_source` on the scope: add, change, move and delete sources and folders. |
| `manage_system_settings` | The system settings pages; a few settings are for super admins only. |
| `view_audit_log` | Read the audit log. |
| `manage_alerts` | Alerts on sources the user can view. |
| `view_access_report` | The access report of who holds what, where. |

| Scoped capability | What it allows on the grant's scope |
|---|---|
| `view` | Browse, open and follow files. |
| `download` | Download files and folders. |
| `manage_rules` | Change the visibility rules. |
| `run_now` | Start a file-name index pass. |
| `manage_source` | With `create_source`, manage sources and folders; alone, test the connection. |

A **super admin** bypasses grants and alone reaches the system log source, creates customers, and configures redaction, email and configuration import and export.

### How access is decided

- A user holds the **union** of what their role, each group, their own grants and each unexpired temporary grant give. With nothing given, access is denied. The access report uses the same decision.
- Within one role, group or user, the most specific grant decides (source, then nearest folder, then customer), even when it gives less. Groups, own grants and temporary grants only add access; none takes away what another gives.
- A temporary grant gives nothing once its time has passed. Temporary access and alerts are each off until a super admin turns them on.
- Customers, folders and sources outside a user's grants answer as if they didn't exist.
- Every refusal to a signed-in user shows a neutral message and is recorded in the audit log with what was attempted and why; failed sign-ins and lockouts are recorded too.

### Access is never widened by whoever administers it

A delegated administrator (short of a super admin) can only give what they hold:

- They can't assign or change a role, group or grant reaching further than their own access, which never counts their own temporary grants.
- They can't act on a user who holds more than they do, nor change their own role, groups, grants or temporary access.
- Only a super admin acts on an account that manages users or roles.
- A change that would exceed the admin's authority is refused and undone.
- The last active super admin can't be deactivated or demoted, and the built-in roles can't be changed.
- An SSO user matching no group mapping gets the "No Access" role; the identity provider sets the role and the memberships of groups it fills at each sign-in.

Secrets are written, never read back: source credentials, the SSO client secret, the SMTP password and notification channel URLs and email addresses are stored encrypted and never returned, and password hashes, TOTP secrets and token hashes never leave the server. A username never changes, so audit entries keep naming the same account.

## Signing in and sessions

- **Local accounts** sign in with a username and password, hashed with argon2id, under the password policy in Settings → Sign-in security (simple, common, leaked and personal passwords rejected). Admin-created accounts change their password at first sign-in.
- **SSO** is OpenID Connect with one provider: the authorization code flow with PKCE, an `https://` issuer, and the ID token's signature, issuer, audience, expiry and nonce checked. SSO accounts never sign in with a password.
- **MFA** (TOTP with single-use backup codes) is required of super admins, roles with a global capability, and every local account when **Require MFA for local accounts** is on (the default on new installs). SSO accounts rely on the identity provider's MFA.
- **Failed sign-ins** lock the username, and the client address, for a few minutes after a few failures.
- **Password recovery by email** is off by default, and never serves administrators or SSO accounts.
- **The emergency account**: the first start creates a local super admin with a random password in `DATA_DIR`. Local super admins keep working while SSO is on or the identity provider is down; keep at least two, with MFA.
- **Sessions** are a random 256-bit token in a `__Host-` cookie (`HttpOnly`, `SameSite=Strict`, `Secure`), stored only as its SHA-256. They last 12 hours by default and end sooner when unused (60 minutes by default); a super admin can change how long they last, limit how many one user may have, and show a sign-in banner. Signing out, a password change, turning MFA on or off and deactivation end sessions; each user can list and end their own, and admins can end a user's.
- **The browser**: state-changing requests from another site are refused; a strict Content-Security-Policy, `frame-ancestors 'none'`, `nosniff` and a same-origin referrer policy are sent; API answers are `no-store`; downloads are always saved as attachments, never shown or run. The web interface loads nothing from other sites.
- There are no API keys or other long-lived user tokens: people use the web interface with a session. Push agents and monitoring each use a random token stored only as a hash.

## Cryptography

| Key or secret | Algorithm | What it protects | Where it lives |
|---|---|---|---|
| `CREDENTIAL_ENCRYPTION_KEY` and the per-install salt | Fernet (AES-128-CBC with HMAC-SHA256), key derived with PBKDF2-HMAC-SHA256 from the key and a random salt | Source credentials, SSO configuration, TOTP secrets, SMTP password, notification channel URLs and recipients | Key in the environment or a mounted secret, never in the database; salt in `DATA_DIR` |
| Audit chain key | HMAC-SHA256, derived from the key and the salt | Each audit entry, chained to the previous one | Never stored |
| `BACKUP_ENCRYPTION_KEY` | AES-256-GCM, per-file key via HKDF-SHA256 | Backups | The environment |
| Release signing key and reserve key | Ed25519 | The agent binaries' checksums and the image digest; agents install portal upgrades only with a valid signature | Public keys in every agent; private keys only with the release process, the reserve offline |
| Local passwords, previous passwords, MFA backup codes | argon2id, salted | Checked without keeping the value | The database, hashes only |
| Session, password-reset, agent and monitoring tokens | 256 random bits, stored as SHA-256 | Recognised without keeping the token | The database, hashes only |
| TLS | The platform's TLS, certificates checked | Users to the proxy; PerchTail to the identity provider, webhooks, SMTP, WinRM over HTTPS, a remote PostgreSQL and the release check; agents to PerchTail | Your certificates and CAs |

SSH, SMB and WinRM use their own protocols' encryption ([Connections to sources](#connections-to-sources)). Every algorithm comes from a maintained library; a change of algorithm or parameters comes in a release with a migration, never as a setting.

- PerchTail refuses to start with the shipped `changeme` key or a weak key.
- It refuses to generate a new salt while data encrypted under the old one exists, so a lost salt is noticed.
- `python -m app.rotate_credential_key` re-encrypts every secret and re-signs the audit chain ([credential-key-rotation.md](credential-key-rotation.md)).
- The key and the salt are useless without each other. Keep the key off the host, reachable if the host is lost ([backup-and-restore.md](backup-and-restore.md)).

## The audit log

Every administrative change, sign-in and sign-out, file opened, followed or downloaded, search and permission refusal is recorded with who, when, from which address, and on what; never file content. Entries are chained with HMAC-SHA256 under a key that can't be computed from the database, so changing, reordering or deleting an entry is detected by the daily integrity check. The newest entry's place in the chain is also signed under the key and kept outside the entries, so removing the most recent entries is detected too, and stays detected after new entries and restarts. Send the log to an external store to also detect a rollback of the whole database. Retention is 365 days by default; only a super admin shortens it. Details: [audit-events.md](audit-events.md).

## Connections to sources

| Protocol | Encryption and identity | The safer setting |
|---|---|---|
| Push agent | Dials out over `wss://` and refuses plain `ws://`; authenticates with its token | Keep the base path to the log folders; turn off portal upgrades on hosts where they must never happen |
| SSH/SFTP | SSH; host key pinned, a changed key refused | Strict host-key checking refuses keys not added by hand; the default pins on first connection |
| SMB | NTLM; signing required by default | SMB 3 encryption, on for new sources |
| WinRM (deprecated) | HTTPS with the certificate checked; HTTP only when chosen, with a warning | A JEA endpoint with the read-only role in [examples/jea](examples/jea/README.md) |
| Local | Files on the PerchTail host, only under folders the operator allows (none by default) | Mount host logs read-only |

Paths are kept inside the source's folders, and reads are bounded in size, time and concurrency. Regular expressions and globs given by users run in linear time on the server.

## What PerchTail expects from its environment

- A reverse proxy terminating TLS and setting HSTS. PerchTail speaks plain HTTP and must not be reachable from users' networks except through the proxy.
- A clock kept right by NTP: sessions, lockouts, reset links, TOTP and audit timestamps depend on it.
- `CREDENTIAL_ENCRYPTION_KEY` (and `BACKUP_ENCRYPTION_KEY`) random and kept off the host.
- `DATA_DIR` on a local disk, readable by PerchTail's user only, with backups copied off the host.

[hardening.md](hardening.md) goes through each of these.

## Releases and vulnerabilities

Reporting a vulnerability, fix timelines and supported releases: [SECURITY.md](../SECURITY.md). Checking that an image, agent binaries and SBOMs are the published ones: [verifying-releases.md](verifying-releases.md).
