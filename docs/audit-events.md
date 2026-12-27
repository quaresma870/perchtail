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

Every entry is also written to the application log as a structured `INFO` line with the same action, user (`user_id` and `username`), target, address and session; refused requests are logged at `WARNING` too. With `LOG_FORMAT=ecs` that line follows the Elastic Common Schema ([Elastic Common Schema](#elastic-common-schema)).

## Client address

The address recorded is the TCP peer, unless that peer is a trusted proxy: then it is the nearest address in `X-Forwarded-For` that isn't a trusted proxy. `X-Forwarded-For` from anyone else is ignored.

Set `TRUSTED_PROXIES` (comma-separated addresses or CIDR blocks; default loopback only, `127.0.0.0/8, ::1`) to your reverse proxy's address when it runs in another container or host, never to a range that holds clients. The monitoring allowlists (`PROBE_ALLOWED_NETWORKS`, `MONITORING_ALLOWED_NETWORKS`, see [monitoring.md](monitoring.md)) check the same address. A malformed entry stops PerchTail at startup.

## Events

### Sign-in and sessions

| Action | When |
|---|---|
| `user.login` | A successful sign-in (local or SSO). |
| `user.login_failed` | A failed local sign-in; `reason`: `bad_credentials` (unknown user, wrong password, deactivated or SSO account), `mfa_invalid_code` or `session_limit` (the password and code were right, but the user already has **Most sessions per user** sessions and **At the most, a new sign-in** is set to **is refused**; answered 409 `session_limit_reached` and not counted toward the lockouts). Repeated identical failures within 60 seconds are folded into the next entry (`similar_events_folded`). |
| `user.locked_out` | The failure that locked an account or address out: `lock_seconds` and `scope` (`account`, `account_and_address` for an active local super admin with MFA on, locked only for that address, or `address`). See [troubleshooting.md](troubleshooting.md#too-many-failed-login-attempts-try-again-later). |
| `user.login_throttled` | A sign-in attempt while locked out. `scope` is `address` when the client address is locked (or already has as many attempts being checked as the limit allows, or PerchTail is tracking as many addresses as it can): one entry a minute for that address (IPv6 by /64), whatever the usernames, with the `username` of the attempt that wrote it. Without `scope`, only the account is locked. |
| `user.sso_login_failed` | An SSO sign-in that didn't end in a session; `reason`: `idp_error`, `state_cookie_mismatch`, `invalid_state`, `state_reused` (the sign-in answer was already used), `sso_disabled`, `secret_unreadable` (client secret can't be decrypted with the current key), `no_access_role_missing`, `issuer_mismatch`, `login_failed`, `rate_limited` (too many sign-in starts from one address) or `session_limit` (refused by **Most sessions per user**, as `user.login_failed`; the sign-in page says why); `error` has the provider's error code (`idp_error`) or the kind of failure (`login_failed`). Folded like failed logins. The callback answers without a sign-in, so its failures also have a limit over all addresses: at most 20 entries a minute for those before the sign-in answer is accepted (`idp_error`, `state_cookie_mismatch`, `invalid_state`, `state_reused`), and at most 20 a minute, counted apart, for those after (`sso_disabled`, `secret_unreadable`, `no_access_role_missing`, `issuer_mismatch`, `login_failed`, `session_limit`). Above a limit an attempt only has its line in the application log, with its reason, and the next entry under the same limit says how many there were (`failures_over_limit`): while the provider is down, for example, part of the failures shows in the audit log only as that count. A successful sign-in is never limited. |
| `user.logout` | A sign-out. |
| `session.revoke` | Sessions ended early: `count` and `reason`: `user_revoked` (from the user's sessions list, `revoked_session_id`), `password_change`, `mfa_enable`, `mfa_disable` (the user's other sessions), `password_reset` (all, after an admin's or an email reset), `deactivated` (all of them, an admin deactivated the account), `admin` (all of them, **End sessions**), `admin_all` (**End every other session**, every account but the super admin's own; `target_type` `system`), `signed_in_again` (the browser's previous session at a new sign-in, locally or through SSO; `user_id` is who signed in, `target_id` the session's user) or `session_limit` (at a sign-in, locally or through SSO, the user's sessions used longest ago, ended to stay within **Most sessions per user**; `user_id` and `target_id` are the user, recorded with the sign-in). |
| `user.sso_provision` | An account created on a first SSO sign-in. |
| `user.sso_role_synced` | An SSO sign-in that changed the role: `role_id`, the token's `groups` and `reason` (`mapping` or `no_matching_mapping`, giving the no-access role). The last active super admin is never demoted: nothing is recorded and the application log has `sso.role_sync_kept_last_super_admin`. |
| `user.change_password` | A user changed their own password. |
| `user.mfa_enable`, `user.mfa_disable`, `user.mfa_backup_codes_regenerated` | Changes to a user's own second factor; `user.mfa_enable` has `required` (whether the account had to set it up). |
| `user.mfa_required` | A sign-in by an account that must set up MFA (it can do nothing else until it does); `reason`: `admin_account` or `setting` (**Require MFA for local accounts**). |
| `user.mfa_secret_unreadable` | A TOTP code that couldn't be checked because the MFA secret can't be decrypted (key or salt changed). Refused like a wrong code; backup codes still work. |
| `user.reauth_failed` | A wrong password or code given to confirm a change to one's own account, with the `action`: `change_password`, `mfa_enroll`, `mfa_confirm`, `mfa_disable`, `mfa_regenerate_backup_codes` or `email_change`. |
| `user.profile_update`, `user.email_change` | Name or email changed (by the user, an admin or the identity provider at SSO sign-in): `display_name`, or `old_email` and `new_email`. |
| `user.email_change_notice` | The notice sent to the previous address after a user changed their email: `recipient`, `result` (`sent`, or `send_failed` with `error`). Never the message. |
| `user.password_reset_requested` | A request for a reset link ([admin-guide.md](admin-guide.md#password-recovery)); `result`: `sent`, `no_match`, `not_eligible` (`reason`: `inactive`, `sso_account`, `no_password`, `no_email` or `privileged`), `rate_limited` or `send_failed` (with `reason`). `username` when it matched, otherwise what was entered as `identifier`. `scope` is `address` when `rate_limited` is the limit per client address: one entry a minute for that address, whatever was entered. All but `sent` are folded. Never the token or link. |
| `user.password_reset_completed` | A password set through a reset link, followed by `session.revoke` (`password_reset`) when the account had sessions. |
| `user.password_reset_failed` | A reset link refused when it was opened or used; `reason`: `invalid_token`, `expired`, `superseded` (password or email changed since), `not_eligible`, `policy` (new password broke the policy; the link still works) or `rate_limited`. Folded. |

### Access to sources and files

| Action | When |
|---|---|
| `source.open` | A source's root listed in the explorer. |
| `source.browse` | A folder below the root (or in an archive) listed. On by default; only a super admin can turn off **Audit folder listings**. The explorer's periodic refresh of folders already open isn't recorded again. |
| `file.open`, `file.follow` | A file opened or followed live. A cancelled open isn't recorded. `file.follow` is written once per Tail of a file in a session, with the starting byte in `offset`, and again after 10 minutes without a poll, when the Tail is started again, or for a read from before that byte; opening at the end and each **Load earlier** are recorded this way. Redacted content adds `"redaction": "applied"` and `"redaction_at"` (`"server"` or `"agent"`); content that turned to UTF-32 part way also `"redaction_refused": "redaction_unsupported_encoding"` and `redaction_refused_offset`. |
| `file.download`, `folder.download` | A file, or a folder as a ZIP. Redacted: `"redaction": "applied"` and `"redaction_at"`; a whole archive adds `skipped_count` (the members left out because they can't be redacted, listed in `REDACTION-SKIPPED.txt`). `folder.download` is written before the ZIP starts, with the folder (`path`) and `file_count`; what the ZIP leaves out is recorded when it ends as `file.download_denied` (no redaction) or `file.download_redaction_skipped`. A push-agent file that turned to UTF-32 part way has `redaction_refused` and `redaction_refused_offset`, as `file.open`. |
| `file.download_redaction_skipped` | Written after a redacted download's `file.download` or `folder.download` entry, for what was only found while it was sent. For a folder ZIP, once it ends (however it ends), one per file or member left out: `path`, `member` (an archive member), `folder` and `reason`: `redaction_unsupported_encoding`, `redaction_unsupported_format`, `archive_unreadable`, `too_large` (over `MAX_DECOMPRESSED_MB` decompressed), `nested_archive`, `unsafe_name`, `not_found`, `not_a_file`, `path_too_long`, `link_target_hidden`, `invalid_name`, `permission_denied` or `hidden_by_rules` (the last eight as for `file.download_denied`, below), or for a member `encrypted`, `link` or `unsupported_compression`. For a single file that turned to UTF-32 part way: `path` (and `member`), `"reason": "redaction_unsupported_encoding"` and `offset`. |
| `file.open_denied`, `file.download_denied` | Content refused, with `"follow": true` when it came from Tail. `reason`: `archive_hidden_members` (an archive holding files the rules hide or, with an exclude rule, whose members can't all be checked; in a folder ZIP with `path` and `folder`), `redaction_whole_archive`, `redaction_unsupported_encoding` (UTF-32), `redaction_unsupported_format` (bzip2, xz, zstd, 7z, rar, or gzip or zip not named as such), `redaction_unreadable` (an unreadable `.gz` member), `member_encrypted`, `member_unsupported_compression`, `archive_unreadable` (damaged or not really a `.zip`/`.tar.gz`, a `.gz` that can't be decompressed, or a `.zip` that changed size while read), `listing_truncated` (`truncated_folder`), `too_deep` (`folder`), `link_target_hidden` (a link leading out of the base path or to something hidden), `changed_during_read` (a file that changed between the rules' check and the read), `not_a_file` (a folder asked for as a file), `path_too_long` (a whole path too long for the source's file system, or to send over a WinRM source's WinRS shell), `invalid_name` (a name the source can't accept: a Windows device name, a name longer than Windows allows, or a link that loops), `agent_update_required`, and, only for a file a folder ZIP left out, `unsafe_name` (a name that isn't safe as an entry name on every system; the file isn't read), `not_found` (gone when its turn came), `permission_denied` (no permission to read it) and `hidden_by_rules` (the rules no longer showed it when its turn came; the file isn't read). `access_ended`, with `path` and `folder`, is a folder ZIP, redacted or not, that ended before that file because the user could no longer download from the source; `redaction_rules_changed`, the same, because the redaction rules for downloads from the source changed after it started; `source_changed`, the same, because the source's connection settings changed after it started. |
| `files.search` | A file-name search: the `query`, whether it was a regex, and the number of results on the page; each page is an entry. |

### Refused requests

| Action | When |
|---|---|
| `access.denied` | Any request a signed-in user was refused for lack of permission (HTTP 403, or 404 where the answer mustn't reveal the target exists): what was `attempted` (method and route), the target, and the `reason`, for example `missing_capability:download`, `missing_global_capability:manage_roles`, `role_beyond_authority`, `alert_not_owned`, `session_not_owned`, `user_beyond_authority`, `group_beyond_authority`, `grant_beyond_authority`, `own_access`, `own_role` (a user changing their own role, or the role they hold, without being a super admin), `super_admin_role` (creating or editing a super-admin role without being a super admin), `source_out_of_reach`, `peer_admin`, `not_found` (an id that doesn't exist, on a route that answers 404 to hide one outside the caller's reach), `link_target_hidden` (with `path`), `changed_during_read` (with `path`), `agent_update_required` (with `path`), `path_too_long` (with `path`; a whole path too long for the source), `invalid_name` (with `path`; a name the source can't accept), `alerts_disabled` (creating, changing or testing an alert while alerts are turned off, answered 409), `alerts_enabled_changed` (turning alerts on or off without being a super admin), `system_channel` (creating, changing or testing a system notification channel without being a super admin), `system_notifications_enabled_changed` (turning system notifications on or off without being a super admin), `session_lifetime_longer` (lengthening **Sessions last**), `session_limit_looser` (raising or turning off **Most sessions per user**, or changing a refused sign-in to ending the oldest session) or `signin_banner_changed` (changing the **Sign-in banner**), the last three without being a super admin. Each refused item of a batch gets its own entry. The person refused only sees a neutral message. Refusals with their own event (`file.*_denied`) aren't recorded twice. |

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
| `role.create`, `role.update`, `role.delete` | Roles created, changed or deleted. Refused and recorded as `access.denied` (`peer_admin`): by anyone but a super admin, changing or deleting a role with `manage_users` or `manage_roles` that an account holds, or changing its grants. |
| `role_grant.create`, `role_grant.update`, `role_grant.delete` | A role's grants changed. With no user and reason `duplicate_scope`: a duplicate grant removed by the 0.7.0 migration (`grant_id`, `role_id`, `scope_type`, `scope_id`, `capabilities`, `kept_grant_id`). |
| `group.create`, `group.update`, `group.delete` | Groups changed, with `name`. `group.create` has `idp_group` when set, or `duplicated_from` for a copy (followed by a `group_grant.create` per grant; members aren't copied); `group.update` lists what `changed` (`name`, `description`, `idp_group`, with `idp_group_before`/`idp_group_after`); `group.delete` counts the `members` and `grants` deleted with it. |
| `group_grant.create`, `group_grant.update`, `group_grant.delete` | A group's grants changed: `group_id`, `scope_type`, `scope_id`, `capabilities` (after). |
| `group_member.add`, `group_member.remove` | A user added to or removed from a group (`target_type` `user`, `group_id`, `user_id`); adding an existing member records nothing. SSO changes are recorded by the signed-in user with `via` `sso` and the group's `idp_group`, never the whole group claim. **Remove members added by SSO** records one remove per member, with `source` `idp`. |
| `user_grant.create`, `user_grant.update`, `user_grant.delete` | A user's own grants changed: `user_id`, `scope_type`, `scope_id`, `capabilities` (after). |
| `access.temporary_granted` | Temporary access given (`target_type` `temporary_grant`): `temporary_grant_id`, `principal_type` (`user` or `group`), `principal_id`, `scope_type`, `scope_id`, `capabilities`, `expires_at` (UTC), `granted_by` and `reason`. An end in the past or too far ahead is refused (422) and not recorded. While `temporary_access_enabled` is off, giving it is refused (409) and recorded as `access.denied` (`"attempted": "POST /temporary-access"`, reason `temporary_access_disabled`); changing the setting without being a super admin is `access.denied` with `temporary_access_changed`. |
| `access.revoked` | A temporary grant ended early, by whoever ended it; `reason`: `revoked` (by an admin), `scope_deleted` (its customer, folder or source deleted), `group_deleted`, or `feature_disabled` (picked when a super admin turned off `temporary_access_enabled`, in the same transaction as the following `system_settings.update`). Fields as `access.temporary_granted`, with the grant's reason as `grant_reason`. |
| `access.expired` | With no user: an expired temporary grant deleted by the `temporary_access_expiry` job (every minute). Same fields as `access.revoked`, without `reason`. |
| `user.create`, `user.update`, `user.deactivate`, `user.reset_password` | Accounts managed by an admin. Refused and recorded as `access.denied`: resetting an SSO account's password (`sso_account`), and, by anyone but a super admin, any change to another account whose role has `manage_users` or `manage_roles` (name, email, role, active state, password, group membership, own grants, temporary access, sessions), or, on one's own, deactivating it, resetting its password or ending its sessions from **Users** (`peer_admin`). |
| `user.password_cleared` | With no user and reason `sso_account`: a password set on an SSO account before 0.7.0, removed with its history by the 0.7.0 migration (`user_id`, `username`, `auth_provider`). |
| `sso_provider.create`, `sso_provider.update`, `sso_provider.delete` | The SSO provider configured, changed or removed. Never its client secret. |
| `sso_provider.issuer_mismatch` | A **Test connection** whose discovery document names another issuer. |
| `sso_group_mapping.create`, `sso_group_mapping.update`, `sso_group_mapping.delete` | Group-to-role mappings changed. |
| `severity_pattern.create`, `severity_pattern.update`, `severity_pattern.delete` | Severity highlighting patterns, global or a source's own. |
| `redaction_rule.create`, `redaction_rule.update`, `redaction_rule.delete` | Redaction rules changed (before and after), `"scope": "system"` or `"source"`. |
| `redaction_override.set` | A source turning a system redaction rule off (`"disabled": true`) or on. |
| `alert.create`, `alert.update`, `alert.delete` | Live alerts: on creation the name, scope, file glob and the channels it notifies (`channel_ids`), plus the webhook's host (`webhook_host`), never its URL, when it was created with a webhook URL of its own; an update lists the `fields` changed, with the new `channel_ids` when they changed (`webhook_url` with the new `webhook_host`); a deletion the name. |
| `notification_channel.create`, `notification_channel.update`, `notification_channel.delete` | A notification channel ([admin-guide.md](admin-guide.md#notification-channels)): `channel_id`, `kind`, `system`; on creation its name and the URL's host (`url_host`), never the URL; for an email channel the ids of its recipients (`recipient_ids`), or for a system email channel how many addresses it has (`address_count`), never the addresses; an update lists the `fields` changed, the URL only as `"url": "changed"` with its new host, and new recipients as `recipient_ids` or, for a system email channel, new addresses as `addresses` in `fields` with their `address_count`; a deletion the alerts it was taken off (`alert_ids`) and those turned off for it (`alerts_turned_off`). A super admin acting on someone else's channel adds `owner_id`; a channel created by an import adds `"via": "import"` and its `owner_id`, the user being the super admin who imported it. |
| `notification_channel.content_enabled` | Source names and file paths (`include_names`) or matching lines (`include_lines`) turned on for a channel: `channel_id`, `kind`, `enabled` (which); `"via": "import"` when an import created it so. |
| `notification_channel.test` | A channel's test message: `channel_id`, `kind`, `result` (`ok` or `failed`) and, for an email channel, the ids of its recipients (`recipient_ids`), or for a system email channel how many addresses it has (`address_count`); never the URL, an address or the message. |
| `notification_subscription.create`, `notification_subscription.delete` | A system channel subscribed to a [system event](admin-guide.md#system-events), or taken off it: `channel_id` and `event`; `owner_id` when the channel is another super admin's. |
| `notification.delivery_failed` | With no user: a system event's notification given up after an hour of retries, or at once when email isn't set up, to one system channel: `channel_id`, `event` and `attempts`. Retries are only in the application log. |
| `alert.test` | An alert's test: `alert_id`, the channels it was sent to (`channel_ids`, also one left out because it already had its 5 tests of the hour) and `result`. |
| `alert.delivery_failed` | With no user: a notification given up after an hour of retries, or at once when email isn't set up, to one channel (`channel_id`, `attempts`, `error`). Retries are only in the application log. |
| `alert.delivery_dropped` | With no user: a pending notification to a channel (`channel_id`) dropped because the owner (`owner_id`) can no longer view the source or it is gone (`reason` `owner_cannot_view_source`, `source_ids`, `attempts`). |
| `smtp_settings.create`, `smtp_settings.update`, `smtp_settings.delete` | **Settings → Email** set up or changed (`changes`, each `{"from": ..., "to": ...}`, of server, port, security, username, sender and **Enabled**) or removed (`before`). The password is never recorded, only `"password": "changed"` or `"removed"`; a CA certificate as `"replaced"` or `"removed"`. |
| `smtp_settings.test` | A test message: `recipient` and `result` (`sent`, `failed` with `error`, `not_configured`, `rate_limited`). Never the message. |
| `system_settings.update` | System settings changed, each `{"old": ..., "new": ...}`; a secret only as `"changed"`. Turning `alerts_enabled` off adds `dropped_deliveries`, the number of pending alert notifications, to every channel, dropped with it. Turning `system_notifications_enabled` off adds `dropped_system_deliveries`, the number of pending system event notifications dropped with it. Shortening `session_lifetime_hours` adds `sessions_shortened`, the number of open sessions made to end sooner with it; `signin_banner_text` is recorded with its old and new text. **Settings → Agents** uses `agent_upgrade_` keys ([configuration.md](configuration.md#settings--agents)). With no user and only `audit_retention_days`: the 0.7.0 migration raising a retention below 90 days (see [Retention](#retention)). |
| `monitoring_token.regenerate` | The monitoring token generated or replaced. |
| `config.export`, `config.import` | Configuration exported or imported; an import records how many `sources` and `notification_channels` the file had and how many items were created, updated or `unchanged`. |
| `access_report.generate` | An access report generated, shown or downloaded: `view` (`users` or `sources`), `format` (`json` or `csv`), `scope` (`full` or `delegated`), `inactive_days`, and the counts of `users` and `rows`. Never its content. |
| `access_report.explain` | "Why can this user see this source?" answered: the user as target, with `source_id`. Never the answer. |
| `credential_key.rotate` | With no user: `python -m app.rotate_credential_key`, with the secrets re-encrypted per kind and the audit entries re-signed. |
| `database.migrate` | With no user: `python -m app.migrate_database` copied SQLite into PostgreSQL and every check passed: `from_engine`, `to_engine`, `tables`, `rows`, `credentials_checked`, `audit_rows_verified`, `result` (`ok`). A dry run, refusal or failure is only in the application log. Never a secret or the database password. |
| `backup.create`, `backup.verify`, `backup.restore` | With no user: `python -m app.backup` or the scheduled backup: `file`, `reason` (`manual`, `scheduled`, `pre-upgrade`) and `result` (`ok`, or `failed` with `error`; for a restore `ok` or `forced` (`--force`) with `restored_at`). A restore is recorded at the next start; a refused one only in the application log. Never the key or content. |
| `system.maintenance_started`, `system.maintenance_ended` | Maintenance mode turned on or off ([upgrade.md](upgrade.md#maintenance-mode)): `via` (`settings`, with the super admin as the user; `cli`, `python -m app.maintenance`, with no user) and `maintenance_id`, the id of the marker. Always written by the server: a command's `on` and `off` when it sees them (within a second), or at the next start if PerchTail was stopped. A [one-click upgrade](upgrade.md#one-click-upgrade) turns it on before its backup with `via` `upgrade`, no user and the attempt's id as `maintenance_id`; however the attempt ends (succeeded, rolled back, failed, cancelled, or left behind by a restart and cancelled as `interrupted`), the `system.maintenance_ended` with that id follows the event that ends it, once, and only when the start was recorded. |
| `system.upgrade_requested` | A super admin asked for a [one-click upgrade](upgrade.md#one-click-upgrade), after the password, the authentication code and every precheck passed and the updater accepted it: `from_version`, `to_version`, `attempt_id` (the updater's) and `install`. |
| `system.upgrade_succeeded` | With no user, written by the new version once the updater says the upgrade succeeded: `from_version`, `to_version`, `attempt_id`, `requested_by`, `backup` (the `pre-upgrade` backup made before the switch), `key` (which release key, `primary` or `backup`, signed the release) and `duration_seconds`. |
| `system.upgrade_failed`, `system.upgrade_rolled_back` | A one-click server upgrade that didn't finish. Written by the version that starts next, or by the version that asked when the attempt ended before PerchTail was stopped (with the super admin as the user for a refusal from the updater, or for a cancel, whether PerchTail or the updater reports it first). `system.upgrade_rolled_back`: the previous version came back and restored the `pre-upgrade` backup (`from_version`, `to_version`, `attempt_id`, `requested_by`, `backup`, `reason`). `system.upgrade_failed`: `from_version` (the version the upgrade was asked from, or the running one for `interrupted`; empty for `marker_invalid`), `to_version`, `attempt_id`, `requested_by` and `reason`: `updater_timeout` (the new version waited past the attempt's deadline), `other_version_started` (a version that was neither left the attempt's marker), `marker_invalid` (the marker couldn't be read; it is kept aside next to it), `backup_failed` (the `pre-upgrade` backup failed: maintenance ends and the updater is told to drop the attempt), `cancelled`, `interrupted` (an attempt the updater still held before the switch that no request of the running PerchTail follows, after a restart or a cancel that didn't reach the updater: cancelled on the updater the next time a super admin asks for the upgrade's state or prechecks, with no user and `requested_by` empty), or the updater's own reason (for example `signature_invalid`, `rate_limited`). The rollback's `reason` is the updater's: `start_failed`, `not_ready` or `version_mismatch` (`unknown` when it doesn't say). |
| `agent.upgrade` | A push-agent upgrade from the portal, when the agent answers and, after `accepted`, when it ends: `from`, `to`, `trigger` (`manual`, or `automatic` with no user), `result` (`accepted`, `refused`, `too_old`, `succeeded`, `failed`, `timeout`) and `reason` when it didn't work. |
| `agent.upgrade_resume` | Automatic upgrades resumed (**Resume**) for an agent suspended after repeated failures (`failures`). |
| `agent.connection_replaced` | With no user: an agent connected with the token of one already connected and replaced it (`previous_address`, `address`). From another address, two agents may share the token; the source's page warns those who manage it. |

### The audit log itself

| Action | When |
|---|---|
| `audit.view` | Someone read the audit log, with their filters. |
| `audit.export` | Someone exported the audit log ([Exporting](#exporting)): the `format` (`jsonl` or `csv`), their `filters` and how many entries it selected (`rows`). Recorded before the first byte is sent, and not in the export it records. |
| `audit.purge` | With no user: entries deleted under the retention: how many, which rows, the retention and the chain anchor left (see [Integrity](#integrity)). One entry per block of up to 5000 deleted entries. |
| `audit.anchor_recorded` | Once, on the first start after upgrading to 0.7.0, for an anchor left by an older purge. |
| `audit.outbox_rejected` | At startup, an event left for PerchTail to record that it doesn't accept (see [Integrity](#integrity)): the outbox id, action and time. The event isn't recorded; `audit_outbox.rejected` is logged at `ERROR`. |
| `audit.integrity_check_failed` | An integrity check (scheduled, by hand or at startup) that found a break: the first problem row and why (`unsigned_row`, `hash_mismatch`, `unsigned_anchor`, `chain_reset` or `race_breaks`). |
| `audit.chain.known_breaks_recorded` | A super admin recorded breaks from the concurrent-write race fixed in 0.5.2 as known. |

## Retention

Entries are kept for Settings → Audit log → Audit log retention (365 days by default, at least 90, or `0` to keep everything) and deleted by a daily purge. Anyone with `manage_system_settings` can lengthen it; only a super admin can shorten it. Each purge is recorded (`audit.purge`), and changes as `system_settings.update`. Upgrading to 0.7.0 raises a retention of 1 to 89 days to 90, recorded with no user.

Entry ids are never reused: after a purge, new entries keep counting from the highest id ever written.

## Integrity

Entries form a hash chain: each one's HMAC-SHA256 covers its fields and the previous entry's hash, keyed from `CREDENTIAL_ENCRYPTION_KEY`, so changing or deleting an entry breaks every hash after it. From 0.7.0 the hash also covers `client_ip`, `user_agent` and `session_id`; older entries keep verifying as written.

A purge leaves its newest deleted entry as the chain's anchor, recorded inside the chain; an anchor moved by hand is reported as tampering.

The newest entry's hash is also kept outside the entries, signed under the same key. Deleting the most recent entries is reported as `chain_tip_truncated`; the next entry is chained from that signed hash, not from the entry left before it, so from then on the check reports that entry (`hash_mismatch`), through later entries and restarts. If the signed hash itself was changed by hand (`reason` `forged`), or removed after PerchTail established it (`reason` `missing`; the audit chain marker in `DATA_DIR` records that it was), the next entry chains from `invalid-tip` and PerchTail logs `audit_hash_chain.invalid_tip` at `WARNING`; a removed signed hash is reported as `chain_tip_missing` until then, also after a restart.

Every entry is signed when written. An unsigned entry was written outside PerchTail and is reported as tampering (`unsigned_row`); at startup it is also logged at `ERROR` and the chain checked at once.

Events a database migration records are signed into the chain on the next start, with no user; only the events PerchTail's own migrations write are accepted (otherwise `audit.outbox_rejected`).

PerchTail also keeps `DATA_DIR/.audit-chain-started` once the chain has started (restored with a backup that has a chain, [backup-and-restore.md](backup-and-restore.md#restoring)). If the audit log then loses its signatures or its first entries, the check reports `chain_reset` and startup logs `audit_hash_chain.chain_reset` at `ERROR`.

The chain is verified daily (`AUDIT_INTEGRITY_CHECK_INTERVAL_DAYS`, default `1`) and with **Verify now** on the Audit log page. A failure is shown there, reported by `/monitoring/health` and recorded as `audit.integrity_check_failed`; both also log `audit_integrity.chain_broken` at `ERROR`, or `audit_integrity.race_breaks_unrecorded` at `WARNING` when the only breaks are from the 0.5.2 race; any other break opens the `audit.chain_broken` system event, which a check that passes closes ([admin-guide.md](admin-guide.md#system-events)).

## Exporting

**Export CSV** and **Export JSON Lines** on Settings → Audit log download every entry the filters on screen select (action, target, date range), whatever the sorting and page shown, in id order, which is the hash chain's order. Whoever can read the audit log can export it, and each export is recorded as `audit.export`. An export holds the entries written up to the moment it starts, so its own `audit.export` entry isn't in it. An export filtered by date range only holds every entry written between the first and the last one in that range, so the chain it holds has no gap; an entry written at the same moment as either end, or after the clock was set back, can be in it with a time just outside the range. A user runs one export at a time; a second one answers `503` with `Retry-After: 5` until the first ends.

Each entry carries `id`, `timestamp` (UTC, ending in `Z`), `user_id`, `username` (the account's current name), `action`, `target_type`, `target_id`, `target_name`, `target_context`, `target_name_is_current` (the target's current name, for entries older than 0.5.3 that recorded none), `client_ip`, `user_agent`, `session_id`, `metadata`, and its place in the chain: `hash_format`, `prev_hash` and `row_hash`.

- **JSON Lines** (`perchtail-audit-<time>.jsonl`) is the format to keep as evidence: one JSON object per line, each with `"record_type": "entry"`, and a last line `"record_type": "export_summary"` with `exported_at`, `exported_by`, the `filters`, `rows`, `first_id`, `last_id`, `chain_head` (the id and `row_hash` of the last signed entry when the export started, whatever the filters), `anchor` (the purge anchor's `row_id` and `hash`, or `null` when nothing was ever purged), `entries_digest` (a SHA-256 chained over every entry's `row_hash`, in the file's order), `known_breaks` (the breaks from the 0.5.2 race that a super admin recorded, see [Integrity](#integrity), with an id between `first_id` and `last_id`: each break's `id`, `row_hash` and `parent_id`, and each leaf's `id` and `row_hash`) and `mac`, an HMAC-SHA256 of everything else in the summary with the audit chain's key. A file without the summary was cut short: an export that fails part way never writes it.
- **CSV** (`perchtail-audit-<time>.csv`, UTF-8 without a byte order mark) has a header with the fields above and `metadata` as compact JSON, and no summary. A cell that starts with a tab, a carriage return or a line feed, or with `=`, `+`, `-`, `@` or their full-width forms (`＝`, `＋`, `－`, `＠`) after any leading spaces, gets a `'` in front, so a spreadsheet doesn't run it as a formula, as in the access report's CSV; the JSON Lines export keeps every value as it is.

### Verifying an export

On the PerchTail host, with the same `CREDENTIAL_ENCRYPTION_KEY` and credential salt, from `backend/`:

```
python -m app.audit_verify_export perchtail-audit-20261212T101500Z.jsonl [--json]
```

With Docker Compose, copy the file into the container first:

```
docker compose cp perchtail-audit-20261212T101500Z.jsonl perchtail:/data/export.jsonl
docker compose exec -u perchtail perchtail python -m app.audit_verify_export /data/export.jsonl
```

It computes each entry's `row_hash` again from the entry and its `prev_hash` with the chain's key, so an entry changed since it was exported, or never signed by this installation, fails. When the export was filtered by date range only, or not at all, it also checks that each entry's `prev_hash` is the previous entry's `row_hash`, so no entry is missing in between (a date-range export holds every entry between its first and last, even one timed just outside the range, so a gap is never a false alarm). The only links it accepts out of that order are the race breaks the summary lists in `known_breaks`, as the chain's own check accepts them: an entry whose `row_hash` is the recorded one and whose `prev_hash` is the `row_hash` of its recorded parent in the file, or whose parent is older than the file's first entry; each recorded break and leaf between the first and the last entry must be in the file with its recorded `row_hash`. A break that isn't recorded, even of the same shape, is a `chain_gap`. It checks that the summary is there, that its `mac` verifies with the chain's key, that its `rows`, `first_id`, `last_id` and `entries_digest` match the entries, and that every entry matches the filters it declares (the action, target, user and date range; in an export by date range only, its first and last entries fall in the range). So a file edited anywhere fails: an entry changed, taken out or added from another export, or the summary changed in any field, its filters included. It only reads the file: it doesn't open the database and runs while PerchTail runs. It exits with:

- `0`: everything matches;
- `1`: the first problem and the entry it was found at: `hash_mismatch` (an entry doesn't match its hash), `chain_gap` (an entry is missing before this one, or a recorded break or leaf is missing), `summary_missing` (the file was cut short) or `summary_mismatch` (the summary isn't signed by this installation or doesn't match the entries, or an entry doesn't match the summary's filters);
- `2`: the file, or the key, can't be read.

The result is logged as `audit_export.verified`, or `audit_export.verify_failed` with the reason.

Without the key, anyone can check that an export filtered by date range only is one stretch of the chain, with no entry missing or out of order between the first and the last, and that it wasn't cut short:

```python
import json, sys

entries = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
summary = entries.pop()
assert summary["record_type"] == "export_summary", "the export was cut short"
assert summary["rows"] == len(entries), "the summary doesn't match the entries"
for before, after in zip(entries, entries[1:]):
    assert after["prev_hash"] == before["row_hash"], f"entry missing before {after['id']}"
print(f"{len(entries)} entries, linked from {summary['first_id']} to {summary['last_id']}")
```

This proves contiguity, not authenticity: without the key, hashes made up for a forged file can't be told from real ones, nor the summary's `mac` checked. It also stops at a recorded race break, which only the command above accepts. Only the command above, on the host, proves the entries are the ones PerchTail signed.

An export is read from PerchTail's own database, so it shows what the database held when it was exported. The independent copy is the one kept outside PerchTail as entries are written: the application log shipped to your SIEM ([log-shipping.md](log-shipping.md)) carries every audit event as it happens.

## Elastic Common Schema

With `LOG_FORMAT=ecs` ([configuration.md](configuration.md#logging)), the application log line of each entry is an ECS event, ready for a SIEM without a parser of its own ([log-shipping.md](log-shipping.md)). Next to the fields every line has, it carries:

| ECS field | What it holds |
|---|---|
| `event.kind` | Always `event`. |
| `event.action` | The action (also in `message`). |
| `event.category`, `event.type` | Lists, from the table below. |
| `event.outcome` | `success`, `failure` or `unknown` (see below). |
| `event.reason` | The entry's `reason`, when it has one. |
| `user.id`, `user.name` | Who, as `user_id` and `username`. |
| `source.ip` | `client_ip`. |
| `user_agent.original` | `user_agent`. |
| `perchtail.session_id` | `session_id`. |
| `perchtail.target.type`, `perchtail.target.id`, `perchtail.target.name` | The target and its name at the time. |
| `perchtail.similar_events_folded` | How many identical failures were folded into this entry, when there were any (see below). |
| `perchtail.failures_over_limit` | How many SSO callback failures went over the limit of entries a minute since the last such entry, whatever their address or reason. |

Nothing else of the entry's `metadata` is in the line: no path, query, value before or after. The whole entry stays on the Audit log page, protected by the hash chain; the log line is for alerting and correlation.

Repeated identical failed sign-ins, lockouts and password recovery requests and failures (`user.login_failed`, `user.locked_out`, `user.login_throttled`, `user.sso_login_failed`, `user.password_reset_requested` but `sent`, `user.password_reset_failed`) are folded: within 60 seconds, the same action for the same username (or user), address and reason is written to the audit log once (an address is counted as the limits count it, IPv6 by /64, and the entry keeps the full address of the attempt that wrote it), and each repeat only to the application log, as a warning with `aggregated: true`. What a limit per client address refuses (`user.login_throttled` with `scope` `address`, and `rate_limited` in `user.sso_login_failed`, `user.password_reset_failed` and, with `scope` `address`, `user.password_reset_requested`) is folded by address alone, whatever the username: the entry names the attempt that wrote it, and the log line of each repeat names its own. In `ecs`, that line is the same event as the entry (the same `event.*`, with `user.name` when a username was given and `source.ip`) plus `perchtail.aggregated: true`, and nothing else of the warning's fields (no user id, no identifier submitted for a password reset; `json` keeps them), so a SIEM counting the events counts every attempt; the next audit entry for that key carries how many were folded in `perchtail.similar_events_folded`. The counts are kept in memory: a restart loses them, and with more than 10 000 different keys at once, those of keys idle for more than a minute never reach the audit log; the application log keeps a line for every attempt.

`event.outcome` for the actions whose outcome the table gives as "from `result`" is `success` when the entry's `result` is `ok`, `sent`, `succeeded`, `accepted` or `forced`, and `failure` when it is `failed`, `send_failed`, `refused`, `too_old`, `timeout`, `rate_limited` or `not_configured`; the `result` of any other action is ignored. Otherwise it is `failure` for an action whose name ends in `_failed` or `_denied`, is `denied` or `locked_out`, or is a throttle, and else the value in the table. An action missing from the table would have no `event.category` or `event.type` and `event.outcome` `unknown`.

| Action | `event.category` | `event.type` | `event.outcome` |
|---|---|---|---|
| `user.login` | `authentication`, `session` | `start` | `success` |
| `user.login_failed` | `authentication` | `start` | `failure` |
| `user.locked_out` | `authentication` | `start` | `failure` |
| `user.login_throttled` | `authentication` | `start` | `failure` |
| `user.sso_login_failed` | `authentication` | `start` | `failure` |
| `user.logout` | `authentication`, `session` | `end` | `success` |
| `session.revoke` | `session` | `end` | `success` |
| `user.sso_provision` | `iam` | `user`, `creation` | `success` |
| `user.sso_role_synced` | `iam` | `user`, `change` | `success` |
| `user.change_password` | `authentication`, `iam` | `user`, `change` | `success` |
| `user.mfa_enable` | `authentication`, `iam` | `user`, `change` | `success` |
| `user.mfa_disable` | `authentication`, `iam` | `user`, `change` | `success` |
| `user.mfa_backup_codes_regenerated` | `authentication`, `iam` | `user`, `change` | `success` |
| `user.mfa_required` | `authentication` | `info` | `success` |
| `user.mfa_secret_unreadable` | `authentication` | `info` | `failure` |
| `user.reauth_failed` | `authentication` | `info` | `failure` |
| `user.profile_update` | `iam` | `user`, `change` | `success` |
| `user.email_change` | `iam` | `user`, `change` | `success` |
| `user.email_change_notice` | `email` | `info` | from `result`, else `unknown` |
| `user.password_reset_requested` | `authentication` | `info` | from `result`, else `unknown` |
| `user.password_reset_completed` | `authentication`, `iam` | `user`, `change` | `success` |
| `user.password_reset_failed` | `authentication` | `info` | `failure` |
| `source.open` | `file` | `access` | `success` |
| `source.browse` | `file` | `access` | `success` |
| `file.open` | `file` | `access` | `success` |
| `file.follow` | `file` | `access` | `success` |
| `file.download` | `file` | `access` | `success` |
| `folder.download` | `file` | `access` | `success` |
| `file.download_redaction_skipped` | `file` | `access` | `failure` |
| `file.open_denied` | `file` | `access` | `failure` |
| `file.download_denied` | `file` | `access` | `failure` |
| `files.search` | `file` | `access` | `success` |
| `access.denied` | `api` | `access`, `denied` | `failure` |
| `source.create` | `configuration` | `creation` | `success` |
| `source.update` | `configuration` | `change` | `success` |
| `source.delete` | `configuration` | `deletion` | `success` |
| `source.pins_removed` | `configuration` | `deletion` | `success` |
| `source.credential_update` | `configuration` | `change` | `success` |
| `source.agent_token_regenerate` | `configuration` | `change` | `success` |
| `source.pick_folder` | `configuration` | `access` | `success` |
| `rule.create` | `configuration` | `creation` | `success` |
| `rule.update` | `configuration` | `change` | `success` |
| `rule.delete` | `configuration` | `deletion` | `success` |
| `rule.reorder` | `configuration` | `change` | `success` |
| `rule.replace_raw` | `configuration` | `change` | `success` |
| `customer.create` | `configuration` | `creation` | `success` |
| `customer.update` | `configuration` | `change` | `success` |
| `customer.delete` | `configuration` | `deletion` | `success` |
| `folder.create` | `configuration` | `creation` | `success` |
| `folder.update` | `configuration` | `change` | `success` |
| `folder.delete` | `configuration` | `deletion` | `success` |
| `role.create` | `iam` | `admin`, `creation` | `success` |
| `role.update` | `iam` | `admin`, `change` | `success` |
| `role.delete` | `iam` | `admin`, `deletion` | `success` |
| `role_grant.create` | `iam` | `admin`, `creation` | `success` |
| `role_grant.update` | `iam` | `admin`, `change` | `success` |
| `role_grant.delete` | `iam` | `admin`, `deletion` | `success` |
| `group.create` | `iam` | `group`, `creation` | `success` |
| `group.update` | `iam` | `group`, `change` | `success` |
| `group.delete` | `iam` | `group`, `deletion` | `success` |
| `group_grant.create` | `iam` | `group`, `creation` | `success` |
| `group_grant.update` | `iam` | `group`, `change` | `success` |
| `group_grant.delete` | `iam` | `group`, `deletion` | `success` |
| `group_member.add` | `iam` | `group`, `change` | `success` |
| `group_member.remove` | `iam` | `group`, `change` | `success` |
| `user_grant.create` | `iam` | `user`, `creation` | `success` |
| `user_grant.update` | `iam` | `user`, `change` | `success` |
| `user_grant.delete` | `iam` | `user`, `deletion` | `success` |
| `access.temporary_granted` | `iam` | `admin`, `creation` | `success` |
| `access.revoked` | `iam` | `admin`, `deletion` | `success` |
| `access.expired` | `iam` | `admin`, `deletion` | `success` |
| `user.create` | `iam` | `user`, `creation` | `success` |
| `user.update` | `iam` | `user`, `change` | `success` |
| `user.deactivate` | `iam` | `user`, `change` | `success` |
| `user.reset_password` | `iam` | `user`, `change` | `success` |
| `user.password_cleared` | `iam` | `user`, `change` | `success` |
| `sso_provider.create` | `configuration` | `creation` | `success` |
| `sso_provider.update` | `configuration` | `change` | `success` |
| `sso_provider.delete` | `configuration` | `deletion` | `success` |
| `sso_provider.issuer_mismatch` | `configuration` | `info` | `failure` |
| `sso_group_mapping.create` | `iam` | `group`, `creation` | `success` |
| `sso_group_mapping.update` | `iam` | `group`, `change` | `success` |
| `sso_group_mapping.delete` | `iam` | `group`, `deletion` | `success` |
| `severity_pattern.create` | `configuration` | `creation` | `success` |
| `severity_pattern.update` | `configuration` | `change` | `success` |
| `severity_pattern.delete` | `configuration` | `deletion` | `success` |
| `redaction_rule.create` | `configuration` | `creation` | `success` |
| `redaction_rule.update` | `configuration` | `change` | `success` |
| `redaction_rule.delete` | `configuration` | `deletion` | `success` |
| `redaction_override.set` | `configuration` | `change` | `success` |
| `alert.create` | `configuration` | `creation` | `success` |
| `alert.update` | `configuration` | `change` | `success` |
| `alert.delete` | `configuration` | `deletion` | `success` |
| `notification_channel.create` | `configuration` | `creation` | `success` |
| `notification_channel.update` | `configuration` | `change` | `success` |
| `notification_channel.delete` | `configuration` | `deletion` | `success` |
| `notification_channel.content_enabled` | `configuration` | `change` | `success` |
| `notification_channel.test` | `network` | `connection` | from `result`, else `unknown` |
| `alert.test` | `network` | `connection` | from `result`, else `unknown` |
| `alert.delivery_failed` | `network` | `connection` | `failure` |
| `alert.delivery_dropped` | `network` | `info` | `failure` |
| `notification_subscription.create` | `configuration` | `creation` | `success` |
| `notification_subscription.delete` | `configuration` | `deletion` | `success` |
| `notification.delivery_failed` | `network` | `connection` | `failure` |
| `smtp_settings.create` | `configuration` | `creation` | `success` |
| `smtp_settings.update` | `configuration` | `change` | `success` |
| `smtp_settings.delete` | `configuration` | `deletion` | `success` |
| `smtp_settings.test` | `email` | `info` | from `result`, else `unknown` |
| `system_settings.update` | `configuration` | `change` | `success` |
| `system.maintenance_started` | `configuration` | `change` | `success` |
| `system.maintenance_ended` | `configuration` | `change` | `success` |
| `system.upgrade_requested` | `configuration` | `change` | `success` |
| `system.upgrade_succeeded` | `configuration` | `change` | `success` |
| `system.upgrade_rolled_back` | `configuration` | `change` | `failure` |
| `system.upgrade_failed` | `configuration` | `change` | `failure` |
| `monitoring_token.regenerate` | `configuration` | `change` | `success` |
| `config.export` | `configuration` | `access` | `success` |
| `config.import` | `configuration` | `change` | `success` |
| `access_report.generate` | `iam` | `info` | `success` |
| `access_report.explain` | `iam` | `info` | `success` |
| `credential_key.rotate` | `database` | `change` | `success` |
| `database.migrate` | `database` | `change` | from `result`, else `success` |
| `backup.create` | `database` | `access` | from `result`, else `success` |
| `backup.verify` | `database` | `access` | from `result`, else `success` |
| `backup.restore` | `database` | `change` | from `result`, else `success` |
| `agent.upgrade` | `package` | `installation` | from `result`, else `unknown` |
| `agent.upgrade_resume` | `package` | `change` | `success` |
| `agent.connection_replaced` | `network` | `connection` | `success` |
| `audit.view` | `configuration` | `access` | `success` |
| `audit.export` | `configuration` | `access` | `success` |
| `audit.purge` | `database` | `change` | `success` |
| `audit.anchor_recorded` | `database` | `info` | `success` |
| `audit.outbox_rejected` | `database` | `error` | `failure` |
| `audit.integrity_check_failed` | `database` | `error` | `failure` |
| `audit.chain.known_breaks_recorded` | `database` | `change` | `success` |
