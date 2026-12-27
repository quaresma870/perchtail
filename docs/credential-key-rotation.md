# Rotating CREDENTIAL_ENCRYPTION_KEY

`CREDENTIAL_ENCRYPTION_KEY` (see [`.env.example`](../.env.example)) protects everything PerchTail encrypts at rest. Rotate it after a suspected exposure, when it is reported weak (`startup.weak_credential_encryption_key`), or as routine. One transaction re-encrypts source credentials, SSO provider settings (client secrets included), users' MFA secrets, the SMTP password and the notification channels' configuration (webhook and Slack URLs, email recipients), and re-signs every audit log row under the new key.

The audit chain is verified under the old key first; if it doesn't verify, nothing is written: resolve the audit log's integrity banner first. Success adds a `credential_key.rotate` audit entry with the counts.

Changing the value in `.env` and restarting does **not** work: encrypted rows still need the *old* key.

## Before you start

- **Make a backup** while PerchTail still runs, and `verify` it ([backup-and-restore.md](backup-and-restore.md)): `docker compose exec -u perchtail perchtail python -m app.backup create`.
- **Stop PerchTail.** The rotation refuses to run while PerchTail runs on the same `DATA_DIR`.

## Running it

Run it as PerchTail's user (root is refused), with PerchTail's environment and the *current* `CREDENTIAL_ENCRYPTION_KEY`. The new key comes from `NEW_CREDENTIAL_ENCRYPTION_KEY` or a prompt, never a command-line option.

Docker, in the folder with `docker-compose.yml`:

```bash
docker compose stop perchtail

# Preview only: decrypts everything under the current key and reports what
# would be rotated, writes nothing.
docker compose run --rm --no-deps -u perchtail --entrypoint python perchtail \
  -m app.rotate_credential_key --dry-run

# The real rotation. Both commands prompt for the new key.
docker compose run --rm --no-deps -u perchtail --entrypoint python perchtail \
  -m app.rotate_credential_key
```

Install from source ([install-from-source.md](install-from-source.md)):

```bash
sudo systemctl stop perchtail
sudo systemd-run --pty --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.rotate_credential_key --dry-run
# then the same command without --dry-run; both prompt for the new key
```

If a row fails to decrypt (wrong old key, or already rotated), nothing is written and the error names the row.

## After it succeeds

Set `CREDENTIAL_ENCRYPTION_KEY` to the new value (`.env`, or `/etc/perchtail/perchtail.env` from source) and start PerchTail. The old key no longer works.

**Alerts read their files again from the top**, so lines that matched before can be sent to their channels again.

**Older backups still need the old key** (and their files are encrypted with it unless `BACKUP_ENCRYPTION_KEY` is set): keep it, dated, as long as those backups, and make a new backup now ([backup-and-restore.md](backup-and-restore.md#the-key)).

## Generating a new key

As in the README's Quick start:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```
