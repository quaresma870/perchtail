# Hardening guide

A checklist for running PerchTail in production. The defaults are already the safer choice where one exists; this guide covers what only the operator can do. Every setting is in [configuration.md](configuration.md), the security design in [security-model.md](security-model.md).

<!-- private -->
Each item says what to do and why; the reasons behind the design are in security-model.md.
<!-- /private -->

## Before the first start

- [ ] **Generate `CREDENTIAL_ENCRYPTION_KEY` at random**, for example `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. It encrypts every stored credential and keys the audit chain. PerchTail refuses to start with the shipped `changeme` or a weak key; leave `CREDENTIAL_KEY_REFUSE_WEAK` at `true`.
- [ ] **Keep the key outside the host**, in your secret store. The database, the salt in `DATA_DIR` and the key are useless without each other.
- [ ] **Set `BACKUP_ENCRYPTION_KEY`** to a second random key, kept apart from the first ([backup-and-restore.md](backup-and-restore.md#the-key)).
- [ ] **Set `PUBLIC_BASE_URL`** to the `https://` address users will use. SSO redirects and password-reset links are built from it; password recovery by email needs it to be `https://`.
- [ ] **Leave `SESSION_COOKIE_SECURE` at `true`** (`false` only for a local test over plain HTTP).
- [ ] **Change `INITIAL_ADMIN_USERNAME`** if the emergency account shouldn't be called `admin` (used on the first start only).

<!-- private -->
Why the key is kept outside the host: so you can reach it if the host is lost. Why a separate backup key: so a stolen backup and a leaked `CREDENTIAL_ENCRYPTION_KEY` aren't enough together. Push agents don't use `PUBLIC_BASE_URL`: each has its own `PERCHTAIL_SERVER_URL`.
<!-- /private -->

## Network

