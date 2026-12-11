# Frontend build stage — produces the static SPA bundle only; this stage's
# node toolchain never ships in the final image. The bundle is the same on
# every architecture, so it is built on the builder's own platform rather
# than under emulation in multi-arch release builds.
FROM --platform=$BUILDPLATFORM node:22-slim@sha256:e9f565d32859f0cbfb52125eafe8be39390f24dac302dc3cdf566e8ba3ab21ee AS frontend-build

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Backend + runtime stage
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

WORKDIR /app/backend

# python:3.12-slim's own OS packages lag behind Debian's security patches
# between upstream rebuilds (see issue #87) — pull current packages from the
# live Debian security mirror at build time instead of trusting whatever the
# base image tag happened to bake in.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

# The app runs as this unprivileged user, never as root -- see
# docker-entrypoint.sh for how /data ownership is handed over on startup.
RUN groupadd --system --gid 10001 perchtail \
    && useradd --system --uid 10001 --gid perchtail --home-dir /app --no-create-home \
        --shell /usr/sbin/nologin perchtail \
    && mkdir -p /data && chown perchtail:perchtail /data

# No setuid or setgid programs (su, passwd, mount...): nothing in the image
# needs them, and the entrypoint drops root with setpriv, which needs neither.
# Without them, a flaw in one of those programs or in what they load (glibc)
# can't give the app's user more rights, even where no-new-privileges isn't set.
RUN find / -xdev -type f -perm /6000 -exec chmod a-s {} +

COPY backend/requirements.txt .
# Every package is pinned with its hashes, so a package that changed on the
# index (or a dependency missing from the pins) fails the build instead of
# ending up in the image. pip itself is removed afterwards: nothing runs it
# once the image is built, and it would only add its own advisories.
RUN pip install --no-cache-dir --require-hashes -r requirements.txt \
    && pip uninstall --yes pip

COPY backend/app ./app
COPY backend/migrations ./migrations
COPY backend/alembic.ini .
COPY backend/docker-entrypoint.sh /app/docker-entrypoint.sh
# .gitattributes keeps it LF; this also covers a checkout made without it
# (a CRLF shebang stops the container from starting).
RUN sed -i 's/\r$//' /app/docker-entrypoint.sh && chmod +x /app/docker-entrypoint.sh

# The signed push-agent binaries of this version (#319), which agents
# upgraded from the portal download from the server (app/agent_upgrades.py).
# The release workflow puts them in agent-dist/; in any other build the
# folder only holds its .gitkeep, and agents use the GitHub release instead.
COPY agent-dist/ /app/agent-binaries/

# Sibling of backend/, matching the repo layout — app/main.py locates it via
# a path relative to itself, so this placement isn't arbitrary.
COPY --from=frontend-build /frontend/dist /app/frontend/dist

# The project's license and the licenses of third-party material it ships
# (THIRD-PARTY-NOTICES.md: the Settings sidebar icons in the bundle).
COPY LICENSE THIRD-PARTY-NOTICES.md /app/

# The operator guides, served as the in-app help (app/help.py, HELP_DOCS_DIR
# defaults to /app/docs here). .dockerignore keeps design-decisions.md and *-full.md out.
COPY docs/*.md /app/docs/
COPY docs/images/ /app/docs/images/

# Everything stateful lives under /data, the volume docker-compose.yml
# mounts, in one directory per kind of data (#172) so each can be mounted
# on its own: /data/db holds what must be backed up (database, credential
# salt, SSH known_hosts -- losing the salt makes every stored credential
# undecryptable, and losing known_hosts silently resets SSH host-key
# pinning), /data/logs and /data/scratch what can be lost. Images before
# 0.5.0 kept the database and its siblings at /data itself; the entrypoint
# moves them (app/data_layout.py). /data/backups holds the encrypted backups
# `python -m app.backup` makes (docs/backup-and-restore.md); copy them off
# the host. PERCHTAIL_INSTALL tells the Updates card under Settings ->
# System which upgrade steps to show (#215). MALLOC_ARENA_MAX=2 keeps glibc
# from giving each worker thread its own malloc arena: the server then holds
# less memory and it grows more slowly over days.
ENV DATA_DIR=/data/db \
    LOG_DIR=/data/logs \
    SCRATCH_DIR=/data/scratch \
    BACKUP_DIR=/data/backups \
    AGENT_BINARIES_DIR=/app/agent-binaries \
    PERCHTAIL_INSTALL=docker \
    MALLOC_ARENA_MAX=2

EXPOSE 8000

# Liveness only: /readyz (database, DATA_DIR, scheduler) is for an orchestrator's
# readiness probe, see docs/high-availability.md.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')" || exit 1

ENTRYPOINT ["/app/docker-entrypoint.sh"]
