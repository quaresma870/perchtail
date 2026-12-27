# Bulk import and export

**Settings → Import / export** (super admins only) creates and updates customers, folders, sources and rules, and creates notification channels, from one YAML file, and exports the configuration in the same format. Start from the [template](examples/perchtail-import.example.yaml) (**Download template**, **Start from template**); **Export current configuration** downloads what PerchTail has now.

## How an import works

1. Paste or **Load a file**, then **Preview**: nothing is written; it lists what would be created or changed, or the problems (**Problems — nothing was imported**) with their place (`customers[0].sources[2].base_path`).
2. Type credentials for SSH, SMB or WinRM sources that have none, or set them later.
3. **Apply**: one transaction, all changes or none.

An import is **idempotent** (credentials in the file are set again, see [Credentials](#credentials)) and **additive**: nothing is ever deleted. At most 1 MB, 5000 sources and 5000 folders per file, with folders nested at most 32 levels deep. YAML aliases (`*name`) aren't accepted: the preview names the line of the first one as a problem, so write repeated parts out.

Matching is by name: a customer by name; a folder by name under the same parent of the same customer; a source by name within its customer, in any folder (a different folder in the file moves it), or among sources with no customer. An existing source's protocol can't change.

## Format

```yaml
version: 1
customers:
  - name: Example Customer
    folders:                  # optional, nested as deep as you like
      - name: production
        folders: [...]
        sources: [...]
    sources: [...]            # sources directly under the customer
sources: [...]                # sources with no customer
notification_channels: [...]  # see Notification channels
```

A source:

| Key | Required | Notes |
|---|---|---|
| `name`, `protocol`, `host` | yes | `protocol`: `ssh`, `smb`, `winrm`, `local` or `agent` |
| `port` | no | protocol default |
| `base_path` | yes, unless `roots` | as in the editor ([Base path](source-setup.md#base-path)); for push agents, trimmed and only refused for control characters |
| `roots` | no | two or more `{label, path}`, up to **Folders per source** (Settings → Source defaults; or an existing source's count); not for agents ([Several folders](source-setup.md#several-folders-in-one-source)) |
| `enabled`, `name_index_enabled` | no | default `true`; the index holds file names, never content |
| `search_indexing_enabled` | no | removed in 0.7: refused; remove it |
| `winrm_scheme` | no | WinRM only: `https` or `http`; default `https` when `port` is absent or 5986, `http` for any other port |
| `tls_ca_pem` | no | WinRM: CA certificate (PEM) of an HTTPS listener |
| `smb_require_signing` | no | SMB only: `false` allows unsigned servers; default: required (new), kept (existing) |
| `smb_encrypt` | no | SMB only: `true` requires SMB 3 encryption; default: server's choice (new), kept (existing) |
| `agent_upgrade_policy` | no | push agents only: `inherit` (default, follows Settings → Agents), `off`, `manual`, `automatic` ([agent upgrades](../agent/README.md#upgrades-from-the-portal)) |
| `credential` | no | SSH, SMB, WinRM: `username` plus `password` or `private_key` (no passphrase) |
| `rules`, `redaction_rules`, `redaction_disable` | no | replace the source's rules, own redaction rules, or turned-off system redaction rules when given; kept when left out |

**Updating an existing source:** except `credential`, `rules`, `redaction_rules`, `redaction_disable`, `smb_require_signing` and `smb_encrypt`, every setting takes the file's value or its default: a disabled source without `enabled: false` is enabled again, and a WinRM source without `tls_ca_pem` loses its CA. Edit an export to keep what's set. The **JEA endpoint** isn't in the file and is kept.

Rules: in order, **last match wins**; `include <pattern>` or `exclude <pattern>`, globs or `re:` regexes; the long form adds a note:

```yaml
rules:
  - include **/*.log
  - exclude **/debug/**
  - type: include
    pattern: re:^access.*\.log$
    notes: access logs
```

Don't quote only the pattern (`exclude "*/secret/**"`): the quotes become part of it and the import refuses it. Quote the whole rule (`- "exclude */secret/**"`) or use the form above. At most 500 rules per source and 1000 characters per pattern (with `re:`); a new source with no rules shows nothing.

Redaction rules replace matching text before it leaves the server; up to 50 per source, each with `name` (≤ 48 characters, shown as `[redacted: <name>]`), an RE2 `pattern`, `max_length` (1–4096 bytes) and optionally `secret_group`, `enabled` (default `true`) and `notes`. A pattern that doesn't compile, matches empty text or can exceed `max_length` is refused. `redaction_disable` names existing system rules (which aren't in the file).

```yaml
redaction_rules:
  - name: order-id
    pattern: \bORD-(\d{9})\b
    secret_group: 1
    max_length: 13
redaction_disable:
  - ipv4
```

Unknown keys (a typo like `base_pth`) are problems, never ignored.

## Notification channels

The export lists every user's [notification channels](admin-guide.md#notification-channels) but the system ones, without what makes them send: never a URL, never a recipient.

```yaml
notification_channels:
  - name: ops hook
    owner: ana              # the owner's username
    kind: webhook           # webhook, email or slack
  - name: team mail
    owner: ana
    kind: email
    include_lines: true     # include_names, include_lines: false when left out; a webhook always sends both
```

On import, a channel is matched by its owner and name and left as it is when it exists. Otherwise it is created for that owner, turned off, with no URL or recipient and on no alert: its owner gives it a URL or recipients and turns it on in **Settings → Notifications**. A `url`, `recipients` or any other key is refused, and so is an owner who isn't a user. An owner already at 100 channels gets no more.

## Credentials

Credentials are **never exported**; re-importing an export keeps them. A source's credential comes from, in order:

1. what you type in the import screen;
2. its `credential` block: inline, or `${env:PERCHTAIL_IMPORT_NAME}`, a server environment variable whose name must start with `PERCHTAIL_IMPORT_` (so no other setting, such as the encryption key, can be read);
3. the credential it already has.

A given credential always replaces the saved one (**credential replaced**, or **credential set** when the source had none); it is never compared, so the preview can't test a credential. Changing `host` or `port` of a source with a saved credential requires a new one, so it never goes to another host. Treat a file with inline passwords as the passwords: prefer env references or typing, and don't commit it.

## What isn't covered

- Push-agent enrollment tokens: generate them after importing.
- A WinRM source's **JEA endpoint**: kept on existing sources; a new one uses WinRS until you set it. Set it again after copying to another instance ([read-only JEA endpoint](examples/jea/README.md)).
- Roles, grants, users, SSO, system settings, severity indicators and alerts; notification channels' URLs and recipients.

## Audit

Each customer, folder, source and notification channel created or changed gets an audit entry with `"via": "import"`, plus one `config.import` with the totals. Exports: `config.export`.
