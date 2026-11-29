# Bulk import and export

**Settings → Import / export** (super admins only) creates and updates customers, folders, sources and rules from one YAML file, and exports the configuration in the same format. Start from the [template](examples/perchtail-import.example.yaml) (**Download template**, **Start from template**); **Export current configuration** downloads what PerchTail has now.

<!-- private -->
Uses: setting up many sources at once, keeping the configuration in version control, or copying it between PerchTail instances. The import screen also offers the template.
<!-- /private -->

## How an import works

1. Paste or **Load a file**, then **Preview**: nothing is written; it lists what would be created or changed, or the problems (**Problems — nothing was imported**) with their place (`customers[0].sources[2].base_path`).
2. Type credentials for SSH, SMB or WinRM sources that have none, or set them later.
3. **Apply**: one transaction, all changes or none.

An import is **idempotent** (credentials in the file are set again, see [Credentials](#credentials)) and **additive**: nothing is ever deleted. At most 1 MB and 5000 sources per file.

<!-- private -->
The preview lists every customer, folder and source the file would create or change, and what changes. Credentials missing are those neither in the file nor saved; leaving them blank means setting them later in each source's settings. The Apply button shows how many changes. Idempotent: importing the same file again changes nothing, except the credentials. Additive: customers, folders and sources the file doesn't mention are left as they are.
<!-- /private -->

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

<!-- private -->
Table details shortened above: a push-agent source's `base_path` is checked the same way in the source editor too. `roots` reads several folders; for an existing source that already has more than the limit, as many as it has. `search_indexing_enabled` was removed with the content index: a file that sets it is refused (a problem at `...search_indexing_enabled`, nothing imported). `tls_ca_pem` is for a listener whose certificate comes from an internal CA or is self-signed, as **CA certificate** in the source editor. `smb_require_signing` is **Require signing** in the editor and lets the source connect to a server that doesn't sign its messages. `smb_encrypt` is **Encrypt**, asks for SMB 3 encryption and refuses a server that can't encrypt.
<!-- /private -->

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

<!-- private -->
"Last match wins" holds everywhere in PerchTail. In an inline list such as `rules: [include **/*, exclude "*/secret/**"]` each item is a single string, so a quoted pattern would never match. The limits are the rule editor's; the import refuses more.
<!-- /private -->

Redaction rules replace matching text before it leaves the server; up to 50 per source, each with `name` (≤ 48 characters, shown as `[redacted: <name>]`), an RE2 `pattern`, `max_length` (1–4096 bytes) and optionally `secret_group`, `enabled` (default `true`) and `notes`. A pattern that doesn't compile, matches empty text or can exceed `max_length` is refused. `redaction_disable` names existing system rules (which aren't in the file).

<!-- private -->
`max_length` is the longest match the rule can make, in bytes. `secret_group` is the capture group replaced instead of the whole match. They're checked as when they're saved one by one; such a pattern is reported as a problem.
<!-- /private -->

```yaml
redaction_rules:
  - name: msisdn
    pattern: \b(?:\+?255)(\d{9})\b
    secret_group: 1
    max_length: 13
redaction_disable:
  - ipv4
```

Unknown keys (a typo like `base_pth`) are problems, never ignored.

## Credentials

Credentials are **never exported**; re-importing an export keeps them. A source's credential comes from, in order:

1. what you type in the import screen;
2. its `credential` block: inline, or `${env:PERCHTAIL_IMPORT_NAME}`, a server environment variable whose name must start with `PERCHTAIL_IMPORT_` (so no other setting, such as the encryption key, can be read);
3. the credential it already has.

A given credential always replaces the saved one (**credential replaced**, or **credential set** when the source had none); it is never compared, so the preview can't test a credential. Changing `host` or `port` of a source with a saved credential requires a new one, so it never goes to another host. Treat a file with inline passwords as the passwords: prefer env references or typing, and don't commit it.

<!-- private -->
A credential given for an existing source can be typed or in the file; importing a file with credentials again replaces them again. Without a new credential on a host or port change, the import is refused.
<!-- /private -->

## What isn't covered

- Push-agent enrollment tokens: generate them after importing.
- A WinRM source's **JEA endpoint**: kept on existing sources; a new one uses WinRS until you set it. Set it again after copying to another instance ([read-only JEA endpoint](examples/jea/README.md)).
- Roles, grants, users, SSO, system settings, severity indicators and alerts.

<!-- private -->
Tokens are generated on the source's page. The JEA endpoint isn't exported and the import has no key for it; set **JEA endpoint** in the source editor, on each WinRM source that uses it.
<!-- /private -->

## Audit

Each customer, folder and source created or changed gets an audit entry with `"via": "import"`, plus one `config.import` with the totals. Exports: `config.export`.
