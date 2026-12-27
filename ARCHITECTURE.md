# PerchTail architecture

A short brief for contributors. Operator documentation lives in [README.md](README.md) and [docs/](docs/); the security design is in [docs/security-model.md](docs/security-model.md).

## What PerchTail is

PerchTail is a self-hosted web app for browsing, opening and downloading log files live from many Linux and Windows servers. An admin configures sources (a host and how to reach it) and rules (which files and folders are visible); users browse a source's tree, open files in the viewer, follow them as they grow and download them. Access is controlled by roles, groups and grants scoped to customers, folders and sources.

PerchTail only reads from sources: it never writes, deletes or changes anything on them. It never keeps file content either. Every open or download fetches the file fresh from the source into a temporary scratch area that is cleaned up afterwards; the database holds configuration, users, encrypted secrets and the audit log, never what the files contain.

## Stack

- Backend: Python 3.13, FastAPI, SQLModel and SQLAlchemy, Alembic, with SQLite (the default) or PostgreSQL 18.
- Frontend: Svelte 5, TypeScript, Vite and CodeMirror 6.
- Push agent and updater: Go.
- Packaging: a Docker image, Docker Compose files and two Helm charts (PerchTail and the updater).

## Components

- **Backend** (`backend/app/`): the FastAPI app that serves the HTTP API, the built frontend, authentication and access control, the audit log and the in-app help.
- **Frontend** (`frontend/src/`): the single-page web interface (explorer, viewer, settings), served by the backend as static files.
- **Push agent** (`agent/`): the first choice for reaching a host. A small Go program that runs on the host, dials out to PerchTail over a WebSocket and answers its read commands, so the host needs no inbound port and PerchTail stores no login for it.
- **Connectors** (`backend/app/collectors/`): how the backend reaches a host directly when there is no agent (SSH/SFTP, SMB, WinRM, local files), each read-only and each path checked against the source's folders and rules.
- **Updater** (`updater/`): optional and installed apart, with `docker-compose.updater.yml` or the chart `charts/perchtail-updater`. When a super admin asks, it verifies the new release and replaces PerchTail's version ([docs/updater.md](docs/updater.md)).
- **Scheduler** (`backend/app/scheduler.py`, `backend/app/jobs.py`): background jobs inside the backend process, such as reachability checks, the file-name index, alerts, backups, scratch cleanup and audit retention.

## Repository structure

```
.github/      CI and release workflows
agent/        Go push agent (README.md: configuration and service setup)
backend/      FastAPI app and Alembic migrations
charts/       Helm charts for Kubernetes: PerchTail and the updater
docs/         operator guides, also shown as the in-app help
frontend/     Svelte web interface
updater/      Go updater for the one-click upgrade
Dockerfile, docker-compose.yml, docker-compose.postgres.yml, docker-compose.updater.yml, .env.example
README.md, CHANGELOG.md, ROADMAP.md, CONTRIBUTING.md, SECURITY.md, LICENSE
```

## How to check a change

Backend, from the repository root:

```bash
ruff check backend
black --check backend
```

Frontend, from `frontend/`:

```bash
npm ci
npx svelte-check --tsconfig ./tsconfig.app.json
npm run build
```

Push agent, from `agent/`:

```bash
go vet ./...
gofmt -l .
go build .
```

The test suites run before every release. [CONTRIBUTING.md](CONTRIBUTING.md) has the setup each of these needs.

## Conventions

- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/), with a scope where it helps (`feat(rbac): ...`, `fix: ...`, `docs: ...`).
- Anything a user or operator would notice gets an entry under `[Unreleased]` in [CHANGELOG.md](CHANGELOG.md).
- Markdown: one paragraph or list item per line, no hard wraps.
- A change to the database models needs an Alembic migration.
- A new endpoint requires authentication.
