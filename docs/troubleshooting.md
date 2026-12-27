# Troubleshooting PerchTail

Common problems with sources, sign-in, server limits and startup: the exact message PerchTail shows or logs, and what to do. Search this page for the text on your screen.

Related guides: [configuration.md](configuration.md) (every setting named here), [admin-guide.md](admin-guide.md), [user-guide.md](user-guide.md), [source-setup.md](source-setup.md), [agent-service.md](agent-service.md), [sso-setup.md](sso-setup.md), [install-from-source.md](install-from-source.md), the [JEA endpoint](examples/jea/README.md), [upgrade.md](upgrade.md), [monitoring.md](monitoring.md) and [backup-and-restore.md](backup-and-restore.md).

## Where to look first

### The server log

PerchTail logs one JSON object per line, to standard output and to `perchtail.log` in `LOG_DIR`:

- Docker: `docker compose logs perchtail` (the file is in `/data/logs` in the container).
- Install from source: `journalctl -u perchtail`, and the file in `LOG_DIR`.
- Super admins can also open the built-in source **PerchTail application logs** in the Viewer.

Each line has `event`, `level`, `timestamp` and, for a request, `request_id`, which is also the response's `X-Request-ID` header (browser developer tools, Network tab). The browser shows short messages; the details (paths, host keys, library errors) are only in the log, next to the request ID.

`LOG_LEVEL` is `INFO` by default (`DEBUG` for more). `LOG_QUIET_THIRD_PARTY=false` adds the protocol libraries' own `DEBUG` messages: set it only briefly, since they can include what is read from sources before redaction (PerchTail logs `logging.third_party_debug` at startup while it is set). Events worth an alert: [monitoring.md](monitoring.md#log-events-worth-alerting-on).

### "Can't reach PerchTail"

"Can't reach PerchTail — retrying…" means PerchTail, or the reverse proxy in front of it, doesn't answer; source statuses can't be trusted until it does. Check that the service runs, and the proxy's log.

## Source status and background checks

The dot before each source in the Viewer shows its last known status, the same for every user: **Reachable**, **Failing** (the tooltip gives the reason), **Not checked yet**, or for a push agent "Agent connected" / "Agent not connected (last seen ...)". Only errors reaching the source (host, credentials, SSH host key, TLS) make it failing, not a missing or locked file. Any operation that works sets it back to reachable.

Background checks: **Settings → Source defaults → Check sources in the background** (10 minutes by default, 0 off). Push-agent sources aren't checked.

- A check slower than twice `REMOTE_READ_TIMEOUT_SECONDS` plus 10 seconds fails with "The source didn't answer in time".
- After 3 failures in a row the source backs off (up to 30 minutes between checks and file-name index passes; `source.check.backing_off` in the log). Browsing is never blocked. **Test connection**, or "Check the connection now" next to the source in the Viewer, tries at once (needs **Manage sources**).

A disabled source isn't contacted: it answers "This source is disabled. An admin can turn it back on in its settings." (409, `source_disabled`), and Tail stops.

## Problems by connector

### Messages common to every connector

