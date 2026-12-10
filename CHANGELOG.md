# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.0.0] - 2026-12-11

The first stable release of PerchTail. It browses, opens, follows and downloads log files live from Linux and Windows servers, through a push agent or over SSH/SFTP and SMB, without keeping their content, with access scoped by environment, folder and source and redaction on the server or on the agent's host. What it does is in the [README](README.md) and the [guides](docs/).

### Upgrading
To upgrade an existing installation, make a backup first and read [Upgrading to 1.0.0](docs/upgrade.md#upgrading-to-100): among others, sessions unused for an hour end, everyone signs in again once, a weak `CREDENTIAL_ENCRYPTION_KEY` stops PerchTail from starting, and alert webhooks need `https://` when created or changed. Upgrade the push agents after the server.

## Before 1.0

The versions before 1.0.0 were development versions, and their notes are not reproduced here. To upgrade from one, see [Upgrading to 1.0.0](docs/upgrade.md#upgrading-to-100).
