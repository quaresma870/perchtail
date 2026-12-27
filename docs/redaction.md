# Redaction

Redaction replaces secrets, card numbers and personal data in file content with a marker such as `[redacted: email]` in the viewer, Tail, downloads and alert notifications. It never changes files on the source.

**Redaction is best effort.** A rule finds only the forms it was written for: a secret split across lines, encoded or in an unexpected format stays in clear, and a rule can replace text that isn't secret. Test rules on real files, and keep access to sources limited: redaction backs up access control, it doesn't replace it.

## Contents

- [Who configures it](#who-configures-it)
- [Turning it on](#turning-it-on)
- [Built-in rules](#built-in-rules)
- [Custom rules](#custom-rules)
- [A source's rules](#a-sources-rules)
- [Where content is redacted](#where-content-is-redacted)
- [What users see](#what-users-see)
- [Downloads](#downloads)
- [Alerts](#alerts)
- [What redaction doesn't cover](#what-redaction-doesnt-cover)
- [Audit](#audit)

## Who configures it

Only super admins (**Settings → Redaction** and the **Redaction** section of each source); the API refuses everyone else, `manage_system_settings` and `manage_rules` included. Changes are audited. Redaction applies to every user, super admins included.

## Turning it on

**Settings → Redaction** ([keys](configuration.md#settings--redaction)):

- **Redact file content**: on or off (default off, rules kept), with a confirmation.
- **Redact downloads too** (default on): off, downloads carry the original; the viewer, Tail and alerts stay redacted.
- **Say so in the file name** (default on, while downloads are redacted): redacted downloads are named like `app.redacted.log`.

A source is redacted when redaction is on and at least one rule runs there; the page says when only sources with their own rules are.

## Built-in rules

Eleven rules, all off on a new install; one turned on applies to every source unless the source turns it off. They can't be changed or deleted.

| Rule | Replaces | Marker | False positives |
|---|---|---|---|
| `card` | Luhn-valid card numbers of known brands, 12–19 digits, plain or grouped | `[redacted: card ****1234]` | Long Luhn-valid ids (about 1 in 10 16-digit ids starting with 4) |
| `bearer` | The token after `Bearer` (8+ characters) | `[redacted: token]` | "bearer" followed by a long word |
| `authorization` | `Authorization` / `Proxy-Authorization` values, any scheme | `[redacted: authorization]` | Non-secret values such as `granted` |
| `secret_kv` | Values of `password`, `passwd`, `pwd`, `secret`, `token`, `api key`, `access key`, `client secret` or `private key` names (`key=value`, `key: value`) | `[redacted: <key name>]` | `PWD=/home/user`, `token_count=5` |
| `url_password` | The password in `scheme://user:password@host` | `[redacted: password]` | Rare |
| `private_key` | PEM private keys, line breaks kept | `[redacted: private key]` | Almost none |
| `jwt` | JSON Web Tokens | `[redacted: jwt]` | Very rare |
| `email` | Email addresses | `[redacted: email]` | `user@host.domain` in SSH logs |
| `ipv4` | IPv4 addresses | `[redacted: ip]` | Four-part versions, OIDs |
| `ipv6` | Valid IPv6 addresses | `[redacted: ip]` | Hex ids that form a valid address |
| `iban` | IBANs, length and check digits verified | `[redacted: iban]` | Very rare |

## Custom rules

Your own regular expressions, for every source (**Settings → Redaction → Custom rules for every source**) or one source (its editor), at most 50 per place:

- **Name**: up to 48 characters, no control characters, `[` or `]`, unique where it lives; used in the marker (`[redacted: order id]`).
- **Pattern (RE2)**: up to 1000 characters of [RE2](https://github.com/google/re2/wiki/Syntax) (no backreferences, lookaround or `\C`); matches within one line, never empty text.
- **Group to replace**: a capture group to replace, keeping the rest of the match; empty replaces the whole match.
- **Longest match (bytes)**: 1–4096; a pattern with a computable longest match must fit. It ensures a value cut by the [line length limit](#what-redaction-doesnt-cover) leaves nothing behind.
- **Notes**.

**Try it on sample text** tests a pattern on typed text only and saves nothing: use made-up values, never real secrets. Rules can be disabled and reordered; overlapping matches merge, the first rule giving the marker.

## A source's rules

The source editor's **Redaction** section lists the **system rules** (one on system-wide can be turned off here; one off system-wide applies nowhere), **this source's own rules** (run after the system rules), and a warning when a push agent can't redact on its host or must be updated first ([Where content is redacted](#where-content-is-redacted)). Changes save at once. Export and import carry a source's own rules and disabled system rules (`redaction_rules`, `redaction_disable`; [bulk-import.md](bulk-import.md)), not the system rules.

## Where content is redacted

- **SSH, SMB, WinRM and local sources**: on the PerchTail server as content arrives; only the redacted copy reaches scratch, browsers or notifications.
- **Push agents 0.7.0 and later**: on the agent's host, with the same engine and the rules sent with each request; the original never leaves the host. The server only rebuilds archives and ZIPs from redacted content, and rejects an answer not redacted with the rules it sent or not by the same version of the redaction engine as the server's, which the agent names in each answer from 1.1.0; such an answer is never shown, and the request fails with "The content couldn't be redacted on the agent, so it isn't shown". PerchTail trusts the agent's binary to apply the rules; [upgrade the agents](upgrade.md#upgrading-push-agents) with the server. A custom rule the agent can't run fails the request, naming the rule.
- **Push agents from 0.7.0 to 1.0.x, on a 1.1.0 server**: they don't name the engine version, so content from a source with redaction on isn't shown until the agent is upgraded. Sources without redaction aren't affected.
- **Push agents older than 0.7.0**: no file is read, with or without redaction. Folders can be browsed and alerts skip their files; opening, Tail, downloads, folder ZIPs and archives get 409 "This source's agent must be updated before its files can be read. Ask an administrator to update it from Settings → Agents.", audited as `agent_update_required`. **Settings → Agents** shows **Update required**; [upgrade them by hand](agent-service.md#upgrading-by-hand) once.

## What users see

- Replaced values show as `[redacted: <marker>]`, highlighted, with a count of values redacted in the open file (in Tail, in what the tab holds).
- An unfinished last line shows as `[redacted: incomplete line]` until it ends; a file opened at its end starts at the next whole line.
- A line over 1 MiB keeps its redacted start; the rest becomes `[redacted: line over 1 MiB]`.
- UTF-16 is redacted and shown as UTF-8. Content that turns UTF-16-like part way, or plain ASCII text in UTF-16, is redacted under every reading and shown as bytes; content that turns UTF-32 is cut at that line with `[redacted: unsupported encoding]`. Never less redacted.
- Refused (409, audited): UTF-32 files (`redaction_unsupported_encoding`) and content in a compressed format PerchTail doesn't decompress, judged by its first bytes, such as a rotated `app.log.1` that is really gzip (`redaction_unsupported_format`).
- Archives still open as folders with redacted members; `.gz` files open decompressed and redacted.
- The download button reads **Download (redacted)**.

## Downloads

While **Redact downloads too** is on, every redacted download carries `X-PerchTail-Redacted: 1` (and `.redacted` in its name with **Say so in the file name**):

- a file, `.gz` file (decompressed) or member is redacted as sent; UTF-16 stays UTF-16; content that turns UTF-32 part way ends with `[redacted: unsupported encoding]`; UTF-32 files, content in a compressed format PerchTail doesn't decompress and `.gz` members that can't be redacted whole get 409;
- a whole `.zip` or `.tar.gz` is rebuilt in its format, hidden members left out and the rest redacted; an unreadable archive gets 403;
- a folder ZIP holds every file redacted, sent one file at a time, all with the same rules: when the rules that apply to downloads from the source change while it is sent, or start or stop applying, it ends there, incomplete, and downloading it again uses the new ones;
- what can't be redacted is listed with the reason in `REDACTION-SKIPPED.txt`;
- each rebuilt archive logs `archive.rebuild_done` (INFO).

Details per case: [configuration.md](configuration.md#settings--redaction). Off, downloads carry the original content, from push agents too.

## Alerts

Alerts query and send only redacted lines (redacted like Tail, on the agent for agents that redact), so a replaced value can't match. Offsets stay those of the original file, and toggling redaction neither restarts a file nor repeats a match. Queued notifications are redacted again with the current rules as they go out, and wait while the rules can't run. A file redaction can't read (UTF-32, also from part way through, or a compressed format PerchTail doesn't decompress) waits where it is, logged once as `alert.file_read_failed` until it changes. See [Alerts](admin-guide.md#how-alerts-read-files).

## What redaction doesn't cover

- **File, folder and member names**, anywhere (explorer, search, downloads, audit log).
- **Encrypted members**, **symlinks in a `.zip`** and **unsupported zip methods** (such as Deflate64): left out of redacted downloads, listed in `REDACTION-SKIPPED.txt`.
- **Nested archives**: not expanded, not openable while redaction is on (403), left out of redacted downloads of the outer archive; from a push agent the outer archive can't be downloaded while downloads are redacted.
- **UTF-32** and **content in a compressed format PerchTail doesn't decompress**: refused, and left out of redacted archives and ZIPs.
- **A compressed stream inside a text file** is redacted as bytes, so values in it aren't found.
- **Files over `MAX_DECOMPRESSED_MB`** decompressed are left out of redacted archives and ZIPs.
- **A `.tar.gz` over 50,000 entries** lists only the first 50,000 and can't be downloaded whole while downloads are redacted.
- **Values split across lines** (all rules but private keys match within a line), and the unfinished last line until it ends (downloads treat end of file as end of line).
- **Severity indicators and find** run in the browser on redacted content.

## Audit

- `redaction_rule.create` (values), `redaction_rule.update` (changed fields, old and new), `redaction_rule.delete` (name), `redaction_override.set` (a source turning a system rule off or on); switch changes as `system_settings.update`.
- `file.open`, `file.follow`, `file.download` and `folder.download` carry `"redaction": "applied"` and `"redaction_at": "server"` or `"agent"`; whole archives add `skipped_count`, and `folder.download` (written before the ZIP starts) `file_count`.
- Content cut at UTF-32: `redaction_refused` and `redaction_refused_offset` on `file.open`, `file.follow` and agent-redacted `file.download`; a server-redacted download gets a following `file.download_redaction_skipped` (`"reason": "redaction_unsupported_encoding"`, `offset`). A folder ZIP, when it ends however it ends, gets one `file.download_redaction_skipped` per file or member left out (`path`, `member`, `folder`, `reason`), a file the rules stopped showing meanwhile included (`hidden_by_rules`); one that ends because access was lost gets a `file.download_denied` (`access_ended`), and so does one that ends because the redaction rules (`redaction_rules_changed`) or the source's connection settings (`source_changed`) changed.
- Refusals: `file.open_denied` (`"follow": true` for Tail) or `file.download_denied`, with a reason such as `redaction_unsupported_encoding`, `redaction_unsupported_format` or `redaction_whole_archive`.

The audit log never holds file content. Every event: [audit-events.md](audit-events.md).

