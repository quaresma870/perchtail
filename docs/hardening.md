# Hardening guide

A checklist for running PerchTail in production. The defaults are already the safer choice where one exists; this guide covers what only the operator can do. Every setting is in [configuration.md](configuration.md), the security design in [security-model.md](security-model.md).

## Before the first start

- [ ] **Generate `CREDENTIAL_ENCRYPTION_KEY` at random**, for example `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. It encrypts every stored credential and keys the audit chain. PerchTail refuses to start with the shipped `changeme` or a weak key; leave `CREDENTIAL_KEY_REFUSE_WEAK` at `true`.
- [ ] **Keep the key outside the host**, in your secret store. The database, the salt in `DATA_DIR` and the key are useless without each other.
- [ ] **Set `BACKUP_ENCRYPTION_KEY`** to a second random key, kept apart from the first ([backup-and-restore.md](backup-and-restore.md#the-key)).
- [ ] **Set `PUBLIC_BASE_URL`** to the `https://` address users will use. SSO redirects and password-reset links are built from it; password recovery by email needs it to be `https://`.
- [ ] **Leave `SESSION_COOKIE_SECURE` at `true`** (`false` only for a local test over plain HTTP).
- [ ] **Change `INITIAL_ADMIN_USERNAME`** if the emergency account shouldn't be called `admin` (used on the first start only).

## Network

