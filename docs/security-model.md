# Security model

How PerchTail protects the logs it gives access to: what it trusts, what it stores, who can do what, and what it expects from its environment. Setup: [hardening.md](hardening.md); what is kept and for how long: [data-and-retention.md](data-and-retention.md); every recorded event: [audit-events.md](audit-events.md).
<!-- private -->
Written for whoever installs PerchTail, approves it or answers questions about it.
<!-- /private -->

## What PerchTail does and doesn't do

- **It only reads from sources.** No connector writes, deletes, renames or changes anything on a source; its service accounts need read access only ([source-setup.md](source-setup.md)).
- **It keeps nothing of the logs.** Opening or downloading always fetches fresh from the source into a private scratch folder (a plain local file is read in place), emptied when the file is closed, after 5 minutes unused and at every start. The database holds only names, sizes and modification times of rule-visible files and how far each alert has read each file; a webhook call waiting to be sent or retried holds its matching lines for at most an hour ([data-and-retention.md](data-and-retention.md#the-database)).
- **Rules decide what exists.** A path no rule makes visible can't be listed, opened, downloaded, searched or watched by an alert, by anyone, super admins included. A source with no rules shows nothing. On local, SSH and push-agent sources a link to something hidden, or out of the source's folders, is neither listed nor read; SMB and WinRM follow no link.
- **Access is denied unless a grant allows it**, checked on the server for every request.
- **Redaction**, when a super admin turns it on and a source has at least one effective redaction rule, replaces secrets, card numbers and personal data in what the viewer, Tail, alerts and downloads (while **Redact downloads too** is on, the default) send, for every user; a push agent from 0.7.0 on redacts on its own host, so the original never reaches PerchTail. Best effort ([redaction.md](redaction.md), [settings](configuration.md#settings--redaction)).
<!-- private -->
Following a file reads only what was appended. A link judged by where it leads covers a symlink, or a junction on a Windows agent, even when the link's own name is visible. The web interface only hides what the server would refuse anyway. Redaction applies to super admins too; alerts query the redacted lines and send only redacted lines to their webhook.
<!-- /private -->

## Trust boundaries

| Boundary | What crosses it | What protects it |
|---|---|---|
| Browser → reverse proxy | Requests and log content | TLS and HSTS at the proxy; `Secure`, `SameSite=Strict` session cookie ([hardening.md](hardening.md)) |
| Reverse proxy → PerchTail | The same, in plain HTTP | PerchTail on loopback or a private network only; `X-Forwarded-For` believed only from `TRUSTED_PROXIES` |
| PerchTail → sources | Credentials and read commands out, listings and content in | Each protocol's authentication and encryption ([Connections to sources](#connections-to-sources)); credentials encrypted at rest |
| Push agent → PerchTail | An outbound WebSocket from the agent; PerchTail never connects to it | `wss://` with the certificate checked, one enrollment token per agent, the agent confined to its base path |
| PerchTail → outside services | Only what an administrator configures, plus the daily release check ([data-and-retention.md](data-and-retention.md#what-leaves-the-installation)) | `https://` for the release check and the identity provider; webhooks and the identity provider limited to public addresses, no redirects followed; email only over TLS. New webhook URLs must be `https://` |
| PerchTail host and `/data` | Database, salt, pinned host keys, backups, logs, scratch | Folders readable by PerchTail's user only; secrets encrypted with a key kept outside `/data` |

An alert saved with `http://` before keeps sending unencrypted, flagged in the alerts list and logged as `alert.webhook_insecure` at each call.

<!-- private -->
Details of the table: a second agent connection with the same token replaces the first and is audited. Webhook targets and the identity provider are connected to at the address checked.
<!-- /private -->

Anyone who controls the PerchTail host, or holds both the database and `CREDENTIAL_ENCRYPTION_KEY`, can read every stored credential and re-sign the audit log. Protect both.

## Who can do what

### Roles and grants

Each user has one role. A role carries **global capabilities** (everywhere) and **grants**, which give **scoped capabilities** on a customer, folder or source and everything below it, including sources added later. A user can also be in **groups**, have **grants of their own** and hold **temporary grants** (given to them or one of their groups, until a set time, with a reason); these carry scoped capabilities only.

Global capabilities:

| Capability | What it allows |
|---|---|
| `manage_users` | Create, edit and deactivate users, reset local passwords, manage group membership, a user's own grants and temporary access (for a user or a group), within the admin's authority and never for themselves. |
| `manage_roles` | Create and edit roles, groups and their grants, within the admin's authority, never their own role or groups. |
| `manage_sso` | Configure the SSO provider and group-to-role mappings, and (with `manage_roles`) which identity provider group fills a PerchTail group. |
| `create_source` | With `manage_source` on the scope: add, edit, move and delete sources and folders, rename and delete customers, agent tokens, saved credentials and agent upgrades. Alone it reaches nothing. |
| `manage_system_settings` | Change the system settings pages and the Audit log page's settings. Only a super admin may turn folder-listing audit off, shorten the audit retention, require MFA for every local account (or stop requiring it), turn alerts and temporary access on or off, lengthen or turn off the idle session timeout, and change password recovery and redaction. |
| `view_audit_log` | Read the audit log. Implied by nothing else. |
| `manage_alerts` | Create and edit alerts on sources the user can view. |
| `view_access_report` | Generate the access report, limited to sources where the reviewer holds a capability (all for a super admin). Implied by nothing else. |
<!-- private -->
More on global capabilities: `manage_users` also reads the groups within the admin's authority and their members, and the active temporary access within it; it never touches the admin's own groups, grants or temporary access. The system settings pages are Settings → Source defaults, Sign-in security, Severity indicators, Explorer and limits, Alerts, Backups and updates, Monitoring. `manage_alerts` is separate because an alert sends matching lines to a webhook, so viewing a source doesn't imply it. `view_access_report` is read-only.
<!-- /private -->

Scoped capabilities:

| Capability | What it allows on the grant's scope |
|---|---|
| `view` | Browse, open and follow files. |
| `download` | Download files and folders. |
| `manage_rules` | Change the visibility rules only. |
| `run_now` | Start a file-name index pass. |
| `manage_source` | With `create_source`: add, edit, move and delete sources and folders, rename folders, rename and delete a customer (granted on the customer), agent tokens, saved credentials, agent upgrades. Alone: **Test connection** and its status. |

A **super admin** bypasses grants and alone reaches the system log source, creates customers, and configures redaction, email and configuration import and export.

### How access is decided

- A user holds the **union** of what their role, each group, their own grants and each unexpired temporary grant give. With nothing given, access is denied. The access report uses the same decision.
- Within one principal the most specific grant decides alone (source, then nearest folder, then customer), even when it gives less. Groups, own grants and temporary grants only add access; none takes away what another principal gives.
- A temporary grant gives nothing once its time has passed, checked on every request; a request started before (a download being sent) finishes. It needs a reason and ends at most `temporary_access_max_hours` (168 by default) ahead. Expired ones are deleted every minute (`access.expired`).
- Temporary access is off by default (`temporary_access_enabled`); only a super admin switches it. While off, none can be given (`access.denied`, reason `temporary_access_disabled`). Turning it off revokes the running grants the super admin picks (`access.revoked`, reason `feature_disabled`); the others run to their end and can still be revoked.
- Alerts are off on a new install (`alerts_enabled`), so no webhook is called until a super admin turns them on; only a super admin switches it (`access.denied`, reason `alerts_enabled_changed`). While off, no file is read and nothing is sent, the pending webhook calls (which hold matching lines) are dropped when it is turned off, and creating, changing or testing an alert is refused (`access.denied`, reason `alerts_disabled`).
- No group, own grant or temporary grant reaches the system log source.
- Customers and folders are listed only to users whose grants reach them; those outside, and sources the user holds no capability on, answer 404 as if absent; a delegated admin reading a role or group beyond their authority gets 404, editing or assigning one 403; a source reached without the capability needed answers 403.
- Every refusal to a signed-in user shows a neutral message and is recorded as `access.denied` with what was attempted and why; failed sign-ins and lockouts are recorded too ([audit-events.md](audit-events.md)). Not recorded: requests without a valid session (401), state-changing requests blocked by the cross-site check (403), and requests from an account that must first change its password or set up MFA (403).
<!-- private -->
One function decides every capability check. After a temporary grant expires, the next request is refused whether or not the grant has been removed yet. Lowering `temporary_access_max_hours` doesn't shorten one already given. Turning temporary access off revokes in the same transaction, and the super admin may pick all, some or none; the others keep giving access because access is resolved without reading the setting. A role, a group and a user's own grants each hold at most one grant per scope, so there is never a choice between two grants of one principal on the same scope; temporary grants are each a principal of their own.
<!-- /private -->

### Access is never widened by whoever administers it

A delegated administrator (`manage_users`, `manage_roles` or `manage_sso`, short of a super admin) can only give what they hold:

- No assigning, editing or acting on a role more powerful than their own (super admin, a global capability they lack, or a grant reaching further than theirs at that scope). What they hold is their access from role, groups and own grants, never their temporary grants.
- No resetting the password, ending the sessions, deactivating or changing the role of a user who holds more than they do, by any principal.
- No changing their own role, groups, own grants or temporary access, nor those of a group they are in. Only a super admin can.
- Groups, memberships, grants and temporary access are seen, given and revoked only within their authority at each scope.
- No acting on an account whose role has `manage_users` or `manage_roles` (password, deactivation, role, groups, own grants, temporary access), even within their authority. Only a super admin can.
- Grants and holdings are checked as a whole after each change; a change that would exceed the admin's authority is refused and undone.
- The last active super admin can't be deactivated or demoted; the built-in roles ("Super Admin", "No Access") can't be changed.
- An SSO user matching no mapping gets "No Access" at sign-in (the last active super admin keeps theirs). The identity provider sets the role and the memberships of groups naming an identity provider group, at each sign-in (audited with `via` `sso`); hand-added memberships, own grants and temporary grants stay and are removed by hand. A delegated `manage_sso` maps an identity provider group only to a role the administrator could assign themselves. Naming, changing or clearing a group's identity provider group takes `manage_sso` plus `manage_roles`; a membership added by sign-in can't be removed by hand (409). Only a super admin deletes or turns off the SSO provider.
- Customer names are unique: renaming to a name in use is refused (409), even when that customer is out of reach.
<!-- private -->
Why temporary grants don't count toward authority: access given for a few hours can't be used to give access to others. A delegated admin sees, changes or deletes only the groups whose grants are all within their authority, adds a user to a group only when both are within it, and sees and revokes only temporary access whose scope they reach and whose user or group is within their authority. The peer-admin rule exists so one delegated administrator can't take over another nor change what another holds. The whole-set check means removing one grant can't make another reach further. A sign-in moves an SSO user to "No Access" also when they had another role before. The `manage_sso` requirement for a group's identity provider group exists because it decides whom the identity provider puts in the group; a sign-in-added membership can't be removed by hand while the next sign-in would add it back. A delegated admin creates, changes or deletes only group mappings whose role is within their authority, placed before every mapping whose role isn't (the last matching mapping wins), and mappings to a role beyond their authority don't show them its name. The customer-name refusal tells a delegated admin that the name exists, and nothing else about it.
<!-- /private -->

### Rules on individual fields

- **Secrets are written, never read back.** Source credentials, the SSO client secret, the SMTP password and alert webhook URLs are stored encrypted and never returned; the API says only whether one is saved (for a webhook, its scheme, host and port). Password hashes, TOTP secrets and token hashes are never returned.
- **An SSO account's name, email, role and identity-provider-named group memberships come from the identity provider** at every sign-in; an administrator can't change name or email, and a role given in Settings → Users lasts until the next sign-in.
- **A username never changes**, so audit entries keep naming the same account.
- **Users change only their own profile**: display name, email (with the current password), password and MFA.
- **A few settings are super-admin only**, even with `manage_system_settings`: those under [Roles and grants](#roles-and-grants), and lengthening or turning off **End unused sessions after**.
<!-- private -->
These field rules hold whoever may otherwise read or change the object. An SSO account's name and email are shown read-only in My profile (an administrator changes only a local account's); hand-added group memberships of an SSO account aren't touched by sign-in. Changing one's email needs the current password since password-reset links go there; role and active state are an administrator's to change. Roles, groups and grants stay within the administrator's authority as described above: a role, group, grant, membership or group mapping beyond it can't be assigned, created or edited by a delegated administrator.
<!-- /private -->

### Signing in

- **Local accounts**: username and password, hashed with argon2id, under the policy in Settings → Sign-in security (12 to 128 characters by default; simple, common, leaked and personal passwords rejected; optional history, character classes and maximum age). Never "perchtail" or a word of **Words passwords can't contain**. Admin-created accounts change their password at first sign-in.
- **SSO**: OpenID Connect, one provider, authorization code flow with PKCE (S256), an `https://` issuer matching its discovery document, the provider reached only at public addresses without redirects (`SSO_ALLOW_HTTP_LOCALHOST=true` allows `http://` on loopback, for development only), and the ID token's signature, issuer, audience, expiry, issue time and nonce checked. 20 sign-in starts a minute per client address. A new account's username comes from `email` only with `email_verified: true`. SSO accounts never sign in with a password.
- **MFA** (TOTP, 10 single-use backup codes) is required of super admins, roles with a global capability, and every local account when **Require MFA for local accounts** is on (default on new installs). Until set up, the account can do nothing else. Turning one's MFA off needs the password, plus a code while MFA is on (a setup not yet confirmed needs only the password). Codes are accepted ±30 seconds, once each. SSO accounts rely on the identity provider's MFA.
- **Failed sign-ins**: `LOGIN_MAX_ATTEMPTS` (5) failures lock the username for `LOGIN_LOCKOUT_SECONDS` (5 minutes), and as many failures from one client address, whatever the usernames, lock that address (IPv6 by /64). Wrong current passwords or codes when changing password, email or MFA count too. An active local super admin with MFA is locked only from the failing address. Lockouts are kept in memory: a restart clears them.
- **Password recovery by email** is off by default, and never serves super admins, roles with a global capability, SSO accounts or accounts without email.
<!-- private -->
SSO details: the discovery document's endpoints must be `https://` too; the provider is connected to at the address checked; only asymmetric algorithms the provider announces are accepted, or RS256 when it announces none; `azp` is checked when there are several audiences; an administrator can't give an SSO account a password. MFA details: confirming MFA only completes an enrollment in progress; a code is accepted in its own 30-second step and the one before or after, so a clock off by about 30 seconds still works, and never after a later code has been used. The super admin lockout rule exists so an attacker can't lock the emergency account out from elsewhere.
<!-- /private -->

### Ways to authenticate

| Way | Who uses it | Factors | Limits | Where it is recorded |
|---|---|---|---|---|
| Local username and password, with TOTP | Local accounts, including the emergency super admins | Password, plus a TOTP or backup code when the account has MFA | 5 failures lock the username, and as many from one address lock the address, for 5 minutes (`LOGIN_MAX_ATTEMPTS`, `LOGIN_LOCKOUT_SECONDS`; kept in memory, cleared by a restart); the password policy | Audit log: `user.login`, `user.login_failed`, `user.login_throttled`, `user.mfa_required` |
| SSO (OpenID Connect) | SSO accounts | Whatever the identity provider asks for; PerchTail checks the ID token | 20 sign-in starts a minute per client address; finish within 10 minutes | Audit log: `user.login`, `user.sso_login_failed`, `user.sso_role_synced`; application log: `sso.callback.*`, `sso.login.*` |
| Password recovery by email | Local accounts without a global capability, with an email, while a super admin has turned it on | A single-use link to the mailbox; it sets a new password and signs nobody in | 10 requests per address in 15 minutes, 3 emails per account an hour, 20 link checks per address in 15 minutes; the link lasts 5 to 60 minutes (30 by default) | Audit log: `user.password_reset_requested`, `user.password_reset_completed`, `user.password_reset_failed` |
| Agent enrollment token | Push agents, on their WebSocket and when downloading an upgrade | One random 256-bit token per agent source, shown once, stored as SHA-256 | No lockout; a wrong token closes the connection; a second connection with the same token replaces the first | Audit log: `source.agent_token_regenerate`, `agent.connection_replaced`; application log: `agent.connected`, `agent.disconnected` |
| Monitoring token | Monitoring, on `/monitoring/health` and `/metrics`, and on `/healthz` and `/readyz` off loopback and outside `PROBE_ALLOWED_NETWORKS` | One random 256-bit token, stored as SHA-256 | `MONITORING_ALLOWED_NETWORKS` limits `/monitoring/health` and `/metrics`; a wrong token gets a bare 401 | Audit log: `monitoring_token.regenerate` |
<!-- private -->
Table details: MFA is required of administrators, and of every local account when **Require MFA for local accounts** is on. PerchTail checks the ID token, not how the user proved who they are. After a password reset by email the next sign-in still asks for the password and, with MFA, a code. Agent tokens have no lockout because a token that random can't be guessed; a wrong one closes the connection without saying why.
<!-- /private -->

There are no API keys or other long-lived user tokens: people use the web interface with a session.

### The emergency account

The first start creates a local super admin (`admin` by default, `INITIAL_ADMIN_USERNAME`) with a random password in `DATA_DIR/initial-admin-password`, readable by PerchTail's user only and deleted when the password is changed. Local super admins keep working while SSO is on or the identity provider is down. Keep at least two local super admins with MFA, their passwords and backup codes stored with your emergency credentials, and watch their sign-ins (`user.login`). An administrator can't turn off another user's MFA: an account that lost both authenticator and backup codes is deactivated and replaced.

### Sessions and the browser

- A session is a random 256-bit token in the `__Host-perchtail_session` cookie (`HttpOnly`, `SameSite=Strict`, `Secure`, `Path=/`, no `Domain`); only its SHA-256 is stored. With `SESSION_COOKIE_SECURE=false` (local HTTP tests only) it is `perchtail_session` without `Secure`. It lasts `SESSION_TTL_HOURS` (12) and ends sooner when unused for **End unused sessions after** (60 minutes by default). Signing in ends the browser's previous session.
- Sessions per account are unlimited; each user lists and ends their own in My profile, without a password.
- An SSO session is independent of the identity provider's: signing out of one doesn't sign out of the other, and disabling a user at the provider doesn't end an open PerchTail session (deactivate the account in Settings → Users). PerchTail doesn't read `acr` or `amr`; whether a second factor was asked is the provider's policy ([sso-setup.md](sso-setup.md#sessions-and-the-identity-provider)).
- Signing out deletes the session and sends `Clear-Site-Data: "cache"`. A password change ends the user's other sessions and renews the current token; turning MFA on or off ends the other sessions; an admin's password reset, a reset by email and deactivation end all of them. An admin with Manage users can end a user's sessions (a super admin only, for an account that manages users or roles), and a super admin can end every session but their own.
- **CSRF**: the `SameSite=Strict` cookie, plus refusal of state-changing requests whose `Origin` (or, failing that, `Referer`) names another host; a request carrying neither header relies on SameSite alone.
- **Response headers**: a Content-Security-Policy allowing only PerchTail's own scripts (`script-src 'self'`, no inline script; inline styles allowed for the editor, `form-action 'self'`), `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, a Permissions-Policy turning off unused features, `Cross-Origin-Opener-Policy: same-origin`. HSTS is set by the reverse proxy, preferably with `includeSubDomains` ([hardening.md](hardening.md#network)).
- API answers, file content included, carry `Cache-Control: no-store`. Downloads are always `application/octet-stream` with `Content-Disposition: attachment`, and folder ZIPs `application/zip`.
- Files aren't scanned for malware; PerchTail shows them as text, never runs or renders them. Downloaded files are the workstation's antivirus to check.
- A 422 is logged as `request.validation_failed` with the field names, never their values.
- The in-app help (**Help** in the user menu) is the guides shipped with PerchTail, rendered on the server with any HTML in them escaped, and filtered by role on the server: a section a role doesn't cover answers 404 like one that doesn't exist. Its images are served only to signed-in users, and SVG images with a Content-Security-Policy of their own, stricter than the rest (`default-src 'none'; style-src 'unsafe-inline'`: no script, nothing loaded), in case one is opened on its own.
- The web interface loads nothing from other sites: no CDN, web font, analytics or telemetry.
- `/docs`, `/redoc` and `/openapi.json` answer 404 unless `API_DOCS=true`.
<!-- private -->
The `__Host-` prefix makes a browser accept the cookie only from PerchTail's own host over HTTPS, so a site on a sibling subdomain or a page over plain HTTP can't plant or replace it. Idle time is recorded to the minute, and what the web interface asks on its own doesn't count as use; expiry is checked on the server at every request. Sessions are unlimited because each user sees all of theirs (start, last use, expiry, browser) and can end any; ending one asks for no password or code since it only takes access away. An SSO sign-in starts a session with the same lifetime and idle timeout as a local one. `Clear-Site-Data` makes the browser drop what it kept of PerchTail's pages. Inline styles are allowed because the viewer's editor injects them. The Permissions-Policy turns off camera, microphone, location and others. `includeSubDomains` also makes browsers use HTTPS on every subdomain of PerchTail's host name. `no-store` applies unless an answer sets its own, so neither the browser nor a proxy keeps a copy; the web interface's static files keep their caching. Attachments mean a downloaded `.html` or `.svg` is saved, never shown or run in PerchTail's origin; downloads are sent with `nosniff`, and a downloaded file is checked like any other file saved from a server.
<!-- /private -->

## Cryptography

| Key or secret | Algorithm | What it is for | Where it lives | How it is rotated | If it is lost |
|---|---|---|---|---|---|
| `CREDENTIAL_ENCRYPTION_KEY` and the per-install salt | Fernet (AES-128-CBC with HMAC-SHA256), key derived with PBKDF2-HMAC-SHA256 (600,000 iterations) from the key and a random 16-byte salt | Source credentials, SSO configuration, TOTP secrets, SMTP password, webhook URLs | Key in the environment or `CREDENTIAL_ENCRYPTION_KEY_FILE`, never in the database; salt in `DATA_DIR/credential_salt` | `python -m app.rotate_credential_key` ([credential-key-rotation.md](credential-key-rotation.md)); the salt stays for life | Every stored secret must be entered again; MFA users sign in with a backup code ([backup-and-restore.md](backup-and-restore.md#what-the-keys-and-the-salt-protect)) |
| Audit chain key | HMAC-SHA256, key derived from `CREDENTIAL_ENCRYPTION_KEY` and the salt | Signs each audit entry with the previous entry's hash | Never stored | With `CREDENTIAL_ENCRYPTION_KEY`; the rotation re-signs every entry | Older entries fail the integrity check but stay readable |
| File-start keys | HMAC-SHA256, one key per source | Lets Tail and alerts recognise a replaced file without keeping its bytes | Never stored | With `CREDENTIAL_ENCRYPTION_KEY` | Alerts reread watched files once from the top and may resend lines |
| `BACKUP_ENCRYPTION_KEY` (optional; else `CREDENTIAL_ENCRYPTION_KEY`) | AES-256-GCM in 1 MiB authenticated blocks, per-file key via HKDF-SHA256 and a random 16-byte salt | Encrypts backups | The environment | Set a new value; keep the old one as long as backups made with it | Those backups can't be opened |
| Release signing key | Ed25519 | Signs the agent binaries' `SHA256SUMS` and the image digest (`perchtail-image.json`); agents install portal upgrades only with a valid signature from it or from the reserve key | Public key in every agent and the repository; private key only with the release process | Releases are signed with the reserve key, which agents already trust, and a new reserve is embedded; agents knowing neither key are upgraded by hand | Portal upgrades go on with releases signed by the reserve key; manual install after [verifying the release](verifying-releases.md) still works |
| Reserve release key | Ed25519 | Trusted by every agent next to the release signing key, so that key can be replaced without upgrading each agent by hand | Public key in every agent and the repository; private key kept offline only, never on GitHub or in CI | Becomes the release signing key in a rotation; a new reserve is generated and embedded | If both keys are lost, portal upgrades stop; manual install still works |
| Local passwords, previous passwords, MFA backup codes | argon2id, salted | Checks without keeping the value | The database, hashes only | Rehashed with new parameters at the next sign-in | Nothing to lose: reset the password |
| Session, password-reset, agent and monitoring tokens | 256 random bits, stored as SHA-256 | Recognises a token without keeping it | Hashes in the database; the token only with its holder | Sessions and reset links expire; agent and monitoring tokens are regenerated in Settings, which ends the old one | Generate again; the database alone signs nobody in |
| TLS | The platform's TLS defaults (PerchTail sets no minimum version of its own) | Users to the proxy; PerchTail to the identity provider, webhooks, SMTP, WinRM over HTTPS, a remote PostgreSQL (unless `DATABASE_REQUIRE_VERIFIED_TLS=false`) and the release check; agents to PerchTail; certificates checked | Proxy certificate on the proxy; WinRM CAs in `DATA_DIR/winrm_ca/`, the SMTP CA in the database | As your CA requires ([hardening.md](hardening.md#network)) | Connections stop until replaced |
<!-- private -->
Table details: Fernet's key may be in `.env`. The audit chain key is derived with PBKDF2-HMAC-SHA256 and a label of its own, at every start; the rotation re-signs in the same transaction; entries signed before a lost key keep their content readable. File-start keys are derived with HKDF-SHA256 from a root derived like the audit chain key, when needed. A lost backup key doesn't affect the running installation. The release private key is never in the repository or the image; the public key is in the repository at each release's tag. argon2id uses the `argon2-cffi` defaults with a random salt in each hash; a hash made with older parameters is replaced at the next successful sign-in. Tokens come from the operating system's generator.
<!-- /private -->

SSH, SMB and WinRM use their own protocols' encryption ([Connections to sources](#connections-to-sources)). Every algorithm comes from a maintained library (`cryptography`, `argon2-cffi`, Python's `hashlib`, `hmac`, `secrets`, Go's `crypto/ed25519`). A change of algorithm or parameters is never a setting: it comes in a release with a migration that re-encrypts or re-signs, and the release notes say so (argon2id hashes move as users sign in).
<!-- private -->
PerchTail implements no algorithm itself. What it encrypts carries a version (a Fernet token its version byte, a backup the format version in its header), which is what makes a migration possible, as the key rotation does; argon2id is the exception because each hash carries its parameters.
<!-- /private -->

Never stored in readable form: local and previous passwords and MFA backup codes (argon2id), and session, password-reset, agent enrollment and monitoring tokens (SHA-256).

- PerchTail refuses to start with the shipped `changeme` key or a weak key (under 32 bytes decoded, or under 128 bits of estimated entropy). `CREDENTIAL_KEY_REFUSE_WEAK=false` lets it start with a key that fails the strength check, with warnings, while the key is rotated; the shipped `changeme` is always refused.
- It refuses to generate a new salt while data encrypted under the old one exists, so a lost salt is noticed.
- With PerchTail stopped, `python -m app.rotate_credential_key` re-encrypts every secret and re-signs the audit chain in one transaction; it refuses to run if the chain is already broken.
- The key and the salt are useless without each other. Keep the key off the host, reachable if the host is lost ([backup-and-restore.md](backup-and-restore.md)).
<!-- private -->
The salt refusal exists rather than silently making every secret unreadable. Rotation guide: [credential-key-rotation.md](credential-key-rotation.md).
<!-- /private -->

## The audit log

Every administrative change, sign-in and sign-out, file opened, followed or downloaded, search and permission refusal is recorded with who, when, from which address and session, and on what. Entries are chained with HMAC-SHA256 under a key not computable from the database, so changing, reordering or deleting an entry other than the newest ones, or moving the anchor, is detected by the daily integrity check. Deleting the most recent entries is not detected, as PerchTail keeps no copy of the chain's last hash outside the database: send the log to an external store if that matters. Retention is 365 days by default (at least 90, or forever); only a super admin shortens it. Details: [audit-events.md](audit-events.md).

## Connections to sources

| Protocol | Encryption and identity | The safer setting |
|---|---|---|
| SSH/SFTP | SSH; host key pinned in `DATA_DIR/ssh_known_hosts`, a changed key refused | `SSH_HOST_KEY_POLICY=strict` refuses keys not added by hand; the default `tofu` pins on first connection |
| SMB | NTLM; signing required by default (**Require signing**, per source) | **Encrypt** (SMB 3), ticked for new sources; signing off shows a warning |
| WinRM | HTTPS (5986) with the certificate checked, optionally against the source's CA; HTTP when chosen, or with no scheme set on a port other than 5986; the editor warns on HTTP | A JEA endpoint with the read-only role in [examples/jea](examples/jea/README.md); WinRM without JEA shows a warning |
| Push agent | Dials out over `wss://`, refuses `ws://` unless `PERCHTAIL_ALLOW_INSECURE=true`; authenticates with its token; files are read only from agents 0.7.0 or later | Keep the base path to the log folders; `PERCHTAIL_REMOTE_UPGRADE=false` where portal upgrades must never happen |
| Local | Files on the PerchTail host, only under `LOCAL_SOURCE_ROOTS` (empty by default: disabled) | Mount host logs read-only |
<!-- private -->
WinRM sources with no scheme set are those saved before 0.5.0 or imported without `winrm_scheme`. JEA means the account needs no remote shell or administrator rights. Agents from 0.7.0 are required because they say where links lead.
<!-- /private -->

Paths are kept inside the source's folders, and reads are bounded in size, time and concurrency (`MAX_FETCH_MB`, `MAX_DECOMPRESSED_MB`, `REMOTE_READ_TIMEOUT_SECONDS`, Settings → Explorer and limits). Archives are read at most 50,000 entries deep. Links are handled as under [What PerchTail does and doesn't do](#what-perchtail-does-and-doesnt-do); a WinRM source reads only paths on a drive of its host. User regular expressions and globs that run on the server (rules, search, alerts, redaction) run in linear time (RE2); severity indicators run in the browser, where one that takes too long is turned off.
<!-- private -->
A `.tar.gz` lists its first 50,000 entries, and a `.zip` stating or holding more is refused before its index is loaded, on the server and on push agents. On local, SSH and push-agent sources the rules see both the path asked for and where it really leads, and a push agent reads a file only once the server has checked the rules on its target; SMB and WinRM refuse junctions and symlinks. Severity indicators are saved in the same syntax and run in a Web Worker.
<!-- /private -->

## Input limits

Every request is checked on the server against a typed model: a wrong type, out of range or too long answers 422 (logged as `request.validation_failed`, field names only), and unknown fields are ignored.
<!-- private -->
This holds whatever the web interface already checked.
<!-- /private -->

| What | Limit |
|---|---|
| Display name, email | 100 and 254 characters |
| Password | Between the policy's minimum and maximum (12 and 128 by default; the maximum can be set from 64 to 1,024); a longer one is refused before it is hashed or checked |
| Words passwords can't contain | 50 words |
| Temporary access revoked as it is turned off | 10,000 per request |
| Visibility rules | 500 per source, 1,000 characters each, globs or RE2 regular expressions |
| Severity indicators | 1,000 characters each, globs or RE2 regular expressions |
| Redaction rules | 50 per scope (the system's, or a source's own), a name of 48 characters, a pattern of 1,000 characters in RE2 with a bounded compiled size and memory |
| Alerts | 100 per account; the query is plain text or an RE2 regular expression |
| File-name search | 500 characters |
| Folders a source reads | 20 by default (`source_max_roots`), never more than 100 |
| CA certificates (WinRM sources, the SMTP server) | 64 KiB |
| YAML import | 1,000,000 bytes and 5,000 sources per file |
| Folder listing | `listing_max_entries` entries (5,000 by default, 100 to 20,000); a push agent lists at most 50,000 entries of a folder |
| Archives | A `.tar.gz` is listed up to its first 50,000 entries; a `.zip` stating or holding more than 50,000 is refused |
| File size | `MAX_FETCH_MB` fetched and `MAX_DECOMPRESSED_MB` decompressed (2,048 each); over either, 413 |
| Concurrent work | Connector slots in all, per source and per user, and downloads per user (Settings → Explorer and limits); over a limit, 503 with `Retry-After` |

PerchTail sets no overall request body size: the reverse proxy's applies (nginx's `client_max_body_size` is 1 MB by default; 2 MB fits a YAML import at its limit).

Checks across values:

- A source in a folder belongs to that folder's customer; a folder nests only under a folder of the same customer, never under itself or its subfolders.
- At most one grant per scope per role; each grant has at least one capability.
- An alert watches one source, folder or customer at most; its webhook URL must be `https://` and resolve only to public addresses.
- A WinRM source reads only drive paths; a local source only folders under `LOCAL_SOURCE_ROOTS`.
- A regular expression RE2 can't compile (backreferences, lookaround) is refused when saved.
<!-- private -->
A refused regular expression never reaches the server's matching.
<!-- /private -->

## What PerchTail expects from its environment

- A reverse proxy terminating TLS and setting HSTS. PerchTail speaks plain HTTP and must not be reachable from users' networks except through the proxy.
- A clock kept right by NTP: sessions, lockouts, reset links, TOTP and audit timestamps depend on it.
- `CREDENTIAL_ENCRYPTION_KEY` (and `BACKUP_ENCRYPTION_KEY`) random and kept off the host; `CREDENTIAL_ENCRYPTION_KEY_FILE` reads it from a mounted secret.
- `DATA_DIR` on a local disk, readable by PerchTail's user only, with backups copied off the host.

[hardening.md](hardening.md) goes through each of these.

## Releases and vulnerabilities

Reporting a vulnerability, fix timelines and supported releases: [SECURITY.md](../SECURITY.md). Checking that an image, agent binaries and SBOMs are the published ones: [verifying-releases.md](verifying-releases.md).
