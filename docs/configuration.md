# Configuration reference

Every setting of a PerchTail server and its push agents: default, accepted values, effect and where to change it.

Related guides: [admin-guide.md](admin-guide.md) (day-to-day administration), [user-guide.md](user-guide.md), [agent-service.md](agent-service.md) (running the push agent as a service), [troubleshooting.md](troubleshooting.md), [upgrade.md](upgrade.md), [backup-and-restore.md](backup-and-restore.md), [monitoring.md](monitoring.md), [install-from-source.md](install-from-source.md), [source-setup.md](source-setup.md), [sso-setup.md](sso-setup.md), [credential-key-rotation.md](credential-key-rotation.md) and [high-availability.md](high-availability.md).

<!-- private -->
Audience: the administrators who deploy and run PerchTail.
<!-- /private -->

PerchTail has two kinds of settings:

- **Environment variables**, read at startup: paths, keys, limits that protect the host, network trust. Changing one needs a restart.
- **System settings**, stored in the database and changed in the web interface under **Settings** (**Source defaults**, **Sign-in security**, **Redaction**, **Explorer and limits**, **Alerts**, **Backups and updates**, **Audit log** and **Agents**). They apply without a restart.

<!-- private -->
- Environment variables cover what the operator of the host decides.
<!-- /private -->

