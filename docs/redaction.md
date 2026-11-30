# Redaction

Redaction replaces secrets, card numbers and personal data in file content with a marker such as `[redacted: email]` in the viewer, Tail, downloads and alert webhooks. It never changes files on the source.

**Redaction is best effort.** A rule finds only the forms it was written for: a secret split across lines, encoded or in an unexpected format stays in clear, and a rule can replace text that isn't secret. Test rules on real files, and keep access to sources limited: redaction backs up access control, it doesn't replace it.

<!-- private -->
Turn on the rules that fit your logs and check them before you rely on them: redaction is a second line of defence.
<!-- /private -->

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

<!-- private -->
Nobody else sees either page. There is no role or capability that sees the original content while redaction is on.
<!-- /private -->

## Turning it on

**Settings → Redaction** ([keys](configuration.md#settings--redaction)):

- **Redact file content**: on or off (default off, rules kept), with a confirmation.
- **Redact downloads too** (default on): off, downloads carry the original; the viewer, Tail and alerts stay redacted.
- **Say so in the file name** (default on, while downloads are redacted): redacted downloads are named like `app.redacted.log`.

A source is redacted when redaction is on and at least one rule runs there; the page says when only sources with their own rules are.

<!-- private -->
The switch asks for confirmation either way. "Redact downloads too" applies while redaction is on (see Downloads); "Say so in the file name" only counts while downloads are redacted. With no system rule on, only sources with rules of their own are redacted, and the page says so.
<!-- /private -->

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

<!-- private -->
Full detail of the table:

- `card`: numbers of 12 to 19 digits, written together or grouped with spaces or hyphens, that pass the Luhn check and start and are as long as a card brand's numbers (Visa, Mastercard, American Express, Discover, JCB, Diners, UnionPay, Maestro); the marker keeps the last four digits. False positives: long numeric ids that pass the Luhn check and look like a card brand's. IMEIs and millisecond timestamps are left alone.
- `bearer`: as in `Authorization` headers and token logs. False positives: prose where "bearer" is followed directly by a word of 8 or more characters, such as "the bearer certificate".
- `authorization`: the value of the header or key, whatever its scheme (Basic, Digest, a token). False positive: a key named `authorization` whose value isn't a secret, such as `authorization: granted`.
- `secret_kv`: key names holding `password`, `passwd`, `pwd`, `secret`, `token`, `api key`, `access key`, `client secret` or `private key`; `null` and `none` are left alone. Marker from the key's name: `[redacted: password]`, `[redacted: api key]` and so on. False positives: `PWD=/home/user` in shell traces, counters such as `token_count=5`.
- `url_password`: URLs such as `postgres://user:password@host`; the user name stays.
- `private_key`: from the `BEGIN ... PRIVATE KEY` line to its `END` line, or up to 200 lines when the `END` line is missing. The line breaks stay, so line numbers don't move. Certificates aren't redacted.
- `jwt`: `eyJ....eyJ....signature`.
- `email`: nothing of the address is kept; false positives also include other ids written like an address with a domain.
- `ipv4`: false positives are version numbers with four parts (`1.2.3.4`) and parts of OIDs.
- `ipv6`: checked to be valid, so times such as `12:30:45` and MAC addresses are left alone; false positives are hexadecimal ids in colon-separated groups that happen to form a valid IPv6 address.
- `iban`: bank account numbers checked against the country's length and the check digits; nothing of the number is kept; very rare false positives once the check digits are checked.

Built-in rules can be turned on or off in Settings → Redaction and turned off per source.
<!-- /private -->

## Custom rules

Your own regular expressions, for every source (**Settings → Redaction → Custom rules for every source**) or one source (its editor), at most 50 per place:

- **Name**: up to 48 characters, no control characters, `[` or `]`, unique where it lives; used in the marker (`[redacted: order id]`).
- **Pattern (RE2)**: up to 1000 characters of [RE2](https://github.com/google/re2/wiki/Syntax) (no backreferences, lookaround or `\C`); matches within one line, never empty text.
- **Group to replace**: a capture group to replace, keeping the rest of the match; empty replaces the whole match.
- **Longest match (bytes)**: 1–4096; a pattern with a computable longest match must fit. It ensures a value cut by the [line length limit](#what-redaction-doesnt-cover) leaves nothing behind.
- **Notes**.

**Try it on sample text** tests a pattern on typed text only and saves nothing: use made-up values, never real secrets. Rules can be disabled and reordered; overlapping matches merge, the first rule giving the marker.

<!-- private -->
RE2 runs in linear time. "Group to replace" is for example the key before a value. Notes are for yourself. Try it shows what the pattern matches and the redacted result; it never runs on a file. Rules can be turned off without deleting them, and moved up or down. A pattern made only of ASCII characters matches byte by byte, so invalid UTF-8 in a file doesn't stop it. A pattern with other characters matches UTF-8 text; on bytes that aren't valid UTF-8 the server and the push agent can then find slightly different matches.
<!-- /private -->

## A source's rules

The source editor's **Redaction** section lists the **system rules** (one on system-wide can be turned off here; one off system-wide applies nowhere), **this source's own rules** (run after the system rules), and a warning when a push agent can't redact on its host or must be updated first ([Where content is redacted](#where-content-is-redacted)). Changes save at once. Export and import carry a source's own rules and disabled system rules (`redaction_rules`, `redaction_disable`; [bulk-import.md](bulk-import.md)), not the system rules.

<!-- private -->
The section is under Settings → Sources and is saved apart from the rest of the form. A system rule turned off for a source can be turned back on; a rule off system-wide can't be turned on for one source. The update warning is for agents older than 0.7. The rules that run on a source are the system rules that are on and that it doesn't turn off, in their order, then its own rules that are on, in theirs.
<!-- /private -->

## Where content is redacted

- **SSH, SMB, WinRM and local sources**: on the PerchTail server as content arrives; only the redacted copy reaches scratch, browsers or webhooks.
- **Push agents 0.7.0 and later**: on the agent's host, with the same engine and the rules sent with each request; the original never leaves the host. The server only rebuilds archives and ZIPs from redacted content, and rejects an answer not redacted with the rules it sent. A custom rule the agent can't run fails the request, naming the rule.
- **Push agents older than 0.7.0**: no file is read, with or without redaction. Folders can be browsed and alerts skip their files; opening, Tail, downloads, folder ZIPs and archives get 409 "This source's agent must be updated before its files can be read. Ask an administrator to update it from Settings → Agents.", audited as `agent_update_required`. **Settings → Agents** shows **Update required**; [upgrade them by hand](agent-service.md#upgrading-by-hand) once.

<!-- private -->
On the server, content is redacted before it is written to scratch, sent to a browser or queued for a webhook. Agents announce it when they connect (`redaction/1`), and both engines are tested against the same test vectors. Archives are listed and their files read on the host. There is no fallback to the server when a custom rule can't run. Older agents also don't say where links lead (`links/1`). The source editor's Redaction section says the agent must be updated before its files can be read.
<!-- /private -->

## What users see

- Replaced values show as `[redacted: <marker>]`, highlighted, with a count of values redacted in the open file (in Tail, in what the tab holds).
- An unfinished last line shows as `[redacted: incomplete line]` until it ends; a file opened at its end starts at the next whole line.
- A line over 1 MiB keeps its redacted start; the rest becomes `[redacted: line over 1 MiB]`.
- UTF-16 is redacted and shown as UTF-8. Content that turns UTF-16-like part way, or plain ASCII text in UTF-16, is redacted under every reading and shown as bytes; content that turns UTF-32 is cut at that line with `[redacted: unsupported encoding]`. Never less redacted.
- Refused (409, audited): UTF-32 files (`redaction_unsupported_encoding`) and content in a compressed format PerchTail doesn't decompress, judged by its first bytes, such as a rotated `app.log.1` that is really gzip (`redaction_unsupported_format`).
- Archives still open as folders with redacted members; `.gz` files open decompressed and redacted.
- The download button reads **Download (redacted)**.

<!-- private -->
Since no rule can see the whole value of a line still being written, it waits. The encoding is checked again on every line, as content can change encoding part way. From a line of plain text that looks UTF-16, or a line of a UTF-16 file with plain ASCII text in it, to the end of what is read, the content is redacted as bytes and as both UTF-16 readings, and shown as bytes. From a line that looks UTF-32, the rest of what is read isn't shown: the viewer and Tail show what came before it and the marker in its place, which the count of redacted values leaves out. Binary content can look UTF-16 or UTF-32 to these checks: it is then redacted more, or cut short. The unsupported compressed formats are bzip2, xz, zstd, 7z, rar, and gzip or zip content in a file not named as one. `.zip` and `.tar.gz` members open one by one.
<!-- /private -->

## Downloads

While **Redact downloads too** is on, every redacted download carries `X-PerchTail-Redacted: 1` (and `.redacted` in its name with **Say so in the file name**):

- a file, `.gz` file (decompressed) or member is redacted as sent; UTF-16 stays UTF-16; content that turns UTF-32 part way ends with `[redacted: unsupported encoding]`; UTF-32 files, content in a compressed format PerchTail doesn't decompress and `.gz` members that can't be redacted whole get 409;
- a whole `.zip` or `.tar.gz` is rebuilt in its format, hidden members left out and the rest redacted; an unreadable archive gets 403;
- a folder ZIP holds every file redacted, sent one file at a time;
- what can't be redacted is listed with the reason in `REDACTION-SKIPPED.txt`;
- each rebuilt archive logs `archive.rebuild_done` (INFO).

Details per case: [configuration.md](configuration.md#settings--redaction). Off, downloads carry the original content, from push agents too.

<!-- private -->
A single file is redacted with its last line included; the UTF-32 marker takes the place of the rest, and inside an archive or ZIP such a file is listed in `REDACTION-SKIPPED.txt`. In a rebuilt archive, a `.gz` file inside is decompressed, redacted and compressed again under the same name. A folder ZIP treats its `.gz` files and archives the same way; it starts at once and is sent in order, each file fetched and redacted (an archive rebuilt) only when its turn comes and deleted from scratch once it is in the ZIP. `archive.rebuild_done` is logged for each archive rebuilt redacted, downloaded whole or inside a folder ZIP, on the server or from what a push agent redacted, with `source_id`, `path`, `result_bytes` (rebuilt size), `redacted_members`, `skipped_members` and `seconds`.
<!-- /private -->

## Alerts

Alerts query and send only redacted lines (redacted like Tail, on the agent for agents that redact), so a replaced value can't match. Offsets stay those of the original file, and toggling redaction neither restarts a file nor repeats a match. Queued webhook calls are redacted again with the current rules as they go out, and wait while the rules can't run. A file redaction can't read (UTF-32, also from part way through, or a compressed format PerchTail doesn't decompress) waits where it is, logged once as `alert.file_read_failed` until it changes. See [Alerts](admin-guide.md#how-alerts-read-files).

<!-- private -->
This holds for every alert; each hit's `offset` is where its line starts in the original file. Redacting queued calls again means one queued before redaction was turned on doesn't send its lines in clear. The UTF-32 case starts from a line part way through the file. The link is to the administrator guide.
<!-- /private -->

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

<!-- private -->
Nested means archives inside an archive, second level: they aren't redacted as a whole, and a redacted download of the outer archive lists them in `REDACTION-SKIPPED.txt`. UTF-32 content that turns UTF-32 part way is cut short at that line. A compressed stream inside a plain text file is a gzip or xz stream after text lines. The last, unfinished line of a file being written isn't shown in the viewer or Tail. Severity indicators and find can't find a replaced value.
<!-- /private -->

## Audit

- `redaction_rule.create` (values), `redaction_rule.update` (changed fields, old and new), `redaction_rule.delete` (name), `redaction_override.set` (a source turning a system rule off or on); switch changes as `system_settings.update`.
- `file.open`, `file.follow`, `file.download` and `folder.download` carry `"redaction": "applied"` and `"redaction_at": "server"` or `"agent"`; whole archives add `skipped_count`, and `folder.download` (written before the ZIP starts) `file_count`.
- Content cut at UTF-32: `redaction_refused` and `redaction_refused_offset` on `file.open`, `file.follow` and agent-redacted `file.download`; a server-redacted download gets a following `file.download_redaction_skipped` (`"reason": "redaction_unsupported_encoding"`, `offset`). A folder ZIP, when it ends however it ends, gets one `file.download_redaction_skipped` per file or member left out (`path`, `member`, `folder`, `reason`).
- Refusals: `file.open_denied` (`"follow": true` for Tail) or `file.download_denied`, with a reason such as `redaction_unsupported_encoding`, `redaction_unsupported_format` or `redaction_whole_archive`.

The audit log never holds file content. Every event: [audit-events.md](audit-events.md).

<!-- private -->
`skipped_count` counts the files listed in `REDACTION-SKIPPED.txt`; `file_count` the files listed for the ZIP. `redaction_refused_offset` is where the refused rest starts in the file. For a download redacted on the server as it is sent, the refusal is only known once it is sent; likewise what a folder ZIP leaves out is only known as it is sent. audit-events.md lists the reasons. The audit log holds no content, redacted or not.
<!-- /private -->