- [ ] **Terminate TLS (1.2 or later) at a reverse proxy** and redirect HTTP to HTTPS, with Mozilla's "intermediate" profile ([TLS settings](#tls-settings)). The README has an nginx example ([Deployment: reverse proxy + TLS](../README.md#deployment-reverse-proxy-nginx--tls)).
- [ ] **Set HSTS on the proxy**: `Strict-Transport-Security: max-age=31536000; includeSubDomains`. PerchTail doesn't set it, as it doesn't terminate TLS. Leave out `includeSubDomains` only if a subdomain of PerchTail's host name must still be reached over plain HTTP.
- [ ] **Limit request rates per client address at the proxy** ([Rate limiting](#rate-limiting)). PerchTail limits sign-ins, SSO sign-in starts, password-recovery requests, webhook tests, alerts (100 per account) and connector work, but not how many requests a signed-in user sends.
- [ ] **Give downloads and folder ZIPs a read timeout of at least 600 seconds at the proxy** ([Timeouts for downloads](#timeouts-for-downloads)).
- [ ] **Make PerchTail reachable only through the proxy.** `docker-compose.yml` publishes it on `127.0.0.1` only; with the proxy in another container, publish no port and share a Docker network. A source install listens where its `ExecStart` line says ([install-from-source.md](install-from-source.md)). On Kubernetes, reach the `ClusterIP` Service through the ingress and turn on the chart's NetworkPolicy ([kubernetes.md](kubernetes.md#ingress-tls-and-the-clients-address)).
- [ ] **Set `TRUSTED_PROXIES`** to the proxy's address when it isn't on the same host (on Kubernetes, the ingress controller pods' network). Otherwise every audit entry carries the proxy's address, and everyone's failed sign-ins count against that one address. Never set it to a range that holds clients ([audit-events.md](audit-events.md#client-address)). An `X-Forwarded-For` or `Forwarded` header from an untrusted address logs `client_address.untrusted_forwarded_header` once and sets `trusted_proxies_suspect: true` in `/monitoring/health` until the next restart.
- [ ] **Allow only the outbound connections you use** from the PerchTail host: the sources (SSH 22, SMB 445, WinRM 5986), the identity provider, the SMTP server, your alert webhooks and `api.github.com` for the release check. Inbound, only the proxy reaches PerchTail, and push agents reach the proxy. Full list: [data-and-retention.md](data-and-retention.md#what-leaves-the-installation).
- [ ] **Set `UPDATE_CHECK=false` on networks without internet access**, so the release check is never made.
- [ ] **Limit who can call the monitoring endpoints**: keep the monitoring token in your monitoring system only and set `MONITORING_ALLOWED_NETWORKS` to its addresses (and `PROBE_ALLOWED_NETWORKS`, only for a load balancer or orchestrator that can't send the token) ([monitoring.md](monitoring.md)).
- [ ] **Leave `API_DOCS` off.** The API is internal to the web interface.

<!-- private -->
HSTS detail: `includeSubDomains` makes browsers that visited PerchTail use HTTPS for every subdomain of its host name as well (for `perchtail.example.com`, also `a.perchtail.example.com`), for a year. Rate limits: connector work is bounded in all, per source and per user. Download timeout: so a folder ZIP isn't cut short while it copies a large file from the source. Outbound connections to the identity provider and the SMTP server go over HTTPS and SMTP. The NetworkPolicy lets only the ingress controller's namespace reach the Service.
<!-- /private -->

### TLS settings

Use Mozilla's "intermediate" profile: TLS 1.2 and 1.3 only, with forward-secret AEAD cipher suites. [Mozilla's SSL Configuration Generator](https://ssl-config.mozilla.org/) writes it for your proxy and its version. For the README's nginx example, in the `server` block on 443:

```nginx
ssl_protocols TLSv1.2 TLSv1.3;
ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:DHE-RSA-AES128-GCM-SHA256:DHE-RSA-AES256-GCM-SHA384:DHE-RSA-CHACHA20-POLY1305;
ssl_prefer_server_ciphers off;
ssl_session_cache shared:MozSSL:10m;
ssl_session_timeout 1d;
ssl_session_tickets off;

add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
```

Caddy's defaults already match; add `header Strict-Transport-Security "max-age=31536000; includeSubDomains"`. In Traefik, set the default TLS option and a `headers` middleware:

```yaml
# Traefik dynamic configuration
tls:
  options:
    default:
      minVersion: VersionTLS12
      cipherSuites:
        - TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256
        - TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256
        - TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384
        - TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384
        - TLS_ECDHE_ECDSA_WITH_CHACHA20_POLY1305
        - TLS_ECDHE_RSA_WITH_CHACHA20_POLY1305
http:
  middlewares:
    perchtail-hsts:
      headers:
        stsSeconds: 31536000
        stsIncludeSubdomains: true
```

PerchTail's outgoing connections (identity provider, webhooks, SMTP, WinRM over HTTPS, PostgreSQL, release check) always use TLS 1.2 or later with the certificate checked.

<!-- private -->
The intermediate profile serves every browser of the last several years. The outgoing TLS needs no setting.
<!-- /private -->

### Rate limiting

Allow a generous burst: the web interface sends a burst of requests when a page opens, each open Tail polls on its own, and users behind one NAT or office proxy share an address. A push agent's `/agent/connect` is one long-lived request, unaffected. Requests over the limit get 429 from the proxy.

<!-- private -->
A limit per client address at the proxy bounds how many requests anyone, signed in or not, can send.
<!-- /private -->

nginx, with a stricter limit on the sign-in form on top of PerchTail's own lockout:

```nginx
# In the http block:
limit_req_zone $binary_remote_addr zone=perchtail:10m rate=10r/s;
limit_req_zone $binary_remote_addr zone=perchtail_login:10m rate=10r/m;

# In the server block that listens on 443:
limit_req_status 429;

location / {
    limit_req zone=perchtail burst=100 nodelay;
    # ... the proxy settings of the README's example
}

location = /auth/login {
    limit_req zone=perchtail_login burst=10 nodelay;
    # ... the same proxy settings
}
```

ingress-nginx: the annotations `nginx.ingress.kubernetes.io/limit-rps` and `nginx.ingress.kubernetes.io/limit-burst-multiplier` ([kubernetes.md](kubernetes.md)).

Caddy, built with the `caddy-ratelimit` module (`xcaddy build --with github.com/mholt/caddy-ratelimit`):

```caddy
{
	order rate_limit before reverse_proxy
}

perchtail.example.com {
	rate_limit {
		zone per_client {
			key {remote_host}
			events 600
			window 1m
		}
	}
	reverse_proxy 127.0.0.1:8080
}
```

Traefik's `rateLimit` middleware (per client address by default):

```yaml
# Traefik dynamic configuration
http:
  middlewares:
    perchtail-ratelimit:
      rateLimit:
        average: 10
        burst: 100
```

Attach it, and `perchtail-hsts`, to PerchTail's router.

### Timeouts for downloads

A download copies each remote file whole into scratch before sending it, so a folder ZIP sends nothing while it copies a large file. A proxy whose read timeout passes meanwhile cuts the ZIP short: it won't open, and the proxy's error log shows the timeout ([troubleshooting.md](troubleshooting.md#a-large-zip-is-cut-short-behind-the-proxy)). Give `/sources/<id>/download` and `/sources/<id>/download-zip` 600 seconds, or more for large files on slow sources.

<!-- private -->
Detail: a folder ZIP is streamed one file at a time, and each file is first copied whole from the source into scratch; a single remote file is also copied into scratch before its first byte. A ZIP cut short has no central directory.
<!-- /private -->

nginx (default 60 seconds; the README's example already sets `proxy_read_timeout 3600s` for every path, which covers this):

```nginx
# In the server block that listens on 443:
location ~ ^/sources/[0-9]+/download(-zip)?$ {
    proxy_read_timeout 600s;
    proxy_send_timeout 600s;
    # ... the proxy settings of the README's example
}
```

ingress-nginx: the `nginx.ingress.kubernetes.io/proxy-read-timeout` and `nginx.ingress.kubernetes.io/proxy-send-timeout` annotations, for the whole Ingress; the 3600 given for push agents in [kubernetes.md](kubernetes.md) covers downloads.

Apache (`mod_proxy` defaults to the server's `Timeout`, 60 seconds), in PerchTail's virtual host:

```apache
ProxyTimeout 600
```

Caddy's `reverse_proxy` and Traefik set no such limit by default. If you set one (Caddy's `transport http { read_timeout }`, Traefik's entry-point `respondingTimeouts.writeTimeout`), raise it to at least 600 seconds for the download paths, or leave Traefik's at 0 (no limit): Traefik's `writeTimeout` bounds the whole response, not only quiet time.

## The host and its files

- [ ] **Run the container as shipped**: read-only root filesystem, `no-new-privileges`, capabilities dropped. Better, run it as PerchTail's user from the start (`user: "10001:10001"` in `docker-compose.yml`, without `cap_add`), as the README's Quick start describes.
- [ ] **Never run PerchTail as root** on a source install. `python -m app.backup`, `python -m app.rotate_credential_key` and `python -m app.migrate_database` refuse to run as root.
- [ ] **Keep `DATA_DIR`, `LOG_DIR`, `SCRATCH_DIR` and `BACKUP_DIR` readable by PerchTail's user only.** PerchTail sets them to 0700, and the database, the salt and `ssh_known_hosts` to 0600, at every start; don't loosen them.
- [ ] **Put each on its own volume**, and `DATA_DIR` on a local disk (SQLite in WAL mode needs one). Scratch holds the content of open files: put it on a disk only the host can read, encrypted or in memory.
- [ ] **Encrypt the disks** of `DATA_DIR`, `BACKUP_DIR` and `SCRATCH_DIR` where the platform allows it.
- [ ] **Keep the clock right with NTP.** Sessions, lockouts, reset links, TOTP, audit timestamps and scheduled jobs depend on it; more than about 30 seconds off makes TOTP codes fail.
- [ ] **Keep local sources off** unless needed (`LOCAL_SOURCE_ROOTS` is empty by default). When set, list only folders mounted read-only, never `DATA_DIR` or anything holding secrets.
- [ ] **Run one PerchTail per `DATA_DIR`.** A lock file enforces it; don't work around it.

<!-- private -->
The capabilities kept in the shipped container are the few the entrypoint's root step needs to hand `/data` to PerchTail's user before it drops them all. On a source install PerchTail runs as its own user. Own volumes: so a burst of downloads or logging can't fill the database's disk.
<!-- /private -->

## Sources

- [ ] **Use read-only service accounts** with access to the log folders only ([source-setup.md](source-setup.md)).
- [ ] **SSH: use `SSH_HOST_KEY_POLICY=strict`** once hosts are known, adding new keys to `DATA_DIR/ssh_known_hosts` by hand. The default `tofu` pins a key on first connection and refuses a changed one.
- [ ] **SMB: leave Require signing on**, and turn **Encrypt** on where servers support SMB 3.
- [ ] **WinRM: use HTTPS** (default, port 5986) with the certificate checked, and a **JEA endpoint** with the read-only role in [examples/jea](examples/jea/README.md).
- [ ] **Push agents: keep `wss://`** (never `PERCHTAIL_ALLOW_INSECURE=true` outside a test), limit the base path to the log folders, and set `PERCHTAIL_REMOTE_UPGRADE=false` where upgrades must be manual ([agent/README.md](../agent/README.md)). Run agents of 0.7.0 or later: the server reads no file from an older one. Give each agent its own source and token, and regenerate a token when its page warns it may be shared ([agent-service.md](agent-service.md)).
- [ ] **Rotate source credentials** regularly: Settings → Sources flags those older than the age in Settings → Source defaults (90 days by default), and **Update credentials** changes many at once.

<!-- private -->
With the JEA endpoint the account needs no remote shell or administrator rights. From 0.7.0 an agent redacts on its own host.
<!-- /private -->

## Accounts and access

- [ ] **Keep two local super admins as emergency accounts**, each with MFA, their passwords and backup codes with your emergency credentials. Use them only when SSO or the other admins are unavailable, and review their `user.login` entries in the audit log.
- [ ] **Use SSO for everyone else**, with MFA at the identity provider and groups mapped to roles (Settings → Single sign-on). Unmapped users get "No Access". The issuer must be `https://` on a public address; leave `SSO_ALLOW_HTTP_LOCALHOST` off outside local development.
- [ ] **Turn on Require MFA for local accounts** (Settings → Sign-in security → Two-factor authentication) if you keep other local accounts. Administrators need MFA regardless.
- [ ] **Grant the least access**: grants only on what a role needs, `download` and `manage_alerts` only where needed, global capabilities to few roles. Separate `view_audit_log` and `view_access_report` from administration.
- [ ] **Review access periodically** in Settings → Access review (holdings, accounts without MFA, accounts that haven't signed in for a while). Deactivate accounts no longer needed; deactivating ends their sessions at once.
- [ ] **Tighten the password policy** (Settings → Sign-in security) if needed; the defaults are 12 characters with simple and personal passwords refused.
- [ ] **Leave password recovery by email off** unless needed; it never serves administrators or SSO accounts.
- [ ] **Use `https://` webhook URLs.** New and edited alerts require it; one saved with `http://` earlier keeps sending unencrypted, flagged in the alerts list and logged as `alert.webhook_insecure`.
- [ ] **Turn redaction on** (Settings → Redaction) when logs hold secrets or personal data, and check it on real files: it is best effort ([redaction.md](redaction.md)).

<!-- private -->
`manage_alerts` lets a user send log lines to a webhook. Redaction is for data that not everyone who reads the logs should see, with the rules that fit them.
<!-- /private -->

## Logging and monitoring

- [ ] **Keep audit retention** as long as required (365 days by default, at least 90). Only a super admin can shorten it.
- [ ] **Leave Audit folder listings on** (default), so every folder browsed is audited.
- [ ] **Watch the audit chain's integrity**: checked daily (`AUDIT_INTEGRITY_CHECK_INTERVAL_DAYS`); a failure shows in `/monitoring/health` and `/metrics` and is logged at `ERROR`. Alert on it and on the events in [monitoring.md](monitoring.md#log-events-worth-alerting-on).
- [ ] **Send the application logs to a separate system** (syslog, SIEM, log collector), so a copy of every audit line is out of reach of whoever controls the host ([Sending logs off the host](#sending-logs-off-the-host)).
- [ ] **Leave `LOG_LEVEL` at `INFO`.** `DEBUG` is for troubleshooting only.

### Sending logs off the host

PerchTail writes the same JSON lines to standard output and to `LOG_DIR/perchtail.log`; ship one, not both. Every audit entry is also a line, named after its action (`user.login`, `file.open`…) with the user, target, client address and session; the full details stay in the audit log. What each log holds: [data-and-retention.md](data-and-retention.md#logs).

<!-- private -->
So the copy off the host records every audited action as it happened, where someone who controls the PerchTail host can't change it. data-and-retention.md also says who can read each log.
<!-- /private -->

- **Docker**: use a log driver that forwards standard output, for example syslog over TLS (Docker keeps a local copy, so `docker compose logs` still works).

  ```yaml
  services:
    perchtail:
      logging:
        driver: syslog
        options:
          syslog-address: "tcp+tls://logs.example.com:6514"
          syslog-format: rfc5424
          tag: perchtail
  ```

  The `journald`, `gelf` and `fluentd` drivers work the same way, towards journald, Graylog or Fluentd.
- **Kubernetes**: the cluster's log collector (Fluent Bit, Vector or the platform's own) reads the pod's standard output; nothing to set in PerchTail.
- **Install from source**: forward the systemd journal with rsyslog or `systemd-journal-upload`, or have a collector read `LOG_DIR/perchtail.log` and its rotated `.gz` files.
- **SIEM**: each line is a JSON object with `timestamp` (ISO 8601, UTC), `level`, `event`, and `request_id` on HTTP requests; audit lines add `user_id`, `target_type`, `target_id`, `client_ip` and `session_id`. No custom parser needed.

Push agents log to standard error on their hosts ([agent-service.md](agent-service.md)): forward those with the host's tooling.

## Backups and upgrades

- [ ] **Keep the scheduled backup on** (every 24 hours on a new install; Settings → Backups and updates → Backups) and **copy backups off the host** ([backup-and-restore.md](backup-and-restore.md)).
- [ ] **Test a restore** now and then on another host.
- [ ] **Back up before every upgrade** (`python -m app.backup create --reason pre-upgrade`) and apply security releases promptly ([SECURITY.md](../SECURITY.md) says which releases get fixes and how fast).
- [ ] **Verify a release before running it**: the image's signature and provenance, and the agents' signed checksums ([verifying-releases.md](verifying-releases.md)).
- [ ] **Rotate `CREDENTIAL_ENCRYPTION_KEY`** if it may have been exposed, with `python -m app.rotate_credential_key` ([credential-key-rotation.md](credential-key-rotation.md)).

## Security-related settings

| Setting | Default | Hardened value |
|---|---|---|
| `CREDENTIAL_ENCRYPTION_KEY` | `changeme` (refused) | A random key of at least 32 bytes, kept outside the host |
| `CREDENTIAL_KEY_REFUSE_WEAK` | `true` | `true` |
| `CREDENTIAL_SALT_ALLOW_REGENERATE` | `false` | `false`; only for an installation whose salt is lost for good |
| `BACKUP_ENCRYPTION_KEY` | empty (uses `CREDENTIAL_ENCRYPTION_KEY`) | A second random key |
| `PUBLIC_BASE_URL` | `http://localhost:8080` | The `https://` address users use |
| `SESSION_COOKIE_SECURE` | `true` | `true` |
| `SESSION_TTL_HOURS` | `12` | As short as your users' working day allows |
| `SSO_ALLOW_HTTP_LOCALHOST` | `false` | `false` |
| `LOGIN_MAX_ATTEMPTS`, `LOGIN_LOCKOUT_SECONDS` | `5`, `300` | Keep, or lower the attempts |
| `TRUSTED_PROXIES` | `127.0.0.0/8, ::1` | The reverse proxy's address only |
| `PROBE_ALLOWED_NETWORKS`, `MONITORING_ALLOWED_NETWORKS` | empty | The monitoring system's addresses |
| `SSH_HOST_KEY_POLICY` | `tofu` | `strict` |
| `LOCAL_SOURCE_ROOTS` | empty (local sources off) | Empty, or read-only log folders |
| `API_DOCS` | `false` | `false` |
| `UPDATE_CHECK` | `true` | `false` on networks without internet access |
| `AUDIT_INTEGRITY_CHECK_INTERVAL_DAYS` | `1` | `1` |
| `LOG_LEVEL` | `INFO` | `INFO` |
| `MAX_FETCH_MB`, `MAX_DECOMPRESSED_MB`, `REMOTE_READ_TIMEOUT_SECONDS` | `2048`, `2048`, `60` | Lower if your logs are smaller, to bound what one request can take |
