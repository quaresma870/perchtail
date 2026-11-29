# Audit log events

PerchTail records who did what, when and from where in its audit log (Settings → Audit log, for super admins and roles with `view_audit_log`). This page lists every event, the fields of an entry, how long entries are kept and how their integrity is checked.

## Fields

Every entry has:

| Field | What it holds |
|---|---|
| `timestamp` | When, in UTC (`2026-11-14T10:00:00Z` in the API; the page shows the browser's time zone and names it). |
| `user_id` / `username` | Who. Empty for events no user caused (background jobs, failed sign-ins of unknown names). |
| `action` | The event, from the lists below. |
| `target_type`, `target_id` | What it was about (a source, a role, a user…), with the target's name at the time. |
| `metadata` | Details: a path, values before and after, a reason. Never a password, MFA code, token or file content. |
| `client_ip` | Where the request came from (see [Client address](#client-address)). Empty for background jobs and entries before 0.7.0. |
| `user_agent` | The request's `User-Agent`, cut to 256 characters. |
| `session_id` | A short reference to the session (16 characters of a hash of its token), never the token. |

Every entry is also written to the application log as a structured `INFO` line with the same action, user, target, address and session; refused requests are logged at `WARNING` too.

<!-- private -->
`session_id` is the first 16 characters of the SHA-256 of the session token, which is what the database holds for the session. The log line exists so an entry can be found with `grep` without querying the database.
<!-- /private -->

## Client address

The address recorded is the TCP peer, unless that peer is a trusted proxy: then it is the nearest address in `X-Forwarded-For` that isn't a trusted proxy. `X-Forwarded-For` from anyone else is ignored.

Set `TRUSTED_PROXIES` (comma-separated addresses or CIDR blocks; default loopback only, `127.0.0.0/8, ::1`) to your reverse proxy's address when it runs in another container or host, never to a range that holds clients. The monitoring allowlists (`PROBE_ALLOWED_NETWORKS`, `MONITORING_ALLOWED_NETWORKS`, see [monitoring.md](monitoring.md)) check the same address. A malformed entry stops PerchTail at startup.

<!-- private -->
`X-Forwarded-For` is read from the right; addresses further left than the first untrusted one were written by the client and are never believed.
<!-- /private -->

## Events

### Sign-in and sessions

| Action | When |
|---|---|
| `user.login` | A successful sign-in (local or SSO). |
| `user.login_failed` | A failed local sign-in; `reason`: `bad_credentials` (unknown user, wrong password, deactivated or SSO account) or `mfa_invalid_code`. Repeated identical failures within 60 seconds are folded into the next entry (`similar_events_folded`). |
| `user.locked_out` | The failure that locked an account or address out: `lock_seconds` and `scope` (`account`, `account_and_address` for an active local super admin with MFA on, locked only for that address, or `address`). See [troubleshooting.md](troubleshooting.md#too-many-failed-login-attempts-try-again-later). |
| `user.login_throttled` | A sign-in attempt while locked out. |
| `user.sso_login_failed` | An SSO sign-in that didn't end in a session; `reason`: `idp_error`, `state_cookie_mismatch`, `invalid_state`, `sso_disabled`, `secret_unreadable` (client secret can't be decrypted with the current key), `no_access_role_missing`, `issuer_mismatch`, `login_failed` or `rate_limited` (too many sign-in starts from one address); `error` has the provider's error code (`idp_error`) or the kind of failure (`login_failed`). Folded like failed logins. |
| `user.logout` | A sign-out. |
| `session.revoke` | Sessions ended early: `count` and `reason`: `user_revoked` (from the user's sessions list, `revoked_session_id`), `password_change`, `mfa_enable`, `mfa_disable` (the user's other sessions), `password_reset` (all, after an admin's or an email reset), `deactivated` (all of them, an admin deactivated the account), `admin` (all of them, **End sessions**), `admin_all` (**End every other session**, every account but the super admin's own; `target_type` `system`) or `signed_in_again` (the browser's previous session at a new sign-in, locally or through SSO; `user_id` is who signed in, `target_id` the session's user). |
| `user.sso_provision` | An account created on a first SSO sign-in. |
| `user.sso_role_synced` | An SSO sign-in that changed the role: `role_id`, the token's `groups` and `reason` (`mapping` or `no_matching_mapping`, giving the no-access role). The last active super admin is never demoted: nothing is recorded and the application log has `sso.role_sync_kept_last_super_admin`. |
| `user.change_password` | A user changed their own password. |
| `user.mfa_enable`, `user.mfa_disable`, `user.mfa_backup_codes_regenerated` | Changes to a user's own second factor; `user.mfa_enable` has `required` (whether the account had to set it up). |
| `user.mfa_required` | A sign-in by an account that must set up MFA (it can do nothing else until it does); `reason`: `admin_account` or `setting` (**Require MFA for local accounts**). |
| `user.mfa_secret_unreadable` | A TOTP code that couldn't be checked because the MFA secret can't be decrypted (key or salt changed). Refused like a wrong code; backup codes still work. |
| `user.reauth_failed` | A wrong password or code given to confirm a change to one's own account, with the `action`: `change_password`, `mfa_enroll`, `mfa_confirm`, `mfa_disable`, `mfa_regenerate_backup_codes` or `email_change`. |
| `user.profile_update`, `user.email_change` | Name or email changed (by the user, an admin or the identity provider at SSO sign-in): `display_name`, or `old_email` and `new_email`. |
| `user.email_change_notice` | The notice sent to the previous address after a user changed their email: `recipient`, `result` (`sent`, or `send_failed` with `error`). Never the message. |
| `user.password_reset_requested` | A request for a reset link ([admin-guide.md](admin-guide.md#password-recovery)); `result`: `sent`, `no_match`, `not_eligible` (`reason`: `inactive`, `sso_account`, `no_password`, `no_email` or `privileged`), `rate_limited` or `send_failed` (with `reason`). `username` when it matched, otherwise what was entered as `identifier`. All but `sent` are folded. Never the token or link. |
| `user.password_reset_completed` | A password set through a reset link, followed by `session.revoke` (`password_reset`) when the account had sessions. |
| `user.password_reset_failed` | A reset link refused when it was opened or used; `reason`: `invalid_token`, `expired`, `superseded` (password or email changed since), `not_eligible`, `policy` (new password broke the policy; the link still works) or `rate_limited`. Folded. |

<!-- private -->
`user.locked_out`: `account_and_address` is the emergency account case; `address` locks every sign-in from that address. `user.login_failed` with `bad_credentials` covers an SSO account because SSO accounts can't sign in locally. `user.mfa_secret_unreadable` applies at sign-in and when turning MFA off. `user.reauth_failed` covers a wrong current password, or a wrong authentication code when turning MFA off or confirming its setup. `user.mfa_required`: `admin_account` is a super admin or a role with a global capability. `user.email_change_notice` is only sent while email is on, and only when the user changed their own email (My profile). `user.profile_update` from an admin is Settings → Users.
<!-- /private -->

### Access to sources and files

| Action | When |
|---|---|
| `source.open` | A source's root listed in the explorer. |
| `source.browse` | A folder below the root (or in an archive) listed. On by default; only a super admin can turn off **Audit folder listings**. The explorer's periodic refresh of folders already open isn't recorded again. |
| `file.open`, `file.follow` | A file opened or followed live. A cancelled open isn't recorded. `file.follow` is written once per Tail of a file in a session, with the starting byte in `offset`, and again after 10 minutes without a poll, when the Tail is started again, or for a read from before that byte; opening at the end and each **Load earlier** are recorded this way. Redacted content adds `"redaction": "applied"` and `"redaction_at"` (`"server"` or `"agent"`); content that turned to UTF-32 part way also `"redaction_refused": "redaction_unsupported_encoding"` and `redaction_refused_offset`. |
| `file.download`, `folder.download` | A file, or a folder as a ZIP. Redacted: `"redaction": "applied"` and `"redaction_at"`; a whole archive adds `skipped_count` (the members left out because they can't be redacted, listed in `REDACTION-SKIPPED.txt`). `folder.download` is written before the ZIP starts, with the folder (`path`) and `file_count`; what the ZIP leaves out is recorded when it ends as `file.download_denied` (no redaction) or `file.download_redaction_skipped`. A push-agent file that turned to UTF-32 part way has `redaction_refused` and `redaction_refused_offset`, as `file.open`. |
| `file.download_redaction_skipped` | Written after a redacted download's `file.download` or `folder.download` entry, for what was only found while it was sent. For a folder ZIP, once it ends (however it ends), one per file or member left out: `path`, `member` (an archive member), `folder` and `reason`: `redaction_unsupported_encoding`, `redaction_unsupported_format`, `archive_unreadable`, `too_large` (over `MAX_DECOMPRESSED_MB` decompressed), `nested_archive`, or for a member `encrypted`, `link` or `unsupported_compression`. For a single file that turned to UTF-32 part way: `path` (and `member`), `"reason": "redaction_unsupported_encoding"` and `offset`. |
| `file.open_denied`, `file.download_denied` | Content refused, with `"follow": true` when it came from Tail. `reason`: `archive_hidden_members` (an archive holding files the rules hide or, with an exclude rule, whose members can't all be checked; in a folder ZIP with `path` and `folder`), `redaction_whole_archive`, `redaction_unsupported_encoding` (UTF-32), `redaction_unsupported_format` (bzip2, xz, zstd, 7z, rar, or gzip or zip not named as such), `redaction_unreadable` (an unreadable `.gz` member), `member_encrypted`, `member_unsupported_compression`, `archive_unreadable` (damaged or not really a `.zip`/`.tar.gz`, a `.gz` that can't be decompressed, or a `.zip` that changed size while read), `listing_truncated` (`truncated_folder`), `too_deep` (`folder`), `link_target_hidden` (a link leading out of the base path or to something hidden), `not_a_file` (a folder asked for as a file) or `agent_update_required`. |
| `files.search` | A file-name search: the `query`, whether it was a regex, and the number of results on the page; each page is an entry. |

<!-- private -->
`file.open`: an open the reader cancels while it is still being copied (**Cancel** in the viewer) isn't written as `file.open` because nothing of it was served. `file.follow` is written whatever byte the Tail starts from; opening a file at its end is recorded as the start of a Tail from the byte it reads from, and each **Load earlier** as a read from before it, with the byte it reads from in `offset`. With UTF-32 part way, the rest of what was read was refused and replaced by `[redacted: unsupported encoding]`; `redaction_refused_offset` is where the refused rest starts in the file. A Tail poll that meets such content is recorded even when it doesn't start a Tail, with the byte it read from in `offset`. `"redaction_at": "agent"` means a push agent redacted on its host.

`folder.download`: `file_count` is the number of files listed for the ZIP, including archives and `.gz` files that may then be left out. Each file is fetched and, for an archive or `.gz` file, checked or redacted only when its turn comes, which is why what the ZIP leaves out is recorded once it ends, in its own entries.

`file.download_redaction_skipped`: "however it ends" means complete, failed, or the client gone; entries cover what was left out up to then and listed in `REDACTION-SKIPPED.txt` (and in the application log, `archive.redaction_skipped`, for a whole file). `path` is the file or archive on the source; `member` is set when only a member of an archive was left out. `redaction_unsupported_encoding` is UTF-32 from its start or part way; `redaction_unsupported_format` is compressed in a format redaction doesn't support; `archive_unreadable` is an archive or `.gz` file that can't be read; `nested_archive` is an archive inside an archive. For a single file redacted as it was sent, the rest was replaced by `[redacted: unsupported encoding]`, `offset` is where the refused rest starts, and the entry is written however the download ends.

`file.open_denied` / `file.download_denied` details:
- `archive_hidden_members`: members can't all be checked when the archive can't be read, holds another archive, or was listed only in part, as a `.tar.gz` past 50,000 entries. For an archive a folder ZIP left out for this, it is written once the ZIP ends however it ends.
- `redaction_whole_archive`: a whole archive in the viewer, or one a download can't read. `redaction_unsupported_encoding` and `redaction_unsupported_format` can also carry `"follow": true`. `redaction_unsupported_format` is content compressed in a format PerchTail doesn't decompress.
- `member_unsupported_compression`: a zip member compressed with a method PerchTail can't read.
- `archive_unreadable` applies with or without redaction, to a file inside an archive that can't be read as one. The size change applies on SSH, SMB and WinRM sources (a `.zip` still being written, rotated or replaced), logged with the error type `RemoteFileChangedError`; it reads fine once the file is stable.
- `listing_truncated` and `too_deep` are a folder ZIP whose files can't all be listed: a listing the source cut short, or folders nested too deep.
- `link_target_hidden`: a path reached through a link (the file itself or a folder above it), answered exactly as a path that isn't there; for a link to a folder, the rules are checked on that folder.
- `not_a_file`: a folder, or a link to a folder the rules show, asked for as a file, answered exactly as a path that isn't there.
- `agent_update_required`: the source's push agent must be updated first.
<!-- /private -->

### Refused requests

| Action | When |
|---|---|
| `access.denied` | Any request a signed-in user was refused for lack of permission (HTTP 403, or 404 where the answer mustn't reveal the target exists): what was `attempted` (method and route), the target, and the `reason`, for example `missing_capability:download`, `missing_global_capability:manage_roles`, `role_beyond_authority`, `user_beyond_authority`, `group_beyond_authority`, `grant_beyond_authority`, `own_access`, `source_out_of_reach`, `peer_admin`, `link_target_hidden` (with `path`), `agent_update_required` (with `path`), `alerts_disabled` (creating, changing or testing an alert while alerts are turned off, answered 409) or `alerts_enabled_changed` (turning alerts on or off without being a super admin). Each refused item of a batch gets its own entry. The person refused only sees a neutral message. Refusals with their own event (`file.*_denied`) aren't recorded twice. |

<!-- private -->
`access.denied` 404 cases: a customer, folder or source outside the role's grants, a role or a group beyond the reader's authority, the audit log while its page is off. The target is recorded when the route names one. `user_beyond_authority` also covers a user whom the caller may not ask about when asking why a user holds what they hold on a source. `link_target_hidden` is a folder or archive reached through a link the rules don't allow, with the `path` asked for; `agent_update_required` is a folder ZIP or an archive refused because the source's push agent must be updated first. Batches are bulk credential updates and bulk agent upgrades. The reason is only in the audit log.
<!-- /private -->

Reasons: `user_beyond_authority` is a user who holds more than the admin through a group or a grant of their own; `group_beyond_authority` a group, and `grant_beyond_authority` a grant, reaching further than the admin's own access; `own_access` a change to the admin's own groups, own grants or temporary access, or to a group they are in.

### Administration

| Action | When |
|---|---|
| `source.create`, `source.update`, `source.delete` | Sources added, changed (before and after) or deleted. Redaction rules set by an import are listed on `source.create`, and as `from`/`to` on `source.update`. A push agent's upgrade policy changed on **Settings → Agents** is a `source.update` of `agent_upgrade_policy`. With no user: reason `folder_customer` (the 0.7.0 migration giving a source its folder's customer: `source_id`, `folder_id`, `changes.customer_id`) or `log_dir_changed` (the application-log source following `LOG_DIR`, `changes.base_path`). |
| `source.pins_removed` | After a `source.delete`, or a change of host, port or CA certificate: the old SSH host key (`host_key`) or WinRM CA file (`ca_certificate`) removed, as no other source used it. |
| `source.credential_update`, `source.agent_token_regenerate`, `source.pick_folder` | A credential replaced, an agent token regenerated, or folders browsed in the folder picker (`protocol`, `host`, `path`). |
| `rule.create`, `rule.update`, `rule.delete`, `rule.reorder`, `rule.replace_raw` | Visibility rules changed. `rule.replace_raw` (pasted text) lists the rules `before` and `after`. |
| `customer.create`, `customer.update`, `customer.delete` | Customers created, renamed or deleted. |
| `folder.create`, `folder.update`, `folder.delete` | Folders created, renamed or moved, or deleted. |
| `role.create`, `role.update`, `role.delete` | Roles created, changed or deleted. |
| `role_grant.create`, `role_grant.update`, `role_grant.delete` | A role's grants changed. With no user and reason `duplicate_scope`: a duplicate grant removed by the 0.7.0 migration (`grant_id`, `role_id`, `scope_type`, `scope_id`, `capabilities`, `kept_grant_id`). |
| `group.create`, `group.update`, `group.delete` | Groups changed, with `name`. `group.create` has `idp_group` when set, or `duplicated_from` for a copy (followed by a `group_grant.create` per grant; members aren't copied); `group.update` lists what `changed` (`name`, `description`, `idp_group`, with `idp_group_before`/`idp_group_after`); `group.delete` counts the `members` and `grants` deleted with it. |
| `group_grant.create`, `group_grant.update`, `group_grant.delete` | A group's grants changed: `group_id`, `scope_type`, `scope_id`, `capabilities` (after). |
| `group_member.add`, `group_member.remove` | A user added to or removed from a group (`target_type` `user`, `group_id`, `user_id`); adding an existing member records nothing. SSO changes are recorded by the signed-in user with `via` `sso` and the group's `idp_group`, never the whole group claim. **Remove members added by SSO** records one remove per member, with `source` `idp`. |
| `user_grant.create`, `user_grant.update`, `user_grant.delete` | A user's own grants changed: `user_id`, `scope_type`, `scope_id`, `capabilities` (after). |
| `access.temporary_granted` | Temporary access given (`target_type` `temporary_grant`): `temporary_grant_id`, `principal_type` (`user` or `group`), `principal_id`, `scope_type`, `scope_id`, `capabilities`, `expires_at` (UTC), `granted_by` and `reason`. An end in the past or too far ahead is refused (422) and not recorded. While `temporary_access_enabled` is off, giving it is refused (409) and recorded as `access.denied` (`"attempted": "POST /temporary-access"`, reason `temporary_access_disabled`); changing the setting without being a super admin is `access.denied` with `temporary_access_changed`. |
| `access.revoked` | A temporary grant ended early, by whoever ended it; `reason`: `revoked` (by an admin), `scope_deleted` (its customer, folder or source deleted), `group_deleted`, or `feature_disabled` (picked when a super admin turned off `temporary_access_enabled`, in the same transaction as the following `system_settings.update`). Fields as `access.temporary_granted`, with the grant's reason as `grant_reason`. |
| `access.expired` | With no user: an expired temporary grant deleted by the `temporary_access_expiry` job (every minute). Same fields as `access.revoked`, without `reason`. |
| `user.create`, `user.update`, `user.deactivate`, `user.reset_password` | Accounts managed by an admin. Refused and recorded as `access.denied`: resetting an SSO account's password (`sso_account`), and, by anyone but a super admin, resetting the password, deactivating, changing the role, group membership, own grants or temporary access of an account whose role has `manage_users` or `manage_roles` (`peer_admin`). |
| `user.password_cleared` | With no user and reason `sso_account`: a password set on an SSO account before 0.7.0, removed with its history by the 0.7.0 migration (`user_id`, `username`, `auth_provider`). |
| `sso_provider.create`, `sso_provider.update`, `sso_provider.delete` | The SSO provider configured, changed or removed. Never its client secret. |
| `sso_provider.issuer_mismatch` | A **Test connection** whose discovery document names another issuer. |
| `sso_group_mapping.create`, `sso_group_mapping.update`, `sso_group_mapping.delete` | Group-to-role mappings changed. |
| `severity_pattern.create`, `severity_pattern.update`, `severity_pattern.delete` | Severity highlighting patterns, global or a source's own. |
| `redaction_rule.create`, `redaction_rule.update`, `redaction_rule.delete` | Redaction rules changed (before and after), `"scope": "system"` or `"source"`. |
| `redaction_override.set` | A source turning a system redaction rule off (`"disabled": true`) or on. |
| `alert.create`, `alert.update`, `alert.delete` | Live alerts: on creation the name, scope, file glob and the webhook's host, never its URL; an update lists the `fields` changed (`webhook_url` with the new `webhook_host`); a deletion the name. |
| `alert.delivery_failed` | With no user: a notification given up after an hour of retries (`attempts`, `error`). Retries are only in the application log. |
| `alert.delivery_dropped` | With no user: a pending notification dropped because the owner (`owner_id`) can no longer view the source or it is gone (`reason` `owner_cannot_view_source`, `source_ids`, `attempts`). |
| `smtp_settings.create`, `smtp_settings.update`, `smtp_settings.delete` | **Settings → Email** set up or changed (`changes`, each `{"from": ..., "to": ...}`, of server, port, security, username, sender and **Enabled**) or removed (`before`). The password is never recorded, only `"password": "changed"` or `"removed"`; a CA certificate as `"replaced"` or `"removed"`. |
| `smtp_settings.test` | A test message: `recipient` and `result` (`sent`, `failed` with `error`, `not_configured`, `rate_limited`). Never the message. |
| `system_settings.update` | System settings changed, each `{"old": ..., "new": ...}`; a secret only as `"changed"`. Turning `alerts_enabled` off adds `dropped_deliveries`, the number of webhook calls dropped with it. **Settings → Agents** uses `agent_upgrade_` keys ([configuration.md](configuration.md#settings--agents)). With no user and only `audit_retention_days`: the 0.7.0 migration raising a retention below 90 days (see [Retention](#retention)). |
| `monitoring_token.regenerate` | The monitoring token generated or replaced. |
| `config.export`, `config.import` | Configuration exported or imported. |
| `access_report.generate` | An access report generated, shown or downloaded: `view` (`users` or `sources`), `format` (`json` or `csv`), `scope` (`full` or `delegated`), `inactive_days`, and the counts of `users` and `rows`. Never its content. |
| `access_report.explain` | "Why can this user see this source?" answered: the user as target, with `source_id`. Never the answer. |
| `credential_key.rotate` | With no user: `python -m app.rotate_credential_key`, with the secrets re-encrypted per kind and the audit entries re-signed. |
| `database.migrate` | With no user: `python -m app.migrate_database` copied SQLite into PostgreSQL and every check passed: `from_engine`, `to_engine`, `tables`, `rows`, `credentials_checked`, `audit_rows_verified`, `result` (`ok`). A dry run, refusal or failure is only in the application log. Never a secret or the database password. |
| `backup.create`, `backup.verify`, `backup.restore` | With no user: `python -m app.backup` or the scheduled backup: `file`, `reason` (`manual`, `scheduled`, `pre-upgrade`) and `result` (`ok`, or `failed` with `error`; for a restore `ok` or `forced` (`--force`) with `restored_at`). A restore is recorded at the next start; a refused one only in the application log. Never the key or content. |
| `agent.upgrade` | A push-agent upgrade from the portal, when the agent answers and, after `accepted`, when it ends: `from`, `to`, `trigger` (`manual`, or `automatic` with no user), `result` (`accepted`, `refused`, `too_old`, `succeeded`, `failed`, `timeout`) and `reason` when it didn't work. |
| `agent.upgrade_resume` | Automatic upgrades resumed (**Resume**) for an agent suspended after repeated failures (`failures`). |
| `agent.connection_replaced` | With no user: an agent connected with the token of one already connected and replaced it (`previous_address`, `address`). From another address, two agents may share the token; the source's page warns those who manage it. |

<!-- private -->
`source.update` from an import: each rule added, changed or removed with its values before (`from`) and after (`to`); `source.create` lists each rule with its values. The `folder_customer` change is `changes.customer_id` with `from` and `to`, and it changes the grants that reach the source. `log_dir_changed` happens at startup for the built-in application-log source. `source.pick_folder` covers a saved source, or a new one with the credential typed in. `rule.replace_raw` lists each rule with its type, pattern and pattern kind. `role_grant.delete` with `duplicate_scope`: `kept_grant_id` is the grant kept for the same scope. `group.create` with `duplicated_from` carries the id of the group copied. `group_member.add`/`remove` from SSO: `idp_group` is none when it was cleared. `access.temporary_granted`: `granted_by` is the id of who gave it; "too far ahead" means beyond the longest temporary access allowed. `access.revoked` with `feature_disabled` is recorded one per temporary grant the super admin picked to revoke, by that super admin; with `scope_deleted` and `group_deleted`, one per temporary grant on it that hadn't expired. `access.expired`: the grant gave nothing from the moment it expired; this records its removal. `user.password_cleared` covers a password an admin had set. `access_report.generate`: `full` is a super admin, `delegated` otherwise; `rows` is the access rows it held. `access_report.explain` never records the capabilities or the principals given in the answer, and records the source with its name. `credential_key.rotate` records how many secrets of each kind were encrypted again and how many audit entries were signed again. `database.migrate` is the last entry the copy writes: `from_engine` `sqlite`, `to_engine` `postgresql`, rows copied per table (`tables`) and in all (`rows`), stored secrets decrypted to check them (`credentials_checked`), audit entries verified (`audit_rows_verified`); a dry run, a refusal or a failed check rolls everything back. `backup.*`: `ok`/`failed` results are for `create` and `verify`; a refused restore changes nothing. `alert.delivery_failed`: the webhook never accepted it. `agent.connection_replaced` is usually the same agent reconnecting before its old connection was noticed as dead.
<!-- /private -->

### The audit log itself

| Action | When |
|---|---|
| `audit.view` | Someone read the audit log, with their filters. |
| `audit.purge` | With no user: entries deleted under the retention: how many, which rows, the retention and the chain anchor left (see [Integrity](#integrity)). One entry per block of up to 5000 deleted entries. |
| `audit.anchor_recorded` | Once, on the first start after upgrading to 0.7.0, for an anchor left by an older purge. |
| `audit.outbox_rejected` | At startup, an event left for PerchTail to record that it doesn't accept (see [Integrity](#integrity)): the outbox id, action and time. The event isn't recorded; `audit_outbox.rejected` is logged at `ERROR`. |
| `audit.integrity_check_failed` | An integrity check (scheduled, by hand or at startup) that found a break: the first problem row and why (`unsigned_row`, `hash_mismatch`, `unsigned_anchor`, `chain_reset` or `race_breaks`). |
| `audit.chain.known_breaks_recorded` | A super admin recorded breaks from the concurrent-write race fixed in 0.5.2 as known. |

<!-- private -->
`audit.view` is recorded after the page is read, so it isn't on the page it records. The purge deletes in blocks of up to 5000 entries, each in its own short transaction with its own `audit.purge` entry.
<!-- /private -->

## Retention

Entries are kept for Settings → Audit log → Audit log retention (365 days by default, at least 90, or `0` to keep everything) and deleted by a daily purge. Anyone with `manage_system_settings` can lengthen it; only a super admin can shorten it. Each purge is recorded (`audit.purge`), and changes as `system_settings.update`. Upgrading to 0.7.0 raises a retention of 1 to 89 days to 90, recorded with no user.

Entry ids are never reused: after a purge, new entries keep counting from the highest id ever written.

## Integrity

Entries form a hash chain: each one's HMAC-SHA256 covers its fields and the previous entry's hash, keyed from `CREDENTIAL_ENCRYPTION_KEY`, so changing or deleting an entry breaks every hash after it. From 0.7.0 the hash also covers `client_ip`, `user_agent` and `session_id`; older entries keep verifying as written.

A purge leaves its newest deleted entry as the chain's anchor, recorded inside the chain; an anchor moved by hand is reported as tampering.

Every entry is signed when written. An unsigned entry was written outside PerchTail and is reported as tampering (`unsigned_row`); at startup it is also logged at `ERROR` and the chain checked at once.

Events a database migration records are signed into the chain on the next start, with no user; only the events PerchTail's own migrations write are accepted (otherwise `audit.outbox_rejected`).

PerchTail also keeps `DATA_DIR/.audit-chain-started` once the chain has started (restored with a backup that has a chain, [backup-and-restore.md](backup-and-restore.md#restoring)). If the audit log then loses its signatures or its first entries, the check reports `chain_reset` and startup logs `audit_hash_chain.chain_reset` at `ERROR`.

The chain is verified daily (`AUDIT_INTEGRITY_CHECK_INTERVAL_DAYS`, default `1`) and with **Verify now** on the Audit log page. A failure is shown there, reported by `/monitoring/health` and recorded as `audit.integrity_check_failed`; the daily check also logs `audit_integrity.chain_broken` at `ERROR`, or `audit_integrity.race_breaks_unrecorded` at `WARNING` when the only breaks are from the 0.5.2 race.

<!-- private -->
Shortening the retention is recorded as a `system_settings.update` with the old and new values. Each entry records which fields its hash covers, which is how entries from older versions keep verifying as they were written.

When the purge deletes the oldest entries, the newest deleted one becomes the anchor, and the `audit.purge` entry records that anchor inside the chain. Verification checks that the anchor in use is the one the newest `audit.purge` or `audit.anchor_recorded` entry names, so moving the anchor by hand to hide deleted entries is reported as tampering.

An entry without a signature is never signed afterwards, except entries from before the chain existed, once, on the first start that builds it.

A database migration can't sign entries, so an event it has to record (today the retention raised to 90 days, the duplicate grants removed, the passwords removed from SSO accounts and the sources given their folder's customer on upgrading to 0.7.0) waits in an outbox table. On the next start, once older entries are signed and the startup check for unsigned entries has run, PerchTail records each one as an ordinary signed entry at the end of the chain and removes it from the outbox. Outbox events are accepted only in the exact form PerchTail's migrations write them. Writing to the outbox can only add entries at the end of the chain, never change the ones already there.

The marker `.audit-chain-started` is readable by PerchTail's user only and holds the time it was written and the first signed entry's id. PerchTail writes it on the first start of a version that has it, once any older entries are signed, and never removes it. With the marker present, an audit log with no signed entry and no anchor, or whose first signed entry comes after the one the marker names, had its signatures taken away or its entries deleted: nothing is signed again.
<!-- /private -->