- [ ] **Terminate TLS (1.2 or later) at a reverse proxy** and redirect HTTP to HTTPS, with Mozilla's "intermediate" profile ([TLS settings](#tls-settings)), as in the [nginx example](#reverse-proxy-and-tls-with-nginx).
- [ ] **Set HSTS on the proxy**: `Strict-Transport-Security: max-age=31536000; includeSubDomains`. PerchTail doesn't set it, as it doesn't terminate TLS. Leave out `includeSubDomains` only if a subdomain of PerchTail's host name must still be reached over plain HTTP.
- [ ] **Limit request rates per client address at the proxy** ([Rate limiting](#rate-limiting)). PerchTail limits sign-ins, SSO sign-in starts, password-recovery requests, webhook and channel tests, alerts and notification channels (100 of each per account), messages to a Slack or email channel (30 per 10 minutes) and connector work, but not how many requests a signed-in user sends.
- [ ] **Give downloads and folder ZIPs a read timeout of at least 600 seconds at the proxy** ([Timeouts for downloads](#timeouts-for-downloads)).
- [ ] **Make PerchTail reachable only through the proxy.** `docker-compose.yml` publishes it on `127.0.0.1` only; with the proxy in another container, publish no port and share a Docker network. A source install listens where its `ExecStart` line says ([install-from-source.md](install-from-source.md)). On Kubernetes, reach the `ClusterIP` Service through the ingress and turn on the chart's NetworkPolicy ([kubernetes.md](kubernetes.md#ingress-tls-and-the-clients-address)).
- [ ] **Set `TRUSTED_PROXIES`** to the proxy's address when it isn't on the same host (on Kubernetes, the ingress controller pods' network). Otherwise every audit entry carries the proxy's address, and everyone's failed sign-ins count against that one address. Never set it to a range that holds clients ([audit-events.md](audit-events.md#client-address)). An `X-Forwarded-For` or `Forwarded` header from an untrusted address logs `client_address.untrusted_forwarded_header` once and sets `trusted_proxies_suspect: true` in `/monitoring/health` until the next restart.
- [ ] **Allow only the outbound connections you use** from the PerchTail host: the sources (SSH 22, SMB 445, WinRM 5986), the identity provider, the SMTP server, your alert webhooks, `hooks.slack.com` when an alert notifies a Slack channel, and `api.github.com`, `github.com` and GitHub's release asset hosts for the release check. Inbound, only the proxy reaches PerchTail, and push agents reach the proxy. Full list: [data-and-retention.md](data-and-retention.md#what-leaves-the-installation).
- [ ] **Set `UPDATE_CHECK=false` on networks without internet access**, so the release check is never made.
- [ ] **Limit who can call the monitoring endpoints**: keep the monitoring token in your monitoring system only and set `MONITORING_ALLOWED_NETWORKS` to its addresses (and `PROBE_ALLOWED_NETWORKS`, only for a load balancer or orchestrator that can't send the token) ([monitoring.md](monitoring.md)).
- [ ] **Leave `API_DOCS` off.** The API is internal to the web interface.

### Reverse proxy and TLS with nginx

**Never expose PerchTail to the public internet without TLS and a proxy in front**: it holds every source's credentials and reaches all their logs, behind only the session cookie.

1. Keep the published port on loopback (`"127.0.0.1:8080:8000"`).
2. Set `PUBLIC_BASE_URL` in `.env` to the real `https://` URL (used by [SSO](sso-setup.md) and [push agents](source-setup.md#agent-push-agent-for-hosts-not-reachable-inbound)); keep `SESSION_COOKIE_SECURE=true`.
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

With nginx in a container, share a Docker network with `perchtail`, `proxy_pass` to `http://perchtail:8000` and drop the host port publish. With nginx in a container or on another host, set `TRUSTED_PROXIES` (loopback by default) to its address, or the audit log records the proxy's address instead of the client's ([audit-events.md](audit-events.md#client-address)).

### TLS settings

Use Mozilla's "intermediate" profile: TLS 1.2 and 1.3 only, with forward-secret AEAD cipher suites. [Mozilla's SSL Configuration Generator](https://ssl-config.mozilla.org/) writes it for your proxy and its version. For the [nginx example](#reverse-proxy-and-tls-with-nginx), in the `server` block on 443:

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

### Rate limiting

Allow a generous burst: the web interface sends a burst of requests when a page opens, each open Tail polls on its own, and users behind one NAT or office proxy share an address. A push agent's `/agent/connect` is one long-lived request, unaffected. Requests over the limit get 429 from the proxy.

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

## Sources

- [ ] **Use read-only service accounts** with access to the log folders only ([source-setup.md](source-setup.md)).
- [ ] **SSH: use `SSH_HOST_KEY_POLICY=strict`** once hosts are known, adding new keys to `DATA_DIR/ssh_known_hosts` by hand. The default `tofu` pins a key on first connection and refuses a changed one.
- [ ] **SMB: leave Require signing on**, turn **Encrypt** on where servers support SMB 3, and prefer servers that speak SMB 3.1.1 ([source-setup.md](source-setup.md#4-protocol-version-and-auth)).
- [ ] **WinRM: use HTTPS** (default, port 5986) with the certificate checked, and a **JEA endpoint** with the read-only role in [examples/jea](examples/jea/README.md).
- [ ] **Push agents: keep `wss://`** (never `PERCHTAIL_ALLOW_INSECURE=true` outside a test), limit the base path to the log folders, and set `PERCHTAIL_REMOTE_UPGRADE=false` where upgrades must be manual ([agent/README.md](../agent/README.md)). Run agents of 0.7.0 or later: the server reads no file from an older one. Give each agent its own source and token, and regenerate a token when its page warns it may be shared ([agent-service.md](agent-service.md)).
- [ ] **Rotate source credentials** regularly: Settings → Sources flags those older than the age in Settings → Source defaults (90 days by default), and **Update credentials** changes many at once.

## Accounts and access

- [ ] **Keep two local super admins as emergency accounts**, each with MFA, their passwords and backup codes with your emergency credentials. Use them only when SSO or the other admins are unavailable, and review their `user.login` entries in the audit log.
- [ ] **Use SSO for everyone else**, with MFA at the identity provider and groups mapped to roles (Settings → Single sign-on). Unmapped users get "No Access". The issuer must be `https://` on a public address; leave `SSO_ALLOW_HTTP_LOCALHOST` off outside local development.
- [ ] **Turn on Require MFA for local accounts** (Settings → Sign-in security → Two-factor authentication) if you keep other local accounts. Administrators need MFA regardless.
- [ ] **Grant the least access**: grants only on what a role needs, `download` and `manage_alerts` only where needed, global capabilities to few roles. Separate `view_audit_log` and `view_access_report` from administration.
- [ ] **Review access periodically** in Settings → Access review (holdings, accounts without MFA, accounts that haven't signed in for a while). Deactivate accounts no longer needed; deactivating ends their sessions at once.
- [ ] **Tighten the password policy** (Settings → Sign-in security) if needed; the defaults are 12 characters with simple and personal passwords refused.
- [ ] **Bound sessions** (Settings → Sign-in security → Sessions): **Sessions last** as short as your users' working day allows, and **Most sessions per user** if accounts shouldn't be signed in on many devices at once. Keep the server's clock in time with NTP: sessions end by it.
- [ ] **Set a sign-in banner** (Settings → Sign-in security → Sign-in banner) if your policy asks users to be told the rules before they sign in.
- [ ] **Leave password recovery by email off** unless needed; it never serves administrators or SSO accounts.
- [ ] **Use `https://` webhook URLs.** New channels, and any whose URL is changed, require it; one saved with `http://` earlier keeps sending unencrypted, flagged in the alerts list and logged as `alert.webhook_insecure`.
- [ ] **Turn redaction on** (Settings → Redaction) when logs hold secrets or personal data, and check it on real files: it is best effort ([redaction.md](redaction.md)).

## Logging and monitoring

- [ ] **Keep audit retention** as long as required (365 days by default, at least 90). Only a super admin can shorten it.
- [ ] **Leave Audit folder listings on** (default), so every folder browsed is audited.
- [ ] **Watch the audit chain's integrity**: checked daily (`AUDIT_INTEGRITY_CHECK_INTERVAL_DAYS`); a failure shows in `/monitoring/health` and `/metrics` and is logged at `ERROR`. Alert on it and on the events in [monitoring.md](monitoring.md#log-events-worth-alerting-on).
- [ ] **Send the application logs to a separate system** (syslog, SIEM, log collector), so a copy of every audit line is out of reach of whoever controls the host ([Sending logs off the host](#sending-logs-off-the-host)).
- [ ] **Leave `LOG_LEVEL` at `INFO`.** `DEBUG` is for troubleshooting only.

### Sending logs off the host

PerchTail writes the same JSON lines to standard output and to `LOG_DIR/perchtail.log`; ship one, not both. Every audit entry is also a line, named after its action (`user.login`, `file.open`…) with the user, target, client address and session; the full details stay in the audit log. What each log holds: [data-and-retention.md](data-and-retention.md#logs).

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
- **SIEM**: each line is a JSON object with `timestamp` (ISO 8601, UTC), `level`, `event`, and `request_id` on HTTP requests; audit lines add `user_id`, `username`, `target_type`, `target_id`, `client_ip` and `session_id`. With `LOG_FORMAT=ecs` the lines follow the Elastic Common Schema instead ([log-shipping.md](log-shipping.md)). No custom parser needed.

Push agents log to standard error on their hosts ([agent-service.md](agent-service.md)): forward those with the host's tooling.

## Backups and upgrades

- [ ] **Keep the scheduled backup on** (every 24 hours on a new install; Settings → Backups and updates → Backups) and **copy backups off the host** ([backup-and-restore.md](backup-and-restore.md)).
- [ ] **Test a restore** now and then on another host.
- [ ] **Back up before every upgrade** (`python -m app.backup create --reason pre-upgrade`, with maintenance mode on from 1.1.0; the one-click upgrade makes this backup itself) and apply security releases promptly ([SECURITY.md](../SECURITY.md) says which releases get fixes and how fast).
- [ ] **Verify a release before running it**: the image's signature and provenance, and the agents' signed checksums ([verifying-releases.md](verifying-releases.md)).
- [ ] **Treat the updater as root on its host**, if you install it for the one-click upgrade: it holds the Docker socket, so whoever controls it or its token controls the host. Leave `docker-compose.updater.yml` out of `COMPOSE_FILE` where you don't want it, or set `ONE_CLICK_UPGRADE=off` to keep the one-click upgrade off whatever the portal says ([updater.md](updater.md)). Where you run it:
  - **Socket**: only the updater mounts `/var/run/docker.sock`, through the socket's group (`DOCKER_SOCKET_GID`); never add it to the `perchtail` service or any other container.
  - **User**: keep what `docker-compose.updater.yml` sets: uid 65532, not root, a read-only root filesystem, every capability dropped and `no-new-privileges`. Make `.env` writable by that user or group only, not by everyone.
  - **Project folder**: the updater mounts the Compose project's folder read-write at `/compose`, but its user only writes `.env`, as the installation steps leave it; it rewrites that file in place, so its owner, group and mode never change. Keep only the Compose files, `.env` and `secrets/` in that folder.
  - **State volume**: while it writes `.env`, the updater keeps the file's new content in `env-write.json` (mode 0600) in its own state volume, so that a write cut short is finished when it starts again; that copy holds whatever `.env` holds, `CREDENTIAL_ENCRYPTION_KEY` included if it is there, and is deleted as soon as the write is over.
  - **Token**: `secrets/updater_token` from `openssl rand -base64 32`, kept as secret as `CREDENTIAL_ENCRYPTION_KEY`, in a `secrets/` folder only you can open; a new token means restarting both services.
  - **Network**: publish no port for it; only PerchTail reaches it, on the project's network. It needs outbound HTTPS to GitHub, `ghcr.io` and Sigstore's TUF repository only ([updater.md](updater.md#network-access)); allow nothing else if your egress is filtered.
  - **Image**: pin `PERCHTAIL_UPDATER_IMAGE` by the digest that the signed `perchtail-updater-image.json` names, after checking its signature with the release key ([updater.md](updater.md#docker-compose)), and repeat it when you install a newer updater.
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
| `SESSION_TTL_HOURS` | `12` | As short as your users' working day allows; only until **Sessions last** is saved in Settings → Sign-in security, which then decides it |
| `SSO_ALLOW_HTTP_LOCALHOST` | `false` | `false` |
| `LOGIN_MAX_ATTEMPTS`, `LOGIN_LOCKOUT_SECONDS` | `5`, `300` | Keep, or lower the attempts |
| `TRUSTED_PROXIES` | `127.0.0.0/8, ::1` | The reverse proxy's address only |
| `PROBE_ALLOWED_NETWORKS`, `MONITORING_ALLOWED_NETWORKS` | empty | The monitoring system's addresses |
| `SSH_HOST_KEY_POLICY` | `tofu` | `strict` |
| `LOCAL_SOURCE_ROOTS` | empty (local sources off) | Empty, or read-only log folders |
| `API_DOCS` | `false` | `false` |
| `UPDATE_CHECK` | `true` | `false` on networks without internet access |
| `ONE_CLICK_UPGRADE` | `allowed` (the switch in Settings, off by default, decides) | `off` where the one-click upgrade must never run; `allowed` with an updater you run as above |
| `AUDIT_INTEGRITY_CHECK_INTERVAL_DAYS` | `1` | `1` |
| `LOG_LEVEL` | `INFO` | `INFO` |
| `MAX_FETCH_MB`, `MAX_DECOMPRESSED_MB`, `REMOTE_READ_TIMEOUT_SECONDS` | `2048`, `2048`, `60` | Lower if your logs are smaller, to bound what one request can take |
