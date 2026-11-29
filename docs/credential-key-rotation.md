# Rotating CREDENTIAL_ENCRYPTION_KEY

`CREDENTIAL_ENCRYPTION_KEY` (see [`.env.example`](../.env.example)) protects everything PerchTail encrypts at rest. Rotate it after a suspected exposure, when it is reported weak (`startup.weak_credential_encryption_key`), or as routine. One transaction re-encrypts source credentials, SSO provider settings (client secrets included), users' MFA secrets, the SMTP password and alert webhook URLs, and re-signs every audit log row under the new key.

<!-- private -->
Weak key: PerchTail refuses to start; with `CREDENTIAL_KEY_REFUSE_WEAK=false` it starts and warns at the top of the system settings pages, for example **Settings → Explorer and limits**. Rotation keeps access to what is already encrypted under the old key. Columns: `Source.credential_ref` (SSH/SMB/WinRM), `SSOProviderConfig.config`, `User.mfa_secret_encrypted` (so MFA keeps working), `SmtpSettings.password_encrypted` (**Settings → Email**), `Alert.webhook_url_encrypted` (so alerts keep reaching their receivers); the audit chain's HMAC key is derived from the same secret.
<!-- /private -->

The audit chain is verified under the old key first; if it doesn't verify, nothing is written: resolve the audit log's integrity banner first. Success adds a `credential_key.rotate` audit entry with the counts.

<!-- private -->
"Doesn't verify": a row was changed or removed. Re-signing a broken chain would vouch for whatever broke it.
<!-- /private -->

Changing the value in `.env` and restarting does **not** work: encrypted rows still need the *old* key.

<!-- private -->
The app only derives the *new* key (`app/crypto.py`); everything has to be re-encrypted first.
<!-- /private -->

## Before you start

- **Make a backup** while PerchTail still runs, and `verify` it ([backup-and-restore.md](backup-and-restore.md)): `docker compose exec -u perchtail perchtail python -m app.backup create`.
- **Stop PerchTail.** The rotation refuses to run while PerchTail runs on the same `DATA_DIR`.

<!-- private -->
A running PerchTail keeps the key it started with, so anything it encrypted during the rotation would end up under the old key after the rotation moved past it. The command takes the same lock on `DATA_DIR` as PerchTail.
<!-- /private -->

## Running it

Run it as PerchTail's user (root is refused), with PerchTail's environment and the *current* `CREDENTIAL_ENCRYPTION_KEY`. The new key comes from `NEW_CREDENTIAL_ENCRYPTION_KEY` or a prompt, never a command-line option.

<!-- private -->
Why not an option: it would land in shell history and `ps` output. The current key is what everything is decrypted with.
<!-- /private -->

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

<!-- private -->
`--entrypoint python` keeps the container from starting PerchTail itself; `docker compose run` reads the same `.env`.
<!-- /private -->

Install from source ([install-from-source.md](install-from-source.md)):

```bash
sudo systemctl stop perchtail
sudo systemd-run --pty --wait --uid=perchtail --gid=perchtail \
  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \
  /opt/perchtail-venv/bin/python -m app.rotate_credential_key --dry-run
# then the same command without --dry-run; both prompt for the new key
```

If a row fails to decrypt (wrong old key, or already rotated), nothing is written and the error names the row.

<!-- private -->
Every row is decrypted under the old key and re-encrypted under the new one inside that single transaction.
<!-- /private -->

## After it succeeds

Set `CREDENTIAL_ENCRYPTION_KEY` to the new value (`.env`, or `/etc/perchtail/perchtail.env` from source) and start PerchTail. The old key no longer works.

<!-- private -->
By design: the database now only decrypts correctly under the new key.
<!-- /private -->

**Alerts read their files again from the top**, so lines that matched before can be sent to the webhooks again.

<!-- private -->
Alerts recognise the start of each watched file by a keyed hash whose key is also derived from `CREDENTIAL_ENCRYPTION_KEY`; the rotation doesn't carry those hashes over, so at their first pass after the restart every watched file looks rewritten and is read from its beginning.
<!-- /private -->

**Older backups still need the old key** (and their files are encrypted with it unless `BACKUP_ENCRYPTION_KEY` is set): keep it, dated, as long as those backups, and make a new backup now ([backup-and-restore.md](backup-and-restore.md#the-key)).

<!-- private -->
The credentials inside backups made before the rotation are encrypted under the old key. Label the kept key with the date it was retired; the new backup makes the latest one use the new key.
<!-- /private -->

## Generating a new key

As in the README's Quick start:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```
