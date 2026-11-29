# Installing from source (without Docker)

Docker is the supported way to run PerchTail (README, Quick start). This guide runs it directly on a Linux host (tested on Ubuntu 24.04), with the same pinned packages and frontend as the image.

<!-- private -->
For example on a VM where you'd rather not run Docker. Run it as an ordinary admin account with `sudo`. Commands without `sudo` run as that account; only installing and the service itself need root.
<!-- /private -->

## 1. Prerequisites

```bash
sudo apt update
sudo apt install -y git python3.12 python3.12-venv curl xz-utils rsync
```

Node.js 22 builds the frontend. Take the official build and check its checksum (or use NodeSource's `nodejs` 22 package):

```bash
cd ~
NODE_DIST=https://nodejs.org/dist/latest-v22.x
curl -fsSLO "$NODE_DIST/SHASUMS256.txt"
NODE_TARBALL=$(grep -o 'node-v22[^ ]*-linux-x64.tar.xz' SHASUMS256.txt)   # linux-arm64 on ARM
curl -fsSLO "$NODE_DIST/$NODE_TARBALL"
grep " $NODE_TARBALL\$" SHASUMS256.txt | sha256sum -c -      # must print "OK"
tar -xJf "$NODE_TARBALL"
export PATH="$HOME/${NODE_TARBALL%.tar.xz}/bin:$PATH"
node --version                                                # v22.x
```

<!-- private -->
Node.js is needed only to build the frontend. Ubuntu's own package is older (18.x), hence the official build from nodejs.org checked against the published checksums. NodeSource is for those who prefer apt.
<!-- /private -->

## 2. Build, as your own user

Use the latest full release from the [Releases page](https://github.com/quaresma870/perchtail/releases).

```bash
PERCHTAIL_TAG=vX.Y.Z          # the latest release tag, from the Releases page
git clone https://github.com/quaresma870/perchtail.git ~/perchtail-build
cd ~/perchtail-build
git checkout "$PERCHTAIL_TAG"
grep APP_VERSION backend/app/version.py   # must match the tag, without the "v"

cd frontend
npm ci
npm run build                 # writes frontend/dist, which the backend serves
cd ..
```

<!-- private -->
Use a full release, not a pre-release, unless you are testing one.
<!-- /private -->

## 3. Install

```bash
sudo useradd --system --home-dir /opt/perchtail --no-create-home --shell /usr/sbin/nologin perchtail

sudo mkdir -p /opt/perchtail
sudo rsync -a --chown=root:root --delete --exclude .git --exclude frontend/node_modules ~/perchtail-build/ /opt/perchtail/

sudo python3.12 -m venv /opt/perchtail-venv
sudo /opt/perchtail-venv/bin/pip install --require-hashes -r /opt/perchtail/backend/requirements.txt
```

Code and venv belong to root, so the service can't change them:

```bash
sudo find /opt/perchtail /opt/perchtail-venv ! -user root   # must print nothing
```

<!-- private -->
The service only reads them. `--chown=root:root` matters: `rsync -a` would otherwise keep the build account as the owner, and that account could then change the code the service runs. `backend/requirements.txt` pins every package to the same versions the Docker image installs, each with its hashes: with `--require-hashes`, pip refuses a package that doesn't match what was pinned. The version ranges they're generated from are in `backend/requirements.in`.
<!-- /private -->

## 4. Where state lives

Use absolute paths on a server (the defaults under `./data` are relative to the start directory):

| Setting | Path | Contents |
|---|---|---|
| `DATA_DIR` | `/var/lib/perchtail/db` | database, credential salt, SSH `known_hosts` (back this up) |
| `LOG_DIR` | `/var/log/perchtail` | the app's own logs, rotated by size and day |
| `SCRATCH_DIR` | `/var/lib/perchtail/scratch` | short-lived fetches, purged on close |
| `BACKUP_DIR` | `/var/lib/perchtail/backups` (the default next to `DATA_DIR`) | encrypted backups made by `python -m app.backup` |

```bash
sudo install -d -o perchtail -g perchtail -m 0700 /var/lib/perchtail /var/lib/perchtail/db /var/lib/perchtail/scratch
sudo install -d -o perchtail -g perchtail -m 0700 /var/log/perchtail
```

Keep `SCRATCH_DIR` off the `DATA_DIR` filesystem where you can, and `DATA_DIR` on a local disk (SQLite WAL fails on network shares). Scratch limits and room for folder ZIPs: [sizing.md](sizing.md#scratch-disk). PerchTail makes these directories `0700` (files in `DATA_DIR` `0600`) on every start.

<!-- private -->
The defaults are `./data/db`, `./data/logs`, `./data/scratch`, which suits development. Put them on separate filesystems where you can (at least `SCRATCH_DIR` apart from `DATA_DIR`): scratch holds every file being opened or zipped, and a full disk under it would also stop the database and the logs. PerchTail refuses a new fetch (HTTP 507) when scratch reaches `SCRATCH_MAX_GB`, or when its filesystem is down to `SCRATCH_MIN_FREE_GB` / `SCRATCH_MIN_FREE_PERCENT` free (1 GiB or 5% by default, whichever is larger), but that guard only covers scratch. A folder ZIP fetches one file at a time, each when its turn comes, and deletes it from scratch once it is in the ZIP, so it needs room for the largest file in the folder (twice that when downloads are redacted: the original and its redacted copy). On every start, PerchTail sets `DATA_DIR` so that only its own user can read it, and makes `BACKUP_DIR`, `LOG_DIR` and `SCRATCH_DIR` `0700` too.
<!-- /private -->

Back up while PerchTail runs, as the `perchtail` user with the service's environment (details: [backup-and-restore.md](backup-and-restore.md)):

```bash
sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.backup create
```

<!-- private -->
backup-and-restore.md covers scheduled backups, the keys, checking and restoring a backup, and copying backups off the host.
<!-- /private -->

## 5. Configure

Settings go in a root-only environment file that systemd loads:

```bash
sudo install -d -m 0755 /etc/perchtail
sudo install -m 0600 /opt/perchtail/.env.example /etc/perchtail/perchtail.env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # a new CREDENTIAL_ENCRYPTION_KEY
sudoedit /etc/perchtail/perchtail.env
```

At a minimum, set (the file explains the rest):

```ini
CREDENTIAL_ENCRYPTION_KEY=<the value printed above>
DATA_DIR=/var/lib/perchtail/db
LOG_DIR=/var/log/perchtail
SCRATCH_DIR=/var/lib/perchtail/scratch
PUBLIC_BASE_URL=https://perchtail.example.com
```

## 6. Run it as a service

Create `/etc/systemd/system/perchtail.service`:

```ini
[Unit]
Description=PerchTail log viewer
After=network-online.target
Wants=network-online.target

[Service]
User=perchtail
Group=perchtail
EnvironmentFile=/etc/perchtail/perchtail.env
WorkingDirectory=/opt/perchtail/backend
ExecStartPre=/opt/perchtail-venv/bin/python -m app.data_layout
ExecStartPre=/opt/perchtail-venv/bin/python -m alembic upgrade head
ExecStart=/opt/perchtail-venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
Restart=on-failure
UMask=0077
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=/var/lib/perchtail /var/log/perchtail

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now perchtail
curl -fsS http://127.0.0.1:8000/healthz
sudo cat /var/lib/perchtail/db/initial-admin-password
```

The first start creates the break-glass super admin with a generated password in `DATA_DIR/initial-admin-password` (readable only by `perchtail`, never logged). Change it at first login, which deletes the file, then set up two-factor authentication.

<!-- private -->
`initial_super_admin.seeded` in the log names the file. Super admins must set up two-factor authentication before anything else. On every start, `python -m app.data_layout` moves a layout from before 0.5.0 into `DATA_DIR` (a fresh install has nothing to move) and tightens its permissions. `alembic upgrade head` then creates or migrates the database.
<!-- /private -->

Run one uvicorn worker, as the image does ([high-availability.md](high-availability.md)), behind a TLS reverse proxy (README, "Deployment: reverse proxy (nginx) + TLS"); never expose it to the internet without authentication in front. `--no-proxy-headers` leaves client addresses to PerchTail, which trusts forwarded headers only from `TRUSTED_PROXIES` (loopback by default).

<!-- private -->
The background jobs, login throttling, the connector limits, the scratch cache and push-agent connections all live in that one process. `--no-proxy-headers` stops uvicorn from reading `X-Forwarded-For` itself: PerchTail resolves the client address on its own. Loopback covers a proxy on the same host.
<!-- /private -->

## Upgrading

Read the release's CHANGELOG entry first.

```bash
PERCHTAIL_TAG=vX.Y.Z          # the new release tag
cd ~/perchtail-build
git fetch --tags && git checkout "$PERCHTAIL_TAG"
(cd frontend && npm ci && npm run build)

sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.backup create --reason pre-upgrade
sudo systemctl stop perchtail
sudo rsync -a --chown=root:root --delete --exclude .git --exclude frontend/node_modules ~/perchtail-build/ /opt/perchtail/
sudo /opt/perchtail-venv/bin/pip install --require-hashes -r /opt/perchtail/backend/requirements.txt
sudo systemctl start perchtail          # migrates on start
```

An interrupted migration finishes on the next start ([upgrade.md](upgrade.md#database-migrations)). Before 0.7.0 there is no backup command: after stopping, copy `DATA_DIR` (and the database and salt if outside it):

```bash
sudo cp -a /var/lib/perchtail/db "/var/lib/perchtail/db.backup-$(date +%F)"
```

To roll back, install the previous tag and restore that backup with PerchTail stopped ([backup-and-restore.md](backup-and-restore.md#rolling-back-an-upgrade)). Installed with this guide before 0.5.2? Run `sudo chown -R root:root /opt/perchtail` once.

<!-- private -->
The CHANGELOG entry says when an upgrade needs anything more than this. The first command makes an encrypted `pre-upgrade` backup while the old version still runs. A migration stops part way when the host restarts or the service is killed: start the service again. Before 0.7.0, the `cp` replaces the `systemd-run` command, run after `sudo systemctl stop perchtail`, as before. To roll back: check out and install the previous tag the same way, restore, and start it again. Before 0.5.2, `/opt/perchtail` belonged to the build account.
<!-- /private -->