| Message | HTTP status | What it means |
|---|---|---|
| "Can't reach the source" | 502 | The host doesn't answer, the port is closed, the name doesn't resolve, or the connection stalled. |
| "Authentication to the source failed" | 502 | The username, password or key was refused. |
| "This source has no credential yet: set one in its settings" | 502 | No saved credential, often after a bulk import. |
| "The source account has no read permission for this path" | 403 | The account can't read that file or folder on the host. |
| "Not found on the source" | 404 | The path doesn't exist, the rules hide it, a link leads outside the base path or to something hidden, a folder was asked for as a file, the file or folder changed while it was read, or the source can't accept the name (a Windows reserved name such as `aux.log` on an SMB or WinRM source or a push agent on Windows, or one too long). The audit log records the reason of a refusal ([audit-events.md](audit-events.md#access-to-sources-and-files)). |
| "The file is locked by another process on the source" | 409 | Windows refused to open the file. |
| "The source's TLS certificate isn't trusted: its issuer is unknown, so add the issuing CA certificate to the source" | 502 | WinRM over HTTPS with a certificate from an unknown CA. |
| "The source returned an error" | 502 | Any other error; the log has the details. |

**Test connection** checks each base path and adds the failing one to the message, for example "Authentication to the source failed (base path: /var/log/myapp)".

### SSH / SFTP

- **"The server's SSH host key doesn't match the pinned one -- refusing to connect (possible man-in-the-middle). An administrator must verify and re-pin it."** Find out why first (rebuilt server, or something in the middle). Once you trust the new key, delete the host's line (`host` or `[host]:port`) from `SSH_KNOWN_HOSTS_PATH` (`/data/db/ssh_known_hosts` in Docker), keeping the file owned by the PerchTail user. No restart needed; with the default policy the next connection pins the new key.
- **"The server's SSH host key isn't pinned and the policy is strict"**: add the host's key first ([source-setup.md](source-setup.md#6-host-key-pinning)). With the default `tofu`, each new key is pinned on first connect and logged as `ssh.host_key_pinned` with its `SHA256:` fingerprint: compare it with the server's.
- **"The SSH server offers only algorithms PerchTail doesn't use (CBC ciphers, SHA-1 or MD5 MACs)"**: the server is older than OpenSSH 6.2 or its `Ciphers` and `MACs` settings leave only those. Add `aes256-ctr` or `aes256-gcm@openssh.com` to `Ciphers` and `hmac-sha2-256` to `MACs` in `sshd_config`, or update OpenSSH.
- **"Authentication to the source failed"**: wrong username, password or key, or the key isn't in `authorized_keys`. Keys: Ed25519, ECDSA or RSA, OpenSSH or PEM, without a passphrase ("Encrypted SSH private keys aren't supported; provide the key without a passphrase").
- **"Not found on the source" for the base path with a `ChrootDirectory`**: the base path is relative to the chroot, usually `/`.
- **Timeouts**: 10 seconds for the connection, the server's banner and the key exchange, then `REMOTE_READ_TIMEOUT_SECONDS` (60) for the login and every read; a stalled server gives "Can't reach the source".
- **"Can't reach the source" now and then, with `Error reading SSH protocol banner` in the log**: the server closed the connection before answering. PerchTail tries once more after a short pause (logged as `ssh.connect_retried`), so what you still see is the second attempt failing too. Check the server's `MaxStartups` and, on OpenSSH 9.8 and later, `PerSourcePenalties` (`sshd -T | grep -i -e maxstartups -e persourcepenalties -e logingracetime`), its log (`exceeded MaxStartups`, `penalty`), and any limit of connections per address in a firewall or load balancer in front of it.
- **Letter case**: include rules are case-sensitive on SSH (`**/*.log` doesn't show `APP.LOG`); exclude rules ignore case everywhere.
- **A link is missing or answers "Not found on the source"**: a symlink is shown only when it leads inside the base path to something the rules show. Check the rules against the target, not only the link's name. The audit log records the reason `link_target_hidden`. The same applies to local-disk and push-agent sources.
- **A file or folder answers "Not found on the source" once, then opens**: on SSH and local-disk sources, a file or folder that changes between the rules' check and the read (on SSH, also a folder whose entries keep changing while it is listed, which is listed up to three times first) is refused as if it didn't exist. Try again. The audit log records the reason `changed_during_read`, and the application log `local.path_changed_during_read` or `ssh.path_changed_during_read` with the path asked for.

### SMB

- **Base path is the share name, not a drive path.** Saving refuses the wrong kinds:
  - "SMB Base path is a share name, not a drive path like C:\Logs. Share the log folder on the server (see docs/source-setup.md), or use the push agent to read a drive path"
  - "SMB Base path is the share name only -- the server goes in Host, not in the path" (a path starting with `\\`)
  - "SMB Base path is the share name, optionally with a folder inside it (e.g. Logs or Logs\App) -- use Browse to pick one" (an empty path)
- **"C$ is an administrative share. Share exactly the log folder instead (see docs/source-setup.md) so the account can't read the whole disk"**: also for any drive share, `ADMIN$` and `IPC$`. Create a share for the log folder ([source-setup.md](source-setup.md#2-scope-the-share)).
- **"That share doesn't exist on the server. For SMB, Base path is a share name (e.g. AppLogs), not a drive path."** **Browse…** lists the shares the account can see.
- **"Authentication to the source failed"**: PerchTail always uses NTLM, never Kerberos. Check the password, that the account isn't locked or expired, and that NTLM isn't restricted. `DOMAIN\user` works for a domain account.
- **"The source account has no read permission for this path"**: give the account read on both the share and NTFS ([source-setup.md](source-setup.md#3-match-the-ntfs-acl-to-the-share)).
- **Signing and encryption** (**SMB security** in the source editor): a server that can't sign fails while **Require signing** is on (the default); one that can't encrypt fails while **Encrypt (SMB 3)** is on.
- **"The SMB server didn't confirm where the opened file is (FileNormalizedNameInformation, NT status …)"** on every file: a server that negotiates SMB 3.1.1 (a Samba one, as Windows does answer) doesn't answer that question (`smb.normalized_name_unavailable` in the log). Update it, or use the push agent ([source-setup.md](source-setup.md#4-protocol-version-and-auth)).
- **Junctions and symbolic links** in the share are never listed or followed.
- **Timeouts**: `REMOTE_READ_TIMEOUT_SECONDS`; a server that stops answering fails after up to about twice that.

### WinRM and JEA

- **HTTP or HTTPS**: the source's **Scheme** (port 5986 for HTTPS, 5985 for HTTP). Over HTTP the server isn't authenticated: use HTTPS.
- **Certificate errors** (HTTPS):
  - "The source's TLS certificate isn't trusted: its issuer is unknown, so add the issuing CA certificate to the source": paste the CA certificate (PEM) into **CA certificate (PEM, optional)**; it is trusted for that source only.
  - "The source's TLS certificate is for a different name: enter the host as it appears on the certificate, or reissue the certificate for this host"
  - "The source's TLS certificate has expired"
- **"Authentication to the source failed"**: PerchTail uses NTLM; check the username and password.
- **With a JEA endpoint**:
  - "The JEA endpoint wasn't found on the server": the name doesn't match (`PerchTail` by default); run `Register-PerchTailJea.ps1` ([JEA endpoint](examples/jea/README.md)).
  - "The WinRM account isn't allowed to use the JEA endpoint (see docs/examples/jea)": the account isn't in the group given to `-Group`.
  - A base path outside the folders given to `-Roots` answers "Not found on the source".
- **Without a JEA endpoint**: "The WinRM account isn't allowed to run commands on the server (see docs/source-setup.md, WinRM)": the account needs remote-shell rights ([source-setup.md](source-setup.md#2-create-a-dedicated-account)). Prefer the JEA endpoint.
- **"WinRM Base path must be an absolute Windows path on a drive, e.g. D:\Logs\App"**: UNC and device paths are refused.
- **"This source's Base path isn't a path on a drive (e.g. D:\Logs): edit the source to correct it"**: a source saved before 0.7.0 with a UNC or device path (`winrm.base_path_not_on_drive` in the log). Change it to a drive path, or use an SMB source for the share.
- **Folders list but no file opens ("The source returned an error")**: reading a file runs `Add-Type` on the host, over a WinRS shell at each read and behind the JEA endpoint when it loads. Check that AppLocker, WDAC or an antivirus doesn't block it, the C# compiler or the account's `%TEMP%` folder ([source-setup.md](source-setup.md#winrm-windows-fallback-when-smb-isnt-open)).
- **Large files are slow**: minutes for a few hundred MB. WinRM is deprecated: move such hosts to the push agent, SMB or OpenSSH ([Moving a WinRM source](source-setup.md#moving-a-winrm-source), [Large files](source-setup.md#4-large-files)).
- **`winrm.envelope_fallback`** (WARNING): the server's `MaxEnvelopeSizekb` is below 500, so reads are slower. Restore it with `winrm set winrm/config '@{MaxEnvelopeSizekb="500"}'` (check with `winrm get winrm/config`).
- Use **Test connection** after each change.

### Local disk

- Local-disk sources are off until `LOCAL_SOURCE_ROOTS` (comma-separated absolute folders) is set. Outside them, saving fails with "Local-disk sources must point under a directory the server operator has allowed via LOCAL_SOURCE_ROOTS".
- With Docker the paths are inside the container: mount the host folder read-only, then list the mount point ([source-setup.md](source-setup.md#local-disk-directories-on-the-perchtail-host-itself)).
- After `LOCAL_SOURCE_ROOTS` was narrowed, a source outside it answers "This local-disk source is outside the server's allowed directories" (403).
- Links outside the base path or to something hidden are left out, as on SSH.

### Push agent

See [agent-service.md](agent-service.md) for installing and running the agent.

- **"This source's agent must be updated before its files can be read. Ask an administrator to update it from Settings → Agents."** (409, audited `agent_update_required`): the agent is older than 0.7. Browsing works; opening, Tail, downloads and archives don't, and alerts wait. Agents older than 0.7 must be upgraded by hand once ([agent-service.md](agent-service.md)).
- **`agent.redaction_fallback`** in the log: the agent doesn't redact on its host, so the server does. Upgrade the agent ([redaction.md](redaction.md#where-content-is-redacted)).
- **"The agent for this source isn't connected"**: check the agent's log (`journalctl -u perchtail-agent`, or the wrapper's log on Windows):
  - `dial: websocket: bad handshake`: unknown or regenerated token, a disabled or deleted source, a wrong path in `PERCHTAIL_SERVER_URL`, or a reverse proxy without WebSocket headers on `/agent/connect` ([agent-service.md](agent-service.md#reverse-proxy)).
  - `x509: certificate signed by unknown authority`: add the CA to the host's trust store.
  - `dial: ... connection refused` or a timeout: a firewall or outbound proxy (`HTTPS_PROXY` is honoured).
- **The token was regenerated**: the old one is refused ("agent token regenerated"); configure the new one and restart the agent.
- **Two agents with the same token** push each other off ("replaced by a newer connection for this source", audited `agent.connection_replaced`; the source page warns). Give each host its own source; regenerate the token if one agent isn't yours.
- **The agent doesn't start**:
  - `PERCHTAIL_SERVER_URL uses unencrypted ws://, ...`: use `wss://`, or `PERCHTAIL_ALLOW_INSECURE=true` on a trusted network.
  - `PERCHTAIL_SERVER_URL must start with wss:// (got "https")`: the URL is `wss://<host>/agent/connect`.
  - `PERCHTAIL_REMOTE_UPGRADE must be true or false (got "...")`, or a missing variable ([agent-service.md](agent-service.md#2-configuration)).
  - `PERCHTAIL_BASE_PATH "..." doesn't exist`, `... is not a folder`, `... can't be read` or `... is not readable by the agent's account`: fix the path or the account's permissions.
- **"The agent didn't answer in time"**: no answer, or no data, for 30 seconds. Check the host's load and disk; agents older than 0.7.0 also hit this on large archives: upgrade them.
- **"File is too large once decompressed (MAX_DECOMPRESSED_MB)" for a file over `MAX_FETCH_MB` as stored**: an agent older than 0.7.0 names the wrong limit; the refusal is right.
- **"Not found on the source" for every path**: `PERCHTAIL_BASE_PATH` changed after the agent started: restart it.
- **"The source account has no read permission for this path"**: the agent's account can't read that path.
- **Include rules case-sensitive on a Windows agent** while **Agent OS** shows "not reported yet": the agent is older than 0.5.1.
- **A folder shows fewer entries than it holds**: an agent lists at most 50,000 entries (about 8 MiB); the explorer says "The source listed only part of this folder; showing the N entries it listed."
- **Upgrades from the portal fail**: **Settings → Agents → Last result** says why: `PERCHTAIL_REMOTE_UPGRADE=false`, binary folder not writable, a local build ("this agent's version is not a release"), downloads blocked, or the service not restarting the agent (**Didn't come back** after 10 minutes). **Too old to upgrade remotely**: upgrade by hand once ([agent-service.md](agent-service.md#7-upgrading)).

## Sign-in problems

### "Too many failed login attempts. Try again later."

HTTP 429 with `Retry-After`. Wrong MFA codes count as failures. Either count locks:

- **Per username**: `LOGIN_MAX_ATTEMPTS` (5) failures in a row lock the username for `LOGIN_LOCKOUT_SECONDS` (300), from every address, so someone guessing a password also locks out the real user.
- **Per address**: as many failures from one address, whatever the usernames, lock that address (IPv6 by /64). Everyone behind one NAT or proxy shares an address. Behind a reverse proxy, set `TRUSTED_PROXIES` ([audit-events.md](audit-events.md#client-address)); a missing proxy logs `client_address.untrusted_forwarded_header` and `/monitoring/health` reports `trusted_proxies_suspect: true` ([monitoring.md](monitoring.md)).
- **Super admins with MFA on** are counted per username and address, so failures from one address never lock them out of another. Set up MFA on every super admin.
- Lockouts are in memory: they end on their own, and a restart clears them. Failures and lockouts are audited (`user.locked_out`, with its `scope`), and so are attempts while locked out (`user.login_throttled`, for a locked address one entry a minute whatever the usernames).
- A username longer than 254 characters or a code longer than 64 is refused with 422 before it is checked or counted.

Re-entering your password to change your password, email or MFA shares this count ("Too many failed attempts. Try again later.", 429).

### Forced password change and expired passwords

A new local account, one whose password an admin reset, and one whose password expired (**Expire after N days**, Settings → Sign-in security) must set a new password after signing in: until then everything else answers "Password change required" (403) and PerchTail shows **Set a new password**.

### MFA

- **Set up two-factor authentication** and nothing else works: the account must use MFA (super admins, roles with a global capability, or every local account with **Require MFA for local accounts** on) and hasn't set it up. Other requests answer 403 "Set up two-factor authentication to continue" (`mfa_setup_required`, audited `user.mfa_required`). SSO accounts aren't affected.
- "Invalid authentication code": wrong or already used. One 30-second step of clock difference is tolerated: check the phone's and the server's clocks.
- Lost authenticator: sign in with a backup code (each works once), then turn MFA off and on under **My profile** (password and another backup code).
- Administrators can't turn off another user's MFA, and a password reset doesn't remove it.

### "You already have the most sessions allowed"

"You already have the most sessions allowed. Sign out of one of them, or wait for it to end." (HTTP 409, `session_limit_reached`; through SSO, back at the sign-in page with the same words): the account already has **Most sessions per user** sessions (Settings → Sign-in security) and **At the most, a new sign-in** is set to **is refused**. Sign out on another device or browser, end a session from **My profile → Sessions** where you are still signed in, or wait for one to end (**Sessions last**, or **End unused sessions after** for one nobody uses: unused ones don't count). An administrator with Manage users can end the user's sessions in Settings → Users. It isn't a wrong password: it doesn't count toward the lockouts. Audited as `user.login_failed` (or `user.sso_login_failed`) with `reason` `session_limit`.

With **ends the session used longest ago** instead, the sign-in works and the session used longest ago ends: someone signed in elsewhere finds themselves at the sign-in page on their next request (`session.revoke`, `reason` `session_limit`).

### Sessions end sooner than expected

A session ends **Sessions last** hours after its sign-in (Settings → Sign-in security; `SESSION_TTL_HOURS` until a value is saved there), or once unused for **End unused sessions after**. Shortening **Sessions last** also shortens the sessions already open (`system_settings.update` with `sessions_shortened`), and a sign-in past **Most sessions per user** can end the oldest session. Sessions end by the server's clock, in UTC: if the server's clock jumped forward, sessions end early. Keep it in time with NTP.

### Sign-in seems to work, then you're back at the sign-in page

With `SESSION_COOKIE_SECURE=true` (the default) browsers drop the session cookie over plain `http://`, so the next request asks you to sign in again, with no error. SSO fails the same way. Serve PerchTail over HTTPS behind a TLS-terminating proxy ([hardening.md](hardening.md#reverse-proxy-and-tls-with-nginx)); only for a local test on `http://localhost`, set `SESSION_COOKIE_SECURE=false`.

### "Cross-site request blocked" (403)

A change (POST, PUT, PATCH, DELETE, sign-in included) whose `Origin` (or `Referer`) host and port differ from the request's `Host` is refused. Behind a reverse proxy, pass the original host: in nginx `proxy_set_header Host $host;`, or `proxy_set_header Host $http_host;` when users reach PerchTail on a port other than 443. The scheme isn't compared.

### SSO

A failed SSO sign-in comes back to the sign-in page with "SSO sign-in failed — please try again or use your local account."; the reason is only in the server log. More than 20 attempts a minute from one address get 429 "Too many sign-in attempts. Try again later." Local accounts keep working.

| Log event | Cause | What to do |
|---|---|---|
| `sso.login.insecure_idp_url` | The issuer or an endpoint it names isn't `https://`. | Use the provider's `https://` **Issuer URL** (`SSO_ALLOW_HTTP_LOCALHOST=true` for local development only). |
| `sso.login.issuer_mismatch`, `sso.callback.issuer_mismatch` | The discovery document's `issuer` isn't the configured one (audited, reason `issuer_mismatch`). | Set the **Issuer URL** to the exact published `issuer`; **Test connection** checks it. |
| `sso.login.discovery_failed` | The discovery document can't be fetched, or the provider resolves to a private, loopback or link-local address. | Check the **Issuer URL**, DNS and outbound access. The provider must be on a public address. |
| `sso.login.config_unreadable`, `sso.callback.config_unreadable` | The client secret can't be decrypted with the current key (reason `secret_unreadable`). | Enter the client secret again. |
| `sso.callback.idp_error` | The provider sent back an error, or no code. | Read the `error` field; often an unknown redirect URI (below). |
| `sso.callback.state_cookie_mismatch` | The browser came back without PerchTail's sign-in cookie. | Open PerchTail at the `PUBLIC_BASE_URL` address, over HTTPS. |
| `sso.callback.invalid_state` | The sign-in took over 10 minutes. | Start again. |
| `sso.callback.state_reused` | The sign-in answer was already used (audited, reason `state_reused`). | Start the sign-in again. |
| `sso.callback.login_failed` | The code exchange or ID token check failed. | Read the `error` field ([sso-setup.md](sso-setup.md#troubleshooting)). |
| `sso.callback.no_access_role_missing` | The built-in **No Access** role is missing. | Check the startup log. |

Register exactly `PUBLIC_BASE_URL` + `/auth/sso/callback` as the redirect URI, with `PUBLIC_BASE_URL` the external `https://` address, no trailing slash.

An SSO user no group mapping matches gets **No Access** at every sign-in (audited `user.sso_role_synced`, reason `no_matching_mapping`); a role set in **Settings → Users** lasts only until the next sign-in. The last active super admin is never demoted (`sso.role_sync_kept_last_super_admin`).

## Server limits and disk space

### 507: scratch space or disk full

Files are fetched into `SCRATCH_DIR` before they are served. A new fetch is refused with 507 when:

- "The server's scratch space is full (SCRATCH_MAX_GB) with files other users have open. Try again once some are closed." (`SCRATCH_MAX_GB`, 5 by default; log `scratch.full`)
- "The server's disk is almost full (less free space than SCRATCH_MIN_FREE_GB / SCRATCH_MIN_FREE_PERCENT), so nothing more can be fetched right now. An administrator needs to free some space." (1 GB / 5 %; log `scratch.disk_low`)

Free space, raise `SCRATCH_MAX_GB`, or give `SCRATCH_DIR` a disk of its own. Scratch files are deleted when closed, after `SCRATCH_IDLE_SECONDS` (300) unused, and at startup.

### 413: file too large

- "This file is N MB, over this server's M MB limit (MAX_FETCH_MB)." (or "This folder is ..."): over `MAX_FETCH_MB` (2048). A `.tar.gz` counts whole, also when expanded; a `.zip` on SSH, SMB or WinRM is read in place, so only what is transferred counts.
- "File is too large once decompressed (MAX_DECOMPRESSED_MB)": a `.gz` file or archive member decompresses past `MAX_DECOMPRESSED_MB` (2048).

Raise a limit only if scratch (and memory, for WinRM and agent sources) can take it. Logs over **Open from the end above** (Settings → Explorer and limits, 50 MB) open at their end, reading the last 1 MB, until **Load whole file**.

### 503: busy, try again

Connector work (listings, opens, Tail, downloads, folder ZIPs) is limited; a request with no free slot gets 503 with `Retry-After: 5` and a **Try again** button:

- "PerchTail is busy with other listings and downloads right now. Try again in a few seconds."
- "This source is busy with other requests right now. Try again in a few seconds."
- "You already have as many downloads and folder ZIPs in progress as this server allows. Wait for one to finish, then try again."

Limits: **Settings → Explorer and limits → Limits**: **Listings and downloads at once** (32), **At once on one source** (8), **Downloads per user** (2). A cancelled folder ZIP, or file redacted as it is sent, counts until its audit entries are saved, which can take a while when a ZIP left out thousands of files. Downloads never take a source's last slot, so listings, opens and Tail keep working. The log has `limits.busy`; `/monitoring/health` shows usage ([monitoring.md](monitoring.md)).

Any request, sign-in included, can also get 503 with `Retry-After: 5` and the error code `database_busy` ("The server is busy. Try again in a few seconds.") when no database connection came free within 10 seconds. The log has `database.pool_exhausted`. Neither a slow source nor a slow download (a file, a folder ZIP, an agent's new binary) holds a connection, nor does a request waiting for a server thread, so this means more database work at once than the pool carries: raise `DATABASE_POOL_SIZE` and `DATABASE_MAX_OVERFLOW` ([configuration.md](configuration.md)), on PostgreSQL within the server's `max_connections`.

### A large ZIP is cut short behind the proxy

A folder ZIP or large download ends early and won't open (missing end-of-central-directory record): while PerchTail copies a large file into scratch it sends nothing, and the proxy's read timeout closes the response (nginx: `upstream timed out ... while reading upstream`). If PerchTail failed instead, its log has `archive.zip_stream_failed`. If the user lost access or their session ended meanwhile, the audit log has `file.download_denied` with the reason `access_ended`; if the redaction rules changed, `redaction_rules_changed`, and if the source's connection settings changed, `source_changed`: download it again.

Raise the proxy's timeout for `/sources/<id>/download` and `/sources/<id>/download-zip` to 600 seconds or more ([hardening.md](hardening.md#timeouts-for-downloads)), or download smaller folders.

### Listing truncated

- A folder or archive shows at most **Entries per listing** (Settings → Explorer and limits → Limits, 5000, 100 to 20,000): "Showing the first N entries; narrow with the search." The search finds the rest.
- A `.tar.gz` or `.tgz` is read up to 50,000 entries and 8 MiB of names: "This archive has more entries than were read; showing the N read.", and later members answer "Not found on the source". Split such archives.
- A `.zip` with more than 50,000 entries can't be read at all ("This archive can't be read…", 409 `archive_unreadable`). Split it.

### Archive members and folder ZIPs refused

- "This archive member is encrypted or compressed with a method PerchTail can't read, so it can't be opened." (409; reason `member_encrypted` or `member_unsupported_compression`).
- "This archive can't be read: it is damaged, or it isn't really a .zip or .tar.gz file." (409, reason `archive_unreadable`, log `archive.unreadable`). On SSH, SMB and WinRM it also means a `.zip` changed size while read (`RemoteFileChangedError`): try again once it is stable. A `.zip` whose entries overlap (two entries in the same bytes, or one running into the archive's index), or whose member's own header names another member, gets the same answer, on the server and on a push agent: a well-formed archive never does that.
- "This compressed file can't be read: it is damaged, or it isn't really a .gz file." (409, `archive_unreadable`).
- "This archive can't be downloaded whole: open or download its files one by one." (403): it holds a file an exclude rule hides, or, on a source with an exclude rule, it can't be fully checked.
- "This folder is nested too deeply for a ZIP; narrow it to a subfolder" and "This folder has more entries than a ZIP can list; narrow it to a subfolder" (409, or 403 redacted; reasons `too_deep`, `listing_truncated`): 32 or more levels, or a truncated agent listing.

### Redaction

With redaction on ([redaction.md](redaction.md)), what can't be redacted is refused, never sent in clear:

- "This file is in an encoding redaction doesn't support (UTF-32), so it can't be shown." (409, `redaction_unsupported_encoding`); content that turns UTF-32 part way shows `[redacted: unsupported encoding]`.
- "This file is in a compressed format redaction doesn't support, so it can't be shown." (409, `redaction_unsupported_format`): bzip2, xz, zstd, 7z, rar, or gzip/zip in a file not named as one.
- "This compressed file can't be read, so it can't be redacted." (409, `redaction_unreadable`).
- "The redaction rules can't be applied. An administrator needs to check them." (500, log `redaction.rules_invalid`): fix or delete the rule in **Settings → Redaction** or the source's **Redaction** section.

## Startup failures

PerchTail refuses to start in these cases; the reason is in `docker compose logs perchtail` or `journalctl -u perchtail`. The migration step before the server stops with the same messages.

- **Insecure key**: "CREDENTIAL_ENCRYPTION_KEY is still the insecure default ('changeme') -- refusing to start." (`startup.insecure_credential_encryption_key`). Set a real key; on an existing install, the one it was set up with ([credential-key-rotation.md](credential-key-rotation.md)).
- **Weak key**: "CREDENTIAL_ENCRYPTION_KEY is too weak (...) and CREDENTIAL_KEY_REFUSE_WEAK is true -- refusing to start." (`startup.weak_credential_encryption_key`, `CRITICAL`): see [below](#perchtail-doesnt-start-weak-credential-key).
- **Missing salt**: "CREDENTIAL_SALT_PATH (...) is missing, but the database already holds data encrypted with a key derived from it. ..." (`startup.credential_salt_missing`). Restore `credential_salt` from a backup ([backup-and-restore.md](backup-and-restore.md)). Only if it is lost for good, `CREDENTIAL_SALT_ALLOW_REGENERATE=true`, and enter every credential, SSO secret and MFA again.
- **Instance lock held**: "another PerchTail instance is using DATA_DIR (...): host=..., pid=..., version=..., started_at=.... Only one instance may run per DATA_DIR; stop the other one first." (`startup.instance_lock_held`). Stop the other process or migration; a crash never leaves a stale lock.
- **PostgreSQL database in use**: "another PerchTail instance is using this database: host=..., pid=..., started_at=.... Only one instance may run per database; stop the other one first." (`startup.instance_lock_held`, `lock` `database`).
- **PostgreSQL too old or not UTF8**: "the PostgreSQL server is version ...; PerchTail needs 180000 (PostgreSQL 18) or later -- refusing to start." (`startup.database_version_unsupported`) or "the PostgreSQL database's encoding is ...; PerchTail needs UTF8 -- refusing to start." (`startup.database_encoding_unsupported`) ([configuration.md](configuration.md#postgresql)).
- **Database certificate not verified**: "the database on ... is reached with sslmode=..., which doesn't verify the server's certificate, and DATABASE_REQUIRE_VERIFIED_TLS is true -- refusing to start." (`startup.database_tls_not_verified`). Add `sslmode=verify-full` and `sslrootcert=...` to `DATABASE_URL`; only on a private network, `DATABASE_REQUIRE_VERIFIED_TLS=false`.
- **Invalid `DATABASE_URL`**: "DATABASE_URL is not a valid database URL", "DATABASE_URL and DATABASE_URL_FILE are both set; set only one of them" or "DATABASE_URL_FILE names a file that doesn't exist: ..." (a Python traceback, never showing the URL). Percent-encode `@`, `:`, `/` or `%` in the password.
- **Database migrated by a newer version**: "the database is at revision ..., which PerchTail ... doesn't know: it was migrated by a newer version. Run that version, or restore a backup taken before the upgrade." (`startup.database_newer_than_app`) ([upgrade.md](upgrade.md), [backup-and-restore.md](backup-and-restore.md#rolling-back-an-upgrade)).
- **Bad network list**: `PROBE_ALLOWED_NETWORKS: 'x' is not an IP address or CIDR block` (or `MONITORING_ALLOWED_NETWORKS`), shown as a Python traceback; any other invalid setting stops PerchTail the same way.
- **Test hooks set**: "PERCHTAIL_TEST_PATCH_MODULE is set without PERCHTAIL_TEST_MODE=true; ...", or in Docker "PERCHTAIL_TEST_PATCH_MODULE and PERCHTAIL_TEST_MODE are for the tests only; remove them from the environment." Remove both.

Not fatal: `scratch.leftovers_not_cleared` means `SCRATCH_DIR` is a filesystem root or holds the database or logs, so it wasn't emptied. Give scratch a folder of its own.

### PerchTail doesn't start: weak credential key

From 1.0, a `CREDENTIAL_ENCRYPTION_KEY` under 32 bytes once decoded, or with under 128 bits of estimated entropy, stops PerchTail (`startup.weak_credential_encryption_key`, `CRITICAL`, with the reasons). Don't just replace the value, which makes stored credentials unreadable: rotate it while PerchTail is stopped ([credential-key-rotation.md](credential-key-rotation.md)).

Docker, in the folder with `docker-compose.yml`:

```bash
docker compose stop perchtail
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # the new key; keep it
docker compose run --rm --no-deps -u perchtail --entrypoint python perchtail \
  -m app.rotate_credential_key --dry-run
docker compose run --rm --no-deps -u perchtail --entrypoint python perchtail \
  -m app.rotate_credential_key
# set CREDENTIAL_ENCRYPTION_KEY to the new key in .env, then:
docker compose up -d
```

Install from source:

```bash
sudo systemctl stop perchtail
sudo systemd-run --pty --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.rotate_credential_key
# set CREDENTIAL_ENCRYPTION_KEY to the new key in /etc/perchtail/perchtail.env, then:
sudo systemctl start perchtail
```

The rotation prompts for the new key. To run PerchTail before rotating, set `CREDENTIAL_KEY_REFUSE_WEAK=false` for that time: it starts with warnings (`startup.weak_credential_key_allowed`, and "CREDENTIAL_ENCRYPTION_KEY is weaker than recommended." on the system settings pages). Remove it once rotated.

## FAQ

### Why isn't anything cached?

By design: every open fetches the file fresh into scratch, deleted when closed or after `SCRATCH_IDLE_SECONDS` unused. The file-name index keeps only names, sizes and times, never content.

### I changed access in the database by hand and nothing changed

PerchTail keeps each user's resolved access between requests and drops it when an access change is saved through PerchTail. A change made with SQL while PerchTail runs isn't seen at once: it applies within 5 seconds. Changing the database by hand while PerchTail runs isn't supported; restart PerchTail after it.

### Why does a file reload whole when I Tail it?

Tail reads only what was added, except for a `.gz` file or archive member (409 `follow_unsupported`; reloaded whole without a message) and once after rotation: "<file> was rotated or truncated: reloaded from the start." A refusal that won't change at the next check (disabled source, agent to update, unredactable content) stops Tail: "The tab keeps what it had; Tail stopped."

### Why does a user see no sources?

The role has no grant ("No sources visible to your account."; check **Settings → Users** and **Settings → Roles**), the SSO user matched no mapping (**No Access**), or the sources are disabled. A source with no rules shows no files ("No rules yet — nothing is visible until you add an include rule."): add an include rule such as `**/*.log`.

### Why is a file or folder missing from the listing?

The rules hide it, it is a link that leads out of the base path or to something the rules hide, its name contains a control character, its name isn't valid UTF-8 on an SSH source (logged as `ssh.listing_names_skipped` with how many were left out) or on a push agent running on Linux (the agent's log has the line `agent: listing: N names that are not valid UTF-8 left out`, with the count only), or the folder has more entries than **Entries per listing**.

### Why did the viewer turn a severity indicator off?

"A severity indicator took too long to match and is turned off until you reload the page:" means the pattern took over a second on the lines in view. Make it cheaper in **Settings → Severity indicators**: anchor it, avoid nested repetition such as `(a+)+`, or match a fixed word. Patterns use RE2 syntax, up to 1000 characters.

### How do I reset a password if someone is locked out?

There's no command-line tool for this.

- A lockout ends after `LOGIN_LOCKOUT_SECONDS`, or when PerchTail restarts.
- Local non-admin users can use **Forgot password?** when password recovery is on (**Settings → Sign-in security → Password recovery**, needs **Settings → Email**; [user-guide.md](user-guide.md#forgotten-password)).
- A user with **Manage users** resets a password in **Settings → Users** (a temporary password, shown once; the user is signed out everywhere). Only a super admin resets an account with **Manage users** or **Manage roles**.
- A lost authenticator: sign in with a backup code.
- Keep a second super admin, so one can reset the other.
- SSO accounts are reset at the identity provider.

### Where are the agent's logs?

On the agent's host: `journalctl -u perchtail-agent`, or the file the Windows service wrapper writes (`AppStderr` with NSSM). See [agent-service.md](agent-service.md).