**Contents:** [How environment variables are read](#how-environment-variables-are-read) · [Storage and paths](#storage-and-paths) · [Keys, security and sessions](#keys-security-and-sessions) · [Sources and connectors](#sources-and-connectors) · [Scratch and limits](#scratch-and-limits) · [Logging](#logging) · [Audit log](#audit-log) · [Monitoring and reverse proxy](#monitoring-and-reverse-proxy) · [Backups](#backups) · [Updates and agent upgrades](#updates-and-agent-upgrades) · [Other variables](#other-variables) · [Push agent](#push-agent) · [System settings](#system-settings) · [Settings → Agents](#settings--agents)

## How environment variables are read

Each variable is the setting's name in upper case, with no prefix.

- **Where they come from.** The process environment, then a `.env` file in the working directory; the environment wins. Docker Compose loads the `.env` next to `docker-compose.yml`; an install from source loads `/etc/perchtail/perchtail.env` ([install-from-source.md](install-from-source.md)). [`.env.example`](../.env.example) is the template for both.
- **Names** are case-insensitive. An unknown variable is ignored without a warning: check the spelling.
- **Values.** Booleans accept `true`/`false`, `1`/`0`, `yes`/`no`, `on`/`off`. Sizes in MB or GB accept decimals. A wrong value stops PerchTail at startup with an error naming the variable.
- **Applying a change.** Docker Compose: `docker compose up -d` (`docker compose restart` keeps the old environment). From source: `sudo systemctl restart perchtail`.
- **The Docker image sets** `DATA_DIR=/data/db`, `LOG_DIR=/data/logs`, `SCRATCH_DIR=/data/scratch`, `BACKUP_DIR=/data/backups`, `AGENT_BINARIES_DIR=/app/agent-binaries` and `PERCHTAIL_INSTALL=docker`. Leave them unset unless you mount a volume elsewhere. The Helm chart sets `PERCHTAIL_INSTALL=kubernetes` ([kubernetes.md](kubernetes.md)).
- **Variables read by other programs** (`HTTPS_PROXY`, `TZ`, `SMB_EXPERIMENTAL_TRANSPORT_RECEIVE_TIMEOUT`) must be in the process environment, not only in `.env`.

<!-- private -->
- PerchTail reads its settings with pydantic-settings (`backend/app/config.py`, class `Settings`); the variable is the field name in upper case.
- Compose loads `.env` into the container's environment through `env_file`; the systemd unit loads `/etc/perchtail/perchtail.env`.
- A value outside a fixed list also stops PerchTail at startup. `docker compose up -d` recreates the container with the new `.env`. The image's variables are set in the `Dockerfile`.
- Docker Compose and the systemd unit put the other programs' variables in the process environment; a `.env` file read only by PerchTail's own settings, as when you start `uvicorn` by hand in `backend/`, doesn't.
<!-- /private -->

Defaults below are the code's. Relative paths are relative to the working directory: `backend/` for a checkout, `/opt/perchtail/backend` with the install guide's paths.

## Storage and paths

| Variable | Default | Accepted values | Effect |
|---|---|---|---|
| `DATA_DIR` | `./data/db` (`/data/db` in the image) | A directory path | What must be backed up: the database, the credential salt and SSH `known_hosts` (unless set elsewhere below), plus the instance lock: one PerchTail process, or one `alembic upgrade`, per `DATA_DIR`. Mode `0700`. Keep it on a local disk: SQLite's WAL mode doesn't work over a network share. |
| `DATABASE_URL` | `sqlite:///<DATA_DIR>/perchtail.db` | `sqlite:///` + path (four slashes for an absolute path, `sqlite:////var/lib/perchtail/perchtail.db`), or `postgresql://user:password@host:5432/database` (also `postgres://`, `postgresql+psycopg://`) with libpq options such as `sslmode` and `sslrootcert` in the query | The database: SQLite elsewhere than `DATA_DIR`, or PostgreSQL 18 or later ([PostgreSQL](#postgresql)). Never shown with its password. `python -m app.backup` backs up and restores either ([backup-and-restore.md](backup-and-restore.md#postgresql)). |
| `DATABASE_URL_FILE` | empty | A file path | Reads `DATABASE_URL` from this file (a Docker or Kubernetes secret); trailing line breaks are removed. Setting both, or a missing or empty file, stops PerchTail at startup naming the variable, never its value. |
| `DATABASE_POOL_SIZE` | `10` | A whole number, at least 1 | Database connections kept open, on SQLite and PostgreSQL. A request only holds one while it works on the database, never while it reads a source, sends its answer or waits for a server thread; one that finds none free within 10 seconds gets 503 `database_busy` with `Retry-After`. |
| `DATABASE_MAX_OVERFLOW` | `20` | A whole number, at least 0 | Extra connections during a burst, on SQLite and PostgreSQL. On PostgreSQL the defaults use at most 30 connections (one holds the instance lock): keep the server's `max_connections` above that. |
| `DATABASE_REQUIRE_VERIFIED_TLS` | `true` | `true`, `false` | PostgreSQL only: `true` refuses to start when the database isn't on this host and `sslmode` (from the URL, or `PGSSLMODE`) isn't `verify-ca` or `verify-full` (`startup.database_tls_not_verified`, `CRITICAL`). `false` starts with a warning and a notice on the system settings pages. Use `false` only on a network nobody else can reach, such as a Docker Compose project's network. |
| `CREDENTIAL_SALT_PATH` | `<DATA_DIR>/credential_salt` | A file path | The per-install random salt that, with `CREDENTIAL_ENCRYPTION_KEY`, protects stored credentials, SSO, MFA and SMTP secrets, webhook URLs and the audit hash chain. Losing it makes all of those unreadable: see [backup-and-restore.md](backup-and-restore.md#what-the-keys-and-the-salt-protect). |
| `SSH_KNOWN_HOSTS_PATH` | `<DATA_DIR>/ssh_known_hosts` | A file path | The pinned SSH host keys. Losing it resets pinning: with `SSH_HOST_KEY_POLICY=tofu` every key is trusted again on next connection. |
| `LOG_DIR` | `./data/logs` (`/data/logs` in the image) | A directory path | PerchTail's own log, `perchtail.log`, and its archives ([Logging](#logging)). The built-in application-log source follows a change at the next start (audited `source.update`, reason `log_dir_changed`). |
| `SCRATCH_DIR` | `./data/scratch` (`/data/scratch` in the image) | A directory path | Short-lived copies of fetched files and ZIPs being built; emptied at startup. Never a filesystem root, or a directory that is or contains `DATA_DIR`, `LOG_DIR`, `BACKUP_DIR`, the database's folder, the credential salt or the SSH `known_hosts` file (PerchTail then refuses to clear it, `scratch.leftovers_not_cleared`). Best on its own disk. |
| `BACKUP_DIR` | `backups` next to `DATA_DIR` (`./data/backups`; `/data/backups` in the image) | A directory path | Encrypted backups. See [Backups](#backups). |
| `HELP_DOCS_DIR` | the checkout's `docs/` when it exists, otherwise `/app/docs` (where the image keeps its copy) | A directory path | The Markdown guides the in-app help shows. They are read once per process: restart after changing them. Without a readable folder the help is empty and PerchTail logs `help.docs_missing` (WARNING). |
| `DERIVED_FROM_DATA_DIR` | (computed) | Not a setting | Internal; a value set in the environment is replaced at startup. |

<!-- private -->
- `DATA_DIR`: the instance lock file is `.perchtail.lock`; PerchTail limits the directory to its own user (`0700`).
- `CREDENTIAL_SALT_PATH`: the salt is 16 bytes, created on first use, readable by PerchTail's user only. It also derives the hash Tail and alerts use to recognise a file's start.
- `LOG_DIR`: the source update has no user.
- `SCRATCH_DIR` also holds remote copies of archives.
- `HELP_DOCS_DIR`: every `*.md` but `design-decisions.md` and `*-full.md` is read, without its private blocks. A guide whose private block is unbalanced, nested or not alone on its line is left out whole (`help.private_block_invalid`, WARNING, with the file and line).
- `DERIVED_FROM_DATA_DIR`: PerchTail records which of `DATABASE_URL`, `CREDENTIAL_SALT_PATH` and `SSH_KNOWN_HOSTS_PATH` were left to default, so the move of a layout from before 0.5.0 never touches a path you set.
- `DATABASE_POOL_SIZE`, `DATABASE_MAX_OVERFLOW`: a request that waited 10 seconds for a connection is logged as `database.pool_exhausted` (WARNING, with the route, never the request's parameters or body). An in-memory SQLite database keeps SQLAlchemy's own pool, which takes no size. Each step of a request (a dependency, the endpoint) that only read gives its connection back before it returns (`app/db.py`, `ends_read_transaction`; `app/api/routing.py`); one that wrote keeps it until the request commits, and says so at DEBUG (`db.transaction_kept_open`, with the step's name).
- `DATABASE_URL`: the log and error messages hide the password. `DATABASE_REQUIRE_VERIFIED_TLS=false`: the warning is logged at every start, and the pages (for example Settings → Explorer and limits) say at the top that the connection to the database doesn't verify its certificate. "On this host" means a Unix socket, `localhost` or a loopback address.
<!-- /private -->

### PostgreSQL

SQLite in `DATA_DIR` is the default and needs nothing. For PostgreSQL, give PerchTail an empty database on PostgreSQL 18 or later and point `DATABASE_URL` (or `DATABASE_URL_FILE`) at it; `alembic upgrade head`, which the Docker image runs before every start, creates the schema. To move an existing SQLite install with its data, use `python -m app.migrate_database` ([upgrade.md](upgrade.md#moving-from-sqlite-to-postgresql)). For a PostgreSQL of its own in Docker Compose, use `docker-compose.postgres.yml` ([README](../README.md#running-on-postgresql-with-docker-compose)).

- **The database.** UTF8, owned by PerchTail's role. PerchTail refuses a server older than 18 (`startup.database_version_unsupported`) or another encoding (`startup.database_encoding_unsupported`). Recommended, so lists sort as on SQLite: `CREATE DATABASE perchtail OWNER perchtail ENCODING 'UTF8' LOCALE_PROVIDER builtin BUILTIN_LOCALE 'C.UTF-8' TEMPLATE template0;`.
- **The `pg_trgm` extension.** The schema migration creates it (`CREATE EXTENSION IF NOT EXISTS pg_trgm`). It is trusted, so the database owner may create it; where extensions are restricted, have an administrator create it first.
- **TLS.** Over a network, verify the server's certificate: `postgresql://perchtail:<password>@db.example.com:5432/perchtail?sslmode=verify-full&sslrootcert=/run/secrets/pg-ca.pem` (add `sslcert` and `sslkey` for a client certificate). libpq's default `prefer` checks nothing, so PerchTail refuses it by default (`DATABASE_REQUIRE_VERIFIED_TLS`); `PGSSLMODE` in the environment counts as `sslmode` too. This is decided from the URL and the environment (`PGHOST`, `PGHOSTADDR`, `PGSSLMODE`) before PerchTail connects, so a password never goes to an unverified server, and checked again on the connection. A database on the same host (Unix socket, `localhost`, `127.0.0.1`, `::1`) needs no TLS; with `hostaddr`, that address must be a loopback one too, and a list of hosts counts as local only when every host is.
- **The password.** Keep it out of `.env`: put the whole URL in a secret named by `DATABASE_URL_FILE`, or give the password through `PGPASSWORD` or `PGPASSFILE`. Percent-encode `@`, `:`, `/` and `%` in a URL.
- **Connections.** A pool of `DATABASE_POOL_SIZE` (plus up to `DATABASE_MAX_OVERFLOW`), shown as `application_name=perchtail` in `pg_stat_activity`. A connection attempt gives up after 10 seconds, and TCP keepalives detect a dead server.
- **One instance per database.** PerchTail and `alembic upgrade` also take an advisory lock in the database, so a second instance on the same database refuses to start (`startup.instance_lock_held`, `lock` `database`). The lock is checked every minute and taken again after a lost connection (`database.instance_lock_reacquired`, warning). If another instance took it meanwhile, PerchTail logs `database.instance_lock_lost` (critical), pauses its scheduled jobs (alerts, backups, purges, index passes) and `/readyz` fails with `database_lock` until restart: stop one of the two.
- **`DATA_DIR` is still needed.** It holds the credential salt, the SSH host keys, the audit chain marker, the instance lock and the first super admin's password: keep it persistent and back it up as with SQLite.

<!-- private -->
- Both refusals (version and encoding) are at `CRITICAL`.
- `pg_trgm`: the migration adds a trigram index on the file-name index's paths. The explorer's search across sources uses it and finds the same files as on SQLite in a database whose locale ignores the case of every letter, such as `C.UTF-8`; the plain `C` locale ignores it for ASCII letters only, so there a text of three characters or more tells `É` from `é`.
- TLS: libpq's options go in the URL's query; `prefer` encrypts when it can.
- Connections: each is checked before use (pre-ping) and replaced after 30 minutes.
- Advisory lock: `pg_try_advisory_lock`, held besides the lock file in `DATA_DIR`, for a second instance with another `DATA_DIR`. The lock goes with the connection holding it, however the process ends; a server restart, a failover or a firewall cutting the idle connection also ends it. Keepalives: after 30 seconds idle, every 10 seconds, 3 misses. The check is the `database_lock_check` job, which takes the lock on a new connection; `database.instance_lock_lost` names the other instance.
<!-- /private -->

## Keys, security and sessions

| Variable | Default | Accepted values | Effect |
|---|---|---|---|
| `CREDENTIAL_ENCRYPTION_KEY` | `changeme` | Any string; generate one with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` | The root secret. With the salt it encrypts source credentials, SSO settings, MFA secrets, webhook URLs and the SMTP password, keys the audit hash chain, and encrypts backups unless `BACKUP_ENCRYPTION_KEY` is set. PerchTail refuses to start while it is `changeme` (`startup.insecure_credential_encryption_key`) or weak: under 32 bytes or 128 bits of estimated entropy (`startup.weak_credential_encryption_key`; see `CREDENTIAL_KEY_REFUSE_WEAK`). Changing it needs a rotation: [credential-key-rotation.md](credential-key-rotation.md). |
| `CREDENTIAL_ENCRYPTION_KEY_FILE` | empty | The path of a readable file | Reads the key from a file (a mounted secret), so it isn't in the environment; trailing line breaks are removed. Set this or `CREDENTIAL_ENCRYPTION_KEY`, not both: both, or a missing, unreadable or empty file, stops startup naming `CREDENTIAL_ENCRYPTION_KEY_FILE`. Checked like the variable. `python -m app.backup` and `python -m app.rotate_credential_key` read it too. |
| `CREDENTIAL_KEY_REFUSE_WEAK` | `true` | `true`, `false` | `false` lets PerchTail start with a key that fails the strength check, only while you rotate it (the shipped `changeme` is always refused): warnings at every start (`startup.weak_credential_encryption_key`, `startup.weak_credential_key_allowed`) and a notice on the system settings pages. Rotate ([credential-key-rotation.md](credential-key-rotation.md)), then remove `CREDENTIAL_KEY_REFUSE_WEAK=false`. Keys from the generator above always pass. |
| `API_DOCS` | `false` | `true`, `false` | `true` serves the API documentation at `/docs` and `/redoc` and the schema at `/openapi.json`; off, they answer 404. The API is internal to the web UI and may change. |
| `CREDENTIAL_SALT_ALLOW_REGENERATE` | `false` | `true`, `false` | Leave it `false`: with the salt missing and encrypted data present, PerchTail refuses to start (`startup.credential_salt_missing`) so you can restore the salt. `true` starts with a new salt (`startup.credential_salt_regenerated`): every source credential, SSO secret, MFA secret, webhook URL and the SMTP password must be entered again, and older audit rows fail the integrity check. Set it back to `false` afterwards. |
| `SESSION_TTL_HOURS` | `12` | A whole number of hours | How long a sign-in lasts, whatever the activity; the cookie has the same lifetime. |
| `SESSION_COOKIE_SECURE` | `true` | `true`, `false` | The `Secure` flag on the session and SSO cookies. Keep `true` behind HTTPS; on plain `http://` sign-in silently fails, so use `false` only for local tests. Cookies are `__Host-perchtail_session` and `__Host-perchtail_sso_state` with `true`, `perchtail_session` and `perchtail_sso_state` with `false`. Changing it signs everyone out. |
| `LOGIN_MAX_ATTEMPTS` | `5` | A whole number | A username is locked after this many failed sign-ins less than `LOGIN_LOCKOUT_SECONDS` apart (a success clears it); a client address (IPv6: its `/64`) after as many failures against any usernames, which successes don't clear, for everyone behind it. Behind a reverse proxy, set `TRUSTED_PROXIES`. An active local super admin with MFA on is locked per username and address. See [troubleshooting.md](troubleshooting.md#too-many-failed-login-attempts-try-again-later). |
| `LOGIN_LOCKOUT_SECONDS` | `300` | A whole number of seconds | How long the lockout lasts. Kept in memory: a restart clears it. |
| `INITIAL_ADMIN_USERNAME` | `admin` | A username | The break-glass super admin created on first start, only when there are no users. Its generated password is in `DATA_DIR/initial-admin-password` (readable by PerchTail's user only; the log only names the file, `initial_super_admin.seeded`), must be changed at first sign-in, and the file is then deleted. Changing the variable later does nothing. |
| `SSO_ALLOW_HTTP_LOCALHOST` | `false` | `true`, `false` | The OIDC issuer and its endpoints must be `https://`. `true` also accepts `http://` on `localhost`, `127.0.0.1` and `::1` for local development with a test identity provider ([sso-setup.md](sso-setup.md)), and also lets PerchTail call an identity provider on those loopback addresses, which the address policy otherwise refuses. Never on another host. |
| `PUBLIC_BASE_URL` | `http://localhost:8080` | The external URL users reach PerchTail at, without a trailing slash | Builds the OIDC redirect URI `<PUBLIC_BASE_URL>/auth/sso/callback`, which must match the one registered at the identity provider ([sso-setup.md](sso-setup.md)), and the links in password-reset emails, which need it to start with `https://`. |

<!-- private -->
- `CREDENTIAL_ENCRYPTION_KEY` also keys the hash Tail and alerts use to recognise a file's start.
- `CREDENTIAL_ENCRYPTION_KEY_FILE`: the final line break may be `\n` or `\r\n`; "checked like the variable" means `changeme` and weak keys.
- Weak key: shorter than 32 bytes once decoded (a hex or base64 key counts the bytes it decodes to, any other key its UTF-8 bytes) or under 128 bits of estimated entropy (its length times the Shannon entropy of its characters, capped by its size compressed with zlib, so a repeated word or phrase doesn't pass). The notice on the pages (for example Settings → Explorer and limits) says the key is weaker than recommended. The rotation runs with the weak key.
- `API_DOCS` is off because the schema lists every endpoint for whoever can reach the server, and the API may change before 1.0.
- `SESSION_COOKIE_SECURE`: browsers drop a `Secure` cookie over plain HTTP, hence no error. `__Host-` cookies can be set only by PerchTail's own host, over HTTPS.
- `LOGIN_MAX_ATTEMPTS`: behind a NAT or a shared proxy, that many failures by anyone there lock that address for `LOGIN_LOCKOUT_SECONDS`. The super admin rule means it can't be locked out from every address; without MFA on yet, it's locked per username like any other account.
- `INITIAL_ADMIN_USERNAME`: the log field is `password_file`.
- `SSO_ALLOW_HTTP_LOCALHOST`: the address policy otherwise refuses any IdP at a private, loopback or link-local address. `PUBLIC_BASE_URL` is also where the browser returns after an SSO sign-in.
<!-- /private -->

## Sources and connectors

| Variable | Default | Accepted values | Effect |
|---|---|---|---|
| `LOCAL_SOURCE_ROOTS` | empty | Comma-separated absolute directories, for example `/mnt/host-logs` | The directories "Local disk" sources may read, with everything beneath them. Empty turns local-disk sources off (only the built-in application-log source reads local disk). Checked on every access after following symlinks, so narrowing it also stops existing sources. Set only here, never in the web interface. See [source-setup.md](source-setup.md#local-disk-directories-on-the-perchtail-host-itself). |
| `SSH_HOST_KEY_POLICY` | `tofu` | `tofu`, `strict` | `tofu` pins a server's key on first connection and logs its fingerprint; `strict` refuses a key not already in `SSH_KNOWN_HOSTS_PATH`. A changed key is always refused. See [source-setup.md](source-setup.md#6-host-key-pinning). |
| `REMOTE_READ_TIMEOUT_SECONDS` | `60` | A whole number of seconds | How long an SSH/SFTP or SMB source may stay silent before the call fails. A background source check is given up after twice this plus 10 seconds. |
| `MAX_FETCH_MB` | `2048` | A number of MiB (1 MiB = 1,048,576 bytes) | The largest file fetched from a remote source, and the largest total of a folder ZIP; over it, HTTP 413. For a `.zip` on SSH, SMB or WinRM, which is read in place, it counts what each operation transfers, so a larger `.zip` can still be browsed and its files opened. Downloading a whole archive, a `.tar.gz` or a `.gz` counts its stored size. |
| `MAX_DECOMPRESSED_MB` | `2048` | A number of MiB | The largest size a `.gz` file or one archive member may decompress to (HTTP 413 above). A guard against archive bombs. |

<!-- private -->
- `LOCAL_SOURCE_ROOTS` is set only in the environment so that a web admin can't point a source at the server's own database or keys.
- `REMOTE_READ_TIMEOUT_SECONDS` keeps a server that stalls after login from holding a worker. For SSH it bounds the banner, authentication, channel and SFTP reads; for SMB the connection and the server's answers.
- `MAX_FETCH_MB` for a `.zip` read in place: expanding it transfers the archive's end (its index and end records); opening, following or downloading one of its files transfers that file's header and compressed data, plus the index to find it. An operation that would transfer more than the limit (a huge index, or a file whose compressed size passes it) gets the same 413.
<!-- /private -->

## Scratch and limits

| Variable | Default | Accepted values | Effect |
|---|---|---|---|
| `SCRATCH_MAX_GB` | `5.0` | A number of GiB | The most scratch may hold. Over it, files nobody has open are evicted (`scratch.size_guard_eviction`); if that isn't enough, new opens, downloads, ZIPs and archive listings get HTTP 507 (`scratch.full`). Checked before each copy, so copies at once can pass it ([sizing.md](sizing.md#scratch-disk)). |
| `SCRATCH_IDLE_SECONDS` | `300` | A whole number of seconds | A file untouched this long is deleted, unless it is still being fetched, redacted or sent. |
| `SCRATCH_SWEEP_INTERVAL_SECONDS` | `60` | A whole number of seconds | How often the idle sweep and the size guard run. |
| `SCRATCH_MIN_FREE_GB` | `1.0` | A number of GiB; `0` with `SCRATCH_MIN_FREE_PERCENT=0` turns the check off | Free space to keep on the scratch filesystem; a new fetch is refused (HTTP 507, `scratch.disk_low`) below the larger of this and `SCRATCH_MIN_FREE_PERCENT`. |
| `SCRATCH_MIN_FREE_PERCENT` | `5.0` | A percentage of the filesystem | The same floor, as a share of the filesystem. |
| `SHUTDOWN_TIMEOUT_SECONDS` | `20` | A whole number of seconds | How long a stop waits for background jobs and workers. Keep the container's stop grace period above it (`docker-compose.yml`: `stop_grace_period: 30s`). |

<!-- private -->
- `SCRATCH_MAX_GB`: `SCRATCH_MIN_FREE_GB` and `SCRATCH_MIN_FREE_PERCENT` keep the disk from filling when copies running at once pass it.
- `SCRATCH_IDLE_SECONDS` applies even if a client never closed the file; for one still busy, its time counts from when that ends.
- `SHUTDOWN_TIMEOUT_SECONDS` waits for the running background jobs and the file-name index and source-check workers.
<!-- /private -->

How much work runs at once is a system setting: the **Limits** card of **Settings → Explorer and limits** ([System settings](#system-settings)).

## Logging

PerchTail logs JSON lines to standard output and to `LOG_DIR/perchtail.log`, which rotates at `LOG_MAX_FILE_MB` or at midnight; rotated files are compressed as `perchtail.log.<date>.<n>.gz`.

| Variable | Default | Accepted values | Effect |
|---|---|---|---|
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`, or any other name of a Python logging level (any case); anything else counts as `INFO` | The lowest level logged. `DEBUG` can write gigabytes a day. |
| `LOG_RETENTION_DAYS` | `30` | A whole number of days; `0` keeps archives regardless of age | Older archives are deleted. |
| `LOG_MAX_FILE_MB` | `100` | A number of MiB; `0` rotates at midnight only | The size at which the active file rotates. |
| `LOG_MAX_TOTAL_MB` | `2048` | A number of MiB; `0` for no limit | The most all logs may take; oldest archives go first. When this deletes archives retention would have kept, PerchTail logs `logs.retention.size_limit` and reports it in `/monitoring/health`. |
| `LOG_QUIET_THIRD_PARTY` | `true` | `true`, `false` | At `DEBUG` only: `true` caps the protocol libraries at `INFO`. `false` lets them log at `DEBUG`, which can include content read from sources before redaction and makes reads slow: only briefly, to debug a connection (warning `logging.third_party_debug` at startup). |

<!-- private -->
- At `INFO` and above, the SMB and SSH libraries (`smbprotocol`, `spnego`, `paramiko`) log only warnings and errors, since at `INFO` they log every SMB message and SSH session. `DEBUG` volume is mostly SMB and SSH packet dumps.
- `LOG_QUIET_THIRD_PARTY=true` keeps PerchTail's own DEBUG lines; the libraries it caps are SMB, SSH, WinRM and HTTP; `false` also makes the logs large. No effect at `INFO` and above.
<!-- /private -->

## Audit log

What the audit log keeps, and whether its page is shown, are system settings ([Settings → Audit log](#settings--audit-log)). These variables set how often its jobs run.

| Variable | Default | Accepted values | Effect |
|---|---|---|---|
| `AUDIT_PURGE_INTERVAL_SECONDS` | `86400` (a day) | A whole number of seconds | How often entries older than `audit_retention_days` are deleted. A missed run happens after the next start. |
| `AUDIT_INTEGRITY_CHECK_INTERVAL_DAYS` | `1` | A whole number of days | How often the hash chain is verified. A break logs `audit_integrity.chain_broken` and is recorded as `audit.integrity_check_failed`. Also catches up after a restart. |

## Monitoring and reverse proxy

Who may call `/healthz`, `/readyz`, `/monitoring/health` and `/metrics`: [monitoring.md](monitoring.md#who-may-call-them). The monitoring token is generated in **Settings → Monitoring**.

| Variable | Default | Accepted values | Effect |
|---|---|---|---|
| `PROBE_ALLOWED_NETWORKS` | empty | Comma-separated IP addresses or CIDR blocks | Callers that may use `/healthz` and `/readyz` without the token (a load balancer, a kubelet). A local caller without proxy headers (the Docker `HEALTHCHECK`) is always allowed. A malformed entry stops startup, naming it. |
| `MONITORING_ALLOWED_NETWORKS` | empty | Comma-separated IP addresses or CIDR blocks | When set, `/monitoring/health` and `/metrics` also require the caller to be in one of these networks (others get `403`). A malformed entry stops startup. |
| `TRUSTED_PROXIES` | `127.0.0.0/8, ::1` (loopback only) | Comma-separated IP addresses or CIDR blocks | The reverse proxies whose `X-Forwarded-For` is believed; from anyone else, the client address is the TCP peer. That address is what the audit log records and the two lists above check. Set it to your proxy's address; never a range that holds clients, which could then name their own address. A malformed entry stops startup. See [audit-events.md](audit-events.md#client-address). |
| `FORWARDED_ALLOW_IPS` | none | Not used | No effect; an old `.env` setting it still starts. Move its addresses to `TRUSTED_PROXIES`. |

<!-- private -->
- `TRUSTED_PROXIES`: on a request from a trusted proxy, the client address is the first address in `X-Forwarded-For`, read from the right, that isn't a trusted proxy; elsewhere `X-Forwarded-For` is ignored. Needed for a proxy in another container or on another machine.
- `FORWARDED_ALLOW_IPS`: the Docker image and the systemd unit in [install-from-source.md](install-from-source.md) run uvicorn with `--no-proxy-headers`, so uvicorn never reads proxy headers and PerchTail resolves the client address itself, from `TRUSTED_PROXIES`.
<!-- /private -->

## Backups

How backups are made, checked and restored: [backup-and-restore.md](backup-and-restore.md). The interval of scheduled backups is a system setting (`backup_interval_hours`).

| Variable | Default | Accepted values | Effect |
|---|---|---|---|
| `BACKUP_DIR` | `backups` next to `DATA_DIR` (`/data/backups` in the image) | A directory path | Where backups are written, readable by PerchTail's user only; listed (not downloadable) in **Settings → Backups and updates**. Copy them off the host. |
| `BACKUP_KEEP` | `7` | A whole number; below 1 counts as 1 | Manual and scheduled backups kept; the oldest goes when a new one is made. The last 3 `pre-upgrade` backups are kept separately. |
| `BACKUP_ENCRYPTION_KEY` | empty | Any string; generate it like `CREDENTIAL_ENCRYPTION_KEY` | When set, new backups are encrypted with it instead of `CREDENTIAL_ENCRYPTION_KEY`, and open only with it. Keep it apart from the backups and from `CREDENTIAL_ENCRYPTION_KEY`. |

<!-- private -->
- `BACKUP_DIR` is listed in the **Backups** card; `python -m app.backup` and the scheduled backup write there. The key in `BACKUP_ENCRYPTION_KEY` is derived from it.
<!-- /private -->

## Updates and agent upgrades

| Variable | Default | Accepted values | Effect |
|---|---|---|---|
| `UPDATE_CHECK` | `true` | `true`, `false` | `true` allows the daily release check (one request to `api.github.com`, nothing about the install sent), which the **Updates** switch can still turn off. `false`: never, and the switch is disabled. Use `false` without internet access. |
| `PERCHTAIL_INSTALL` | empty (`docker` in the image, `kubernetes` with the Helm chart) | `docker`, `kubernetes`, or anything else | Which upgrade steps the **Updates** card shows: Docker, `helm upgrade`, or install from source. See [upgrade.md](upgrade.md#the-updates-card). |
| `AGENT_BINARIES_DIR` | empty (`/app/agent-binaries` in the image) | A directory path | The signed push-agent binaries of this version (`perchtail-agent-<version>-<os>-<arch>`, `SHA256SUMS`, `SHA256SUMS.sig`), served to agents upgraded from the portal. Without them, agents download the release from GitHub; **Settings → Agents** says so. Release images carry them; an image built from a checkout doesn't. |

<!-- private -->
- `PERCHTAIL_INSTALL`: `docker` matches in any case.
<!-- /private -->

## Other variables

Read by PerchTail, its commands or its libraries, outside its own settings.

| Variable | Read by | Effect |
|---|---|---|
| `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY` | The release check | The update check goes through this proxy. A proxy password in the URL is masked in the **Updates** card's error. |
| `TZ` | The agent upgrade window | The time zone of the automatic agent upgrade window; without it, the system's (UTC in the Docker image). **Settings → Agents** shows it. |
| `SMB_EXPERIMENTAL_TRANSPORT_RECEIVE_TIMEOUT` | The SMB library | Seconds of silence from an SMB server before pending requests fail. Defaults to `REMOTE_READ_TIMEOUT_SECONDS`. |
| `NEW_CREDENTIAL_ENCRYPTION_KEY` | `python -m app.rotate_credential_key` | The key to rotate to (asked for if unset). Pass it to that command only, never in `.env`. See [credential-key-rotation.md](credential-key-rotation.md). |
| `PERCHTAIL_IMPORT_*` | YAML import (**Settings → Import / export**) | A credential in an import file may be `${env:PERCHTAIL_IMPORT_<NAME>}`, read at import time; only this prefix is read. See [bulk-import.md](bulk-import.md#credentials). |
| `SEARCH_INDEX_*` | Nothing | Ignored since 0.7.0 (the content index was removed); an old `.env` still starts. |

<!-- private -->
- These aren't fields of `Settings`. The release check uses httpx; the SMB variable is smbprotocol's, which checks the connection before failing pending requests; PerchTail sets it unless you set it yourself.
<!-- /private -->

**Test only.** `PERCHTAIL_TEST_PATCH_MODULE`, `PERCHTAIL_TEST_MODE`, `E2E_ADMIN_USERNAME`, `E2E_ADMIN_PASSWORD`, `E2E_ADMIN_TOTP_SECRET` and `SCHEMATHESIS_MAX_EXAMPLES` are for the test suites: never set them on a deployment. The Docker image refuses the first two.

<!-- private -->
- `PERCHTAIL_TEST_PATCH_MODULE` loads a test double at startup, used by the end-to-end test server, and only together with `PERCHTAIL_TEST_MODE=true`; set without it, PerchTail refuses to start. `E2E_ADMIN_USERNAME`, `E2E_ADMIN_PASSWORD` and `E2E_ADMIN_TOTP_SECRET` are the account `app.seed_e2e_admin` creates for the end-to-end tests, and its MFA secret; `SCHEMATHESIS_MAX_EXAMPLES` drives the property-based API tests.
<!-- /private -->

The HTTP API behind the web interface is internal and may change before 1.0; only `/healthz`, `/readyz`, `/monitoring/health` and `/metrics` are meant for other tools.

## Push agent

The push agent reads these from its own environment on its host ([agent/README.md](../agent/README.md), [agent-service.md](agent-service.md)), not from the server's `.env`.

| Variable | Default | Accepted values | Effect |
|---|---|---|---|
| `PERCHTAIL_SERVER_URL` | required | `wss://<host>/agent/connect` | The server's agent endpoint. `ws://` is refused unless `PERCHTAIL_ALLOW_INSECURE` is true; any other scheme always. |
| `PERCHTAIL_AGENT_TOKEN` | required | The enrollment token shown once when the source's agent token is generated | Authenticates the agent. Keep the file holding it readable by root only. |
| `PERCHTAIL_BASE_PATH` | required | A local directory | The only root the agent serves. Missing, not a folder or unreadable stops it at startup. |
| `PERCHTAIL_ALLOW_INSECURE` | unset (false) | `true`/`false`, `1`/`0`, `yes`/`no`, `on`/`off` | Allows `ws://`: the token and every file then travel in clear text. Tests or a fully trusted network only. |
| `PERCHTAIL_REMOTE_UPGRADE` | unset (allowed) | `true`/`false`, `1`/`0`, `yes`/`no`, `on`/`off` | `false` refuses every upgrade from the portal, whatever the server's policy. Any other value stops the agent at startup, so a typo can't leave upgrades on. |

The agent uses `HTTPS_PROXY` and `NO_PROXY` for its connection to the server and for downloads from GitHub.

<!-- private -->
- The agent's code is in `agent/`; it uses Go's standard proxy variables.
<!-- /private -->

## System settings

System settings are on the Settings pages, for super admins and roles with `manage_system_settings`: **Source defaults** (Sources), **Sign-in security** (Access), **Redaction** (Content, super admins only), **Explorer and limits** (Content), **Alerts**, **Backups and updates** and **Monitoring** (Operations), and the **Audit log** page (Audit). Cards are named below as on screen. A switch or list saves at once, a number with its **Save** button, and the **Limits** and **Password policy** cards with one button each. Each change is audited as `system_settings.update` and applies without a restart. Settings are stored in the database, so they are in every backup, but not in the YAML export.

The key is the setting's name as it appears in `system_settings.update` audit entries.

<!-- private -->
- The address of the former System page (`#/settings/system`) opens **Settings → Explorer and limits**. A setting nobody changed has its default from the code; values live in the `system_setting` table.
- The key is the name in `backend/app/system_settings.py`.
<!-- /private -->

### Settings → Explorer and limits

#### Explorer card

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `connections_view_default` | **Connections view** | `list` | `list` (List), `tree` (Tree) | How the explorer lists sources for those who haven't chosen: flat, or a tree by customer and folder. Open browsers pick it up within 30 seconds. |
| `connections_view_switchable` | **Let users switch between list and tree** | on | on, off | On: each user can switch, and the choice follows them. Off: everyone sees the default. |
| `explorer_sort_default` | **File order** | `name_asc` (Name A→Z) | `name_asc` (Name A→Z), `name_desc` (Name Z→A), `mtime_desc` (Newest first), `mtime_asc` (Oldest first), `size_desc` (Largest first) | File order in a folder, for everyone. Folders always come first. |
| `explorer_refresh_seconds` | **Refresh open folders** | `30` | `0` (off), or 5 to 3600 seconds | How often open folders are listed again, so rotated files show up. Never content, and not while the browser tab is hidden. |
| `tail_interval_seconds` | **Tail interval** | `2` | `1`, `2`, `5`, `10` seconds | How often Tail checks for new lines. Shorter is more live and asks the source more often. |

<!-- private -->
- `connections_view_default`: open browsers pick it up on their next page change.
- `explorer_refresh_seconds` lists only the files, never their content.
<!-- /private -->

#### Limits card

Saved with **Save limits**. A request over a limit is answered "busy" (HTTP 503, `Retry-After: 5`) and logged as `limits.busy`. Downloads and folder ZIPs never take the last slot of a source nor the last one overall, so listings, opens and Tail keep one (a limit of 1 keeps nothing back).

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `concurrency_global` | **Listings and downloads at once** | `32` | 1 to 256 | Listings, opens, Tail polls, downloads, folder ZIPs and archive listings at once on the server. |
| `concurrency_per_source` | **At once on one source** | `8` | 1 to 64, and not above `concurrency_global` | The same, per source. |
| `concurrency_user_transfers` | **Downloads per user** | `4` | 1 to 32 | Downloads and folder ZIPs one person may have in progress. |
| `listing_max_entries` | **Entries per listing** | `5000` | 100 to 20000 | The most entries a folder or archive listing shows; a bigger folder says so, and the search finds the rest. |
| `open_from_end_mb` | **Open from the end above** | `50` | `0` (off), or 1 to 100000 MiB | A bigger file opens at its last 1 MiB, without a copy in scratch, with **Load earlier** and **Load whole file**. `.gz` files and archive members always open whole. `0` opens every file whole (warning above 200 MB). |

<!-- private -->
- Busy answers come instead of waiting. Example: with **At once on one source** at 4, three downloads or ZIPs can run on a source and the fourth slot is kept for listings, opens and Tail polls.
- `concurrency_per_source` keeps one busy server from taking every slot. A bigger folder shows the first entries. `open_from_end_mb` compares the size as listed and reads the end through Tail.
<!-- /private -->

### Settings → Monitoring

#### Monitoring card

No stored setting: **Generate token** (or **Regenerate token**) creates the bearer token for `/monitoring/health` and `/metrics`, shown once; regenerating invalidates the previous one. See [monitoring.md](monitoring.md#generating-a-monitoring-token).

### Settings → Source defaults

#### Sources card

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `source_check_minutes` | **Check sources in the background** | `10` | `0` (off), or up to 1440 minutes | How often each source is checked, so the explorer shows which are down. Push-agent sources show their live connection. After three failures in a row a source backs off, up to 30 minutes. |
| `name_index_enabled` | **Index file names** | on | on, off | The file-name index: names, sizes and times of rule-visible files, never content, for the search across sources and live alerts. Off stops the listings; what was indexed stays until a source changes. While off, the search across sources finds nothing and **Index now** is refused. Each source can opt out. |
| `name_index_minutes` | **List each source's files every** | `15` | 5 to 1440 minutes | A source is listed again once its index is older than this. |
| `credential_max_age_days` | **Warn when a credential is older than** | `90` | `0` (off), or up to 3650 days | **Settings → Sources** marks sources whose credential is older. |
| `source_max_roots` | **Folders per source** | `20` | 1 to 100 | Folders one source may read; `1` turns several off. Sources with more keep them but can't add more. |

<!-- private -->
- `source_check_minutes`: one connection per source. `name_index_enabled`: PerchTail lists every source's rule-visible files in the background. `name_index_minutes`: a few sources at a time.
<!-- /private -->

### Settings → Alerts

#### Alerts card

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `alerts_enabled` | **Allow alerts** | off on a new install; on for an install upgraded from 0.7.1 or earlier | on, off | Whether alerts run at all. Off, the **Alerts** menu and page are gone, no file is read and no webhook is called; existing alerts are kept but paused, can still be listed and deleted through the API, and creating, changing or testing one is refused (HTTP 409, `alerts_disabled`, audited as `access.denied`). Turning it off drops the pending webhook calls (their number goes in the `system_settings.update` entry as `dropped_deliveries`) and asks for confirmation; turning it on again starts each alert at the current end of its files, so nothing written meanwhile fires. Only a super admin can change it (`access.denied`, reason `alerts_enabled_changed`, for anyone else). While off, the other settings of this card are hidden. |
| `alerts_interval_seconds` | **Check alerts every** | `60` | 15 to 3600 seconds | How often the lines appended to watched files are read. |

### Settings → Backups and updates

#### Updates card

Super admins only. What it shows: [upgrade.md](upgrade.md#the-updates-card).

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `update_check_enabled` | The switch next to **Updates** | on | on, off | Whether PerchTail asks GitHub once a day for the latest release. `UPDATE_CHECK=false` overrides it. |

#### Backups card

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `backup_interval_hours` | **Back up every** | `24` on a new install; an install upgraded from before 0.7.0 keeps its value (`0`, off, unless it was set) | `0` (off), or 1 to 168 hours | Makes a `scheduled` encrypted backup in `BACKUP_DIR` once this long has passed since the last scheduled backup (manual and pre-upgrade backups don't count); after a failure it retries after an hour, or the interval if shorter, and a restart retries at once. The card lists the backups on the server. |

<!-- private -->
- The list is **Backups on the server**.
<!-- /private -->

### Settings → Audit log

On the **Settings → Audit log** page, below the viewer, for whoever manages system settings; they stay there while the viewer is off.

#### Audit log card

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `audit_view_enabled` | **Audit log** | on | on, off | Shows the audit log page to the roles allowed to see it. Off hides it from everyone but those who manage system settings, and its API answers 404 except to a super admin; events are still recorded. |
| `audit_folder_listings` | **Audit folder listings** | on | on, off | Records every folder listed below a source's root (`source.browse`). Turning it on needs `manage_system_settings`; only a super admin can turn it off. |
| `audit_retention_days` | **Audit log retention** | `365` | `0` (keep forever), or at least 90 days | Older entries are purged (see `AUDIT_PURGE_INTERVAL_SECONDS`), each purge recorded as `audit.purge`. Only a super admin can shorten it. See [audit-events.md](audit-events.md). |

<!-- private -->
- `audit_view_enabled` off: those who manage system settings keep the page with its settings, so it can be turned on again.
- `audit_folder_listings`: without it, the sources opened and the files opened or downloaded are still recorded.
<!-- /private -->

### Settings → Sign-in security

#### Two-factor authentication card

Local accounts of super admins and of roles with any global capability must always use TOTP; SSO accounts never (their second factor is the identity provider's). An account that must use it and hasn't can sign in only to set it up (`user.mfa_required` in the audit log).

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `require_mfa_local_accounts` | **Require MFA for local accounts** | on for a new install; off on any install that already had users when it was upgraded, until a super admin turns it on | on, off | Extends the requirement to every local account, at once: anyone covered without MFA must set it up on their next request. Only a super admin can change it. |

#### Sessions card

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `session_idle_minutes` | **End unused sessions after** | `60` | `0` (no limit), or 5 to 720 minutes | A session unused this long ends; `SESSION_TTL_HOURS` still ends every session at the latest. Any authenticated request counts as use, a running Tail included, but not what the web interface asks on its own, so a browser left open on the Explorer still signs out. Only a super admin can lengthen or turn it off; whoever manages system settings can shorten it. A session ends up to a minute after this. |

<!-- private -->
- What the web interface asks on its own: the Explorer's source list and status, refreshing open folders, the progress of a file being opened. The last use is recorded at most once a minute, so a session ends between this many minutes and one more after it was last used.
<!-- /private -->

A super admin also has **End every other session**, which signs out every account on every device except their own session (audited as `session.revoke`, `reason` `admin_all`).

#### Temporary access

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `temporary_access_enabled` | **Allow temporary access** | off | on, off | Whether administrators can give temporary access ([admin-guide.md](admin-guide.md#temporary-access)). Off on every install, new or upgraded. While off, giving it is refused (HTTP 409, `temporary_access_disabled`, audited as `access.denied`); the active list and **Revoke** still work. Turning it off can revoke running temporary access at once (see below); the rest runs to its end. Only a super admin can change it (`access.denied`, reason `temporary_access_changed`, for anyone else). |
| `temporary_access_max_hours` | **Longest temporary access** | `168` | 1 to 2160 hours | How far ahead a temporary access may end. Lowering it doesn't shorten what was given. Whoever manages system settings can change it. |

Turning **Allow temporary access** off while temporary access is running opens **Turn off temporary access**, listing each one (who, the customer, folder or source, the capabilities, when it ends in the browser's time zone, the reason), all ticked. **Select all** and **Select none** tick or clear every box; **Turn off** revokes the ticked ones (each audited as `access.revoked`, reason `feature_disabled`), and **Cancel** leaves the setting on. With nothing running, the switch turns it off at once.

<!-- private -->
- The request turning it off takes the active temporary grants to revoke (`revoke_temporary_grant_ids`: all, some or none; none when left out), revoked in the same transaction as the change. An id that isn't an active temporary grant (unknown, or already ended) is skipped. The ones not picked keep giving access until they end and can still be revoked. The list is refused (HTTP 422) in any request that doesn't turn the setting off. Turning it on changes nothing else. **Turn off** sends the ticked ones as `revoke_temporary_grant_ids`.
<!-- /private -->

While **Require MFA for local accounts** is off, **Settings → Sign-in security** shows "Two-factor authentication isn't required of every local account." at the top.

#### Password recovery card

Lets local users reset a forgotten password through an emailed link ([user-guide.md](user-guide.md#forgotten-password), [admin-guide.md](admin-guide.md#password-recovery)). Off by default; it can be turned on only while email is on under **Settings → Email** and `PUBLIC_BASE_URL` starts with `https://` (the card says why otherwise). Not for super admins, roles with any global capability, SSO accounts or accounts without an email. Only a super admin changes these settings.

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `password_reset_enabled` | **Password recovery by email** | off | on, off | Shows **Forgot password?** on the sign-in page and sends reset links. Stops working, without changing the setting, while email is off or `PUBLIC_BASE_URL` isn't https. |
| `password_reset_minutes` | **Links work for** | `30` | 5 to 60 minutes | How long a reset link works. |

<!-- private -->
- Email "set up and on"; the switch is unavailable otherwise. `password_reset_enabled` also stops while email is removed.
<!-- /private -->

#### Password policy card

Applies to local accounts whenever a password is set (own change, first sign-in, email reset, temporary passwords from an admin); existing passwords are checked at their next change. Saved with **Save policy**.

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `password_min_length` | **Minimum length** | `12` | 8 to 1024, and not above the maximum | The shortest password accepted. |
| `password_max_length` | **Maximum length** | `128` | 64 to 1024 | The longest accepted. A longer one is refused with "Use at most N characters." before it is hashed or checked, wherever a password is entered. |
| `password_required_classes` | **Character classes required** | `0` (off) | `0` (off) to `4` (all 4) | How many of lowercase, uppercase, digit and symbol a password must contain. |
| `password_history` | **Don't reuse the last N passwords (0 = off)** | `0` | 0 to 24 | Refuses the current password and the ones before it, N in all. Lowering it deletes hashes no longer needed at once. |
| `password_max_age_days` | **Expire after N days (0 = never)** | `0` | 0 to 3650 | After this many days, a password must be changed. |
| `password_reject_simple` | **Reject passwords that are too simple (repeats, sequences, keyboard runs, the username)** | on | on, off | Refuses repeats, sequences, keyboard runs, too few different characters, the username or email with small changes, and common or leaked passwords from a list shipped with PerchTail (entries of 8 characters or more, no network request), also with digits or symbols added at either end (`Password1234!`). |
| `password_reject_personal` | **Reject passwords containing the username, email or name** | on | on, off | Refuses passwords containing the user's username, email or name. |

<!-- private -->
- `password_max_length` is checked when signing in, changing a password, confirming one's password for a sensitive action and resetting it from an email link.
- The shipped list is the 8-character-or-longer entries of SecLists' 100,000 most common passwords, compared without case.
<!-- /private -->

#### Words passwords can't contain card

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `password_context_words` | **Words passwords can't contain** | none | up to 50 words of 3 to 64 characters, one per line | A new password containing one of them, in any case, is refused wherever the policy applies (your organization's name, for example). A password containing "perchtail" is always refused. |

## Settings → Redaction

On **Settings → Redaction**, super admins only (anyone else, `manage_system_settings` included, is refused). Rules, and what each source turns off or adds, are set there and in each source's editor: [redaction.md](redaction.md). Redaction applies to the viewer, Tail, downloads and alerts: an alert's query runs on redacted lines, so a replaced value can't match, and only redacted lines reach its webhook.

On a push-agent source, an agent of this version redacts on its own host with the same rules, so the original content never reaches PerchTail. If it can't run a custom rule, the request fails with the rule's name. While downloads are redacted, an archive inside an archive can't be downloaded from an agent (its files still open one by one). An agent older than 0.7 has its content requests refused until it is upgraded ([agent-service.md](agent-service.md#what-the-agent-tells-the-server)).

A redacted download carries `X-PerchTail-Redacted: 1`. A single file, a `.gz` (downloaded decompressed) or an archive member is redacted whole; UTF-16 stays UTF-16. A whole `.zip` or `.tar.gz` is rebuilt in the same format without the members the rules hide, every file redacted. A folder ZIP holds every file redacted and starts at once. What can't be redacted is left out and listed with the reason in `REDACTION-SKIPPED.txt`: encrypted zip members, symbolic links in a `.zip`, members compressed with a method PerchTail can't read (such as Deflate64), archives inside an archive, UTF-32 files, files in a compression format PerchTail doesn't decompress, files over `MAX_DECOMPRESSED_MB` decompressed, and unreadable compressed files. A single UTF-32 file, an unreadable archive or an unreadable `.gz` member is refused instead. `MAX_FETCH_MB` counts bytes fetched, not the redacted size.

While redaction applies, content in a compression format PerchTail doesn't decompress (bzip2, xz, zstd, 7z, rar, and gzip or zip in a file not named `.gz`, `.zip`, `.tar.gz` or `.tgz`, such as a gzipped `app.log.1`) isn't shown or sent: opening, following or downloading it answers 409 `redaction_unsupported_format`, audited (`file.open_denied` or `file.download_denied`, `"reason": "redaction_unsupported_format"`). The format is told by the content's first bytes, not the name, also inside `.gz` files and archive members; in an archive or folder ZIP it goes to `REDACTION-SKIPPED.txt`. With redaction off, nothing of this changes.

Encoding is decided by the first bytes and checked again on every line. From a line that looks UTF-16, content is redacted as possibly UTF-16 (more, never less). From a line that looks UTF-32, the rest is refused: the viewer, Tail and a single download show `[redacted: unsupported encoding]` in its place, audited with where it started (`redaction_refused`, `redaction_refused_offset`, or `file.download_redaction_skipped`); in an archive or folder ZIP the file goes to `REDACTION-SKIPPED.txt`, and a `.gz` member downloaded alone is refused (409, `redaction_unsupported_encoding`). Values inside compressed data embedded in a plain text file aren't found.

<!-- private -->
- Alerts: calls queued before redaction was turned on are redacted as they are sent.
- Agent: the file, the archive member or the decompressed `.gz` file is read and redacted there, an archive is listed and its members read there, and the server only rebuilds the archive or the ZIP from what arrived redacted. The server only uses an answer that says it was redacted with the rules it sent. A failing custom rule doesn't fall back to the server. An agent older than 0.7 can't redact on its host, and the server reads none of its files anyway, because it doesn't say where links lead (`links/1`).
- Downloads: redacted as sent, last line included. An archive inside an archive downloaded as a member is rebuilt too. Hidden members are left out without a trace; a `.gz` inside is decompressed, redacted and compressed again under the same name; folders, a `.tar.gz` file's links and devices aren't kept. A folder ZIP treats its `.gz` files and archives the same way, each fetched and redacted (an archive rebuilt) only when its turn comes, which is why it starts at once. Applies also to the content of a `.gz` file. A `.gz` file inside an archive opens in the viewer decompressed and redacted, like a `.gz` file, within `MAX_DECOMPRESSED_MB`; one that can't be read is refused.
- Encodings: the first bytes say plain text, UTF-16, or text that may be UTF-16; content can change encoding part way. A line of plain text looks UTF-16 with four characters in a row with a NUL byte each; a line of a UTF-16 file with plain ASCII text in it also switches. From there to the end of what is read, content is redacted as bytes and as both UTF-16 readings, and shown as bytes. UTF-32: what came before it is shown; `redaction_refused` and `redaction_refused_offset` are in `file.open` and `file.follow`, a `file.download_redaction_skipped` entry for a download. An alert doesn't read past the file's last read until it changes, as for a UTF-32 file. Each Tail poll and alert pass checks the lines it reads again. Binary content can look UTF-16 or UTF-32 to these checks: it is then redacted more, or refused, never sent less redacted. Content compressed part way through a plain text file (a gzip or xz stream after text lines) is redacted as bytes.
<!-- /private -->

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `redaction_enabled` | **Redact file content** | off | on, off | Redacts file content with the enabled rules, for everyone, super admins included. On with no enabled rule changes nothing. |
| `redaction_downloads` | **Redact downloads too** | on | on, off | While redaction is on, whether downloads (files, folder ZIPs, archives and members) are redacted too. Off: original content; the viewer, Tail and alerts stay redacted. |
| `redaction_download_suffix` | **Say so in the file name** | on | on, off | Whether a redacted download's name says so (`app.redacted.log`). Only while downloads are redacted. |

## Settings → Agents

**Settings → Agents** lists every push agent with its version and upgrades them from the portal ([upgrade.md](upgrade.md#from-the-portal)). It is shown to users with `create_source`; the settings at its top can be changed only by those who manage system settings, saved with **Save**, and audited as `system_settings.update`. Each agent can also have its own policy in its row: **Follow the system** (the default), **Off**, **Manual** or **Automatic**. In the audit entries, the window's start is recorded as `agent_upgrade_window_start` in `HH:MM` and its days as a list of numbers (0 for Monday to 6 for Sunday).

| Key | On screen | Default | Accepted values | Effect |
|---|---|---|---|---|
| `agent_upgrade_policy` | **Remote upgrades** | `off` (Off) | `off` (Off), `manual` (Manual), `automatic` (Automatic) | Off: no upgrades from the portal. Manual: users who can manage an agent's source upgrade it (**Upgrade**, **Upgrade all outdated agents**). Automatic: the server also upgrades connected outdated agents inside the window. |
| `agent_upgrade_window_days` | **Automatic window**, the day boxes (Mon to Sun) | `127` (every day) | At least one day; stored as a bit per day, Monday first | The days the window opens. |
| `agent_upgrade_window_start_minutes` | **Start** | `120` (02:00) | 00:00 to 23:59; stored as minutes after midnight | When the window opens, in the server's time zone (`TZ`). It may run past midnight. |
| `agent_upgrade_window_hours` | **for … hours** | `4` | 1 to 24 | How long the window stays open. |
| `agent_upgrade_failure_limit` | **Failure limit** | `3` | 1 to 10 | After this many failed, refused or timed-out upgrades in a row, automatic upgrades skip the agent until someone clicks **Resume**. A manual **Upgrade** still works. |
| `agent_upgrade_concurrency` | **At once** | `5` | 1 to 50 | How many agents the schedule upgrades at once. |

<!-- private -->
Two more rows of the `system_setting` table aren't settings: `agent_upgrade_last_window` keeps the bounds of the last automatic window for the page's summary, and `agent_remote_upgrade_enabled`, the on/off switch from before the policy existed, is read as **Manual** when it is on and no policy was saved, and is removed when the policy is next saved.
<!-- /private -->

Other settings pages hold configuration that isn't a system setting: **Settings → Single sign-on** ([sso-setup.md](sso-setup.md)), **Settings → Email** (the SMTP server, super admins only, [admin-guide.md](admin-guide.md#email)), **Settings → Severity indicators** and **Settings → Import / export** ([bulk-import.md](bulk-import.md)).
