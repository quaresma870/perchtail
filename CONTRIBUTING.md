# Contributing to PerchTail

Thanks for considering it. Contributions of any size help: a typo fix, a bug report, a test, a connector.

**Reporting.** Open an issue for a bug or a feature request, with the PerchTail version, how it is installed and what you saw. Never report a vulnerability in a public issue or pull request: follow [SECURITY.md](SECURITY.md).

## License and CLA

PerchTail is licensed under the [AGPL-3.0](LICENSE). Before a contribution can be accepted, its author signs the [Contributor License Agreement](CLA.md), once: it lets the maintainer distribute your contribution under the project's license and under other terms, while you keep the copyright in it. Say so in the pull request if your employer has rights in what you write.

## Before you start

For anything beyond a small fix, please open an issue or discussion first. This project touches production credentials and RBAC, so design changes in those areas need a conversation before a PR, not after.

[ARCHITECTURE.md](ARCHITECTURE.md) is a short architecture brief: what PerchTail is, its components, the repository layout, how to check a change and the conventions. Read it before a larger change. If your change makes a statement in it untrue, update it in the same pull request.

## Development setup

You need Python 3.12 (backend), Node.js 22 (frontend) and Go (push agent). Before opening a pull request, run `ruff check backend` and `black --check backend` from the repository root, `npx svelte-check --tsconfig ./tsconfig.app.json` and `npm run build` from `frontend/`, and `go vet ./...` and `gofmt -l .` from `agent/`.

## Conventions

- Type hints everywhere; Pydantic models for API request and response bodies; `ruff` and `black` before a PR.
- A new endpoint needs authentication; one that must be public is listed in `PUBLIC_OPERATIONS`, with a comment saying why.
- A change to the database models needs an Alembic migration.
- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`), with a scope where it helps (`feat(rbac): ...`).
- Markdown: one paragraph or list item per line, no hard wraps.

## Pull requests

This repository receives a snapshot of each release; development happens elsewhere. Pull requests are still welcome here:

1. Keep a pull request focused on one change, with tests for anything that changes behaviour.
2. Describe what changed and why, and link the issue if there is one.
3. Add an entry under `[Unreleased]` in [CHANGELOG.md](CHANGELOG.md) for anything a user or operator would notice, following the sections already there (`Upgrading`, `Added`, and so on).
4. If the change is accepted and the CLA is signed, the maintainer brings the change into the development tree, and it reaches this repository with the next release.

Contributions are reviewed on GitHub, and accepted ones go into the next release.

## Security-sensitive areas

Changes touching credential storage, RBAC/grant resolution, or auth providers get extra scrutiny by design. See [SECURITY.md](SECURITY.md) for what's in scope and how to report a vulnerability privately rather than via a public PR or issue.

## Code of conduct

This project follows the [Code of Conduct](CODE_OF_CONDUCT.md). Participation means agreeing to keep discussion respectful and on-topic.
