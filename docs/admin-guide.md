# Administrator guide

For the people who set PerchTail up and run it: customers, folders, sources and rules, roles and users, single sign-on, the audit log, alerts, the file-name index, source checks and redaction.

Related guides: [User guide](user-guide.md), [Configuration](configuration.md), [Upgrading](upgrade.md), [Backup and restore](backup-and-restore.md), [Push agent as a service](agent-service.md), the [agent README](../agent/README.md), [Troubleshooting](troubleshooting.md), [Preparing a source server](source-setup.md), [SSO setup](sso-setup.md), [Bulk import and export](bulk-import.md) and [Monitoring](monitoring.md).

<!-- private -->
- The User guide covers signing in, the explorer, the viewer, Tail, downloads and My profile; Configuration covers the environment variables and the system settings on the Settings pages.
<!-- /private -->

## Contents

- [The Settings pages](#the-settings-pages)
- [Customers and folders](#customers-and-folders)
- [Sources](#sources)
- [Rules](#rules)
- [Roles and capabilities](#roles-and-capabilities)
- [Users](#users)
- [Access review](#access-review)
- [Single sign-on](#single-sign-on)
- [Email](#email)
- [Audit log](#audit-log)
- [Alerts](#alerts)
- [File-name index](#file-name-index)
- [Background source checks and statuses](#background-source-checks-and-statuses)
- [Agents](#agents)
- [Severity indicators](#severity-indicators)
- [Redaction](#redaction)

## The Settings pages

**Settings** in the top bar opens a sidebar of pages in five sections. Each page appears only to the roles below:

| Section | Page | Shown to |
|---|---|---|
| Sources | **Sources** | everyone |
| Sources | **Folders**, **Agents** | roles with **Create new sources** |
| Sources | **Source defaults** | roles with **Manage system settings (feature toggles)** |
| Access | **Users** | roles with **Manage users** |
| Access | **Roles**, **Groups** | roles with **Manage roles** |
| Access | **Temporary access** | roles with **Manage users** |
| Access | **Single sign-on** | roles with **Manage SSO settings** |
| Access | **Sign-in security** | roles with **Manage system settings (feature toggles)** |
| Content | **Redaction** | super admins |
| Content | **Severity indicators**, **Explorer and limits** | roles with **Manage system settings (feature toggles)** |
| Operations | **Alerts**, **Backups and updates**, **Monitoring** | roles with **Manage system settings (feature toggles)** |
| Operations | **Email**, **Import / export** | super admins |
| Audit | **Audit log** | roles with **View audit log**, while the **Audit log** switch is on; and roles with **Manage system settings (feature toggles)**, which see the audit log's settings below the log |
| Audit | **Access review** | roles with **View access report** |

A super admin sees every page. [Configuration](configuration.md#system-settings) describes each setting.

Each page has a **Help** button next to its title: it opens the page's part of these guides in a panel on the right (a link to another part opens it in the panel, **Open in Help** opens the Help page of the user menu in a new browser tab, **Close** or Escape closes it). The panel never leaves the page, so a form being filled in stays as it is. Drag its left edge to make it wider or narrower (or focus the edge and use the arrow keys, Home and End); the width is remembered in this browser, and a double click on the edge goes back to the default. On a window narrower than 800 pixels the panel takes the whole window. A page whose part of the guides your role doesn't cover has no button.

Problems only the operator can fix are shown at the top of some pages to those with **Manage system settings (feature toggles)**, each with a button. The system settings pages are **Source defaults**, **Sign-in security**, **Explorer and limits**, **Alerts**, **Backups and updates** and **Monitoring**.

| Problem | Shown on | Button |
|---|---|---|
| A weak `CREDENTIAL_ENCRYPTION_KEY` | every system settings page, **Sources**, **Users**, **Roles** | **How to rotate** |
| A PostgreSQL connection that doesn't verify the server's certificate | every system settings page, **Sources**, **Users**, **Roles** | **How to fix** |
| **Require MFA for local accounts** off | **Sign-in security** | **Go to the setting**, which moves to the switch, for a super admin; **How to fix** for anyone else, who can't change it |
| Sources using WinRM, which is deprecated | **Sources** | **How to move** |

The first two are marked as critical. The other buttons open the part of the guides that explains the fix in the help panel; a role that can't read it gets no button.

<!-- private -->
- On a screen narrower than 768 pixels the sidebar is a list at the top of the page. A section with no page for the person isn't shown.
- While the **Audit log** switch is off, the **Audit log** page shows a super admin only its settings.
- Configuration describes each setting of Source defaults, Sign-in security, Redaction, Explorer and limits, Alerts, Backups and updates, Monitoring and Audit log.
- The address of the former System page (`#/settings/system`) opens **Settings → Explorer and limits**.
<!-- /private -->

## Customers and folders

A customer is the top level, for example one client or one environment. Folders group a customer's sources, nest as deep as needed, and only serve to organise and to grant access: they are not hosts.

Only a super admin creates customers: in **Settings → Sources → + Add source**, pick **+ Create new customer…** in **Customer**. There is no page to rename or delete a customer.

A role sees only the customers and folders its grants reach; any other answers as if it didn't exist, and the refusal is audited. Super admins see everything.

**Settings → Folders** shows one customer at a time:

- **+ New folder** adds a folder at the top level or inside another (**Inside**); each folder has **Rename**, **Move**, **+ Subfolder** and **Delete**.
- Drag a folder or a source onto a folder to move it, or onto **Top level of …** to take it out of its folder.
- A folder can be deleted only when it holds no subfolders and no sources.

A source in a folder always belongs to that folder's customer: saving one whose folder belongs to another customer, or with no customer, is refused ("folder_id must belong to customer_id").

Adding, renaming, moving and deleting folders needs **Create new sources** and `manage_source` (see [Moving never widens access](#moving-never-widens-access)). Deleting a folder or a customer deletes every grant scoped to it and the alerts scoped to it; each temporary grant still active is audited as `access.revoked` with the reason `scope_deleted`.

<!-- private -->
- Customer and folder names are information of each customer, hence the reach rule. A role reaches: a customer with a grant on it, on one of its folders or on one of its sources; every folder of a customer with a customer grant; a folder with a grant and every folder below it; and the folders on the path to a source with a grant. Any grant holding at least one capability counts, whatever those capabilities are.
- Settings → Folders: pick the customer in **Customer**; the page shows its folders and the sources inside them. A folder can't be moved into itself or below itself.
- A folder can also be created from the source editor with **+ Create new folder…** in the **Folder** list.
- The folder/customer rule exists so a source can't sit in a folder while escaping its customer's grants. Upgrading to 0.7.0 gave the sources saved that way before the folder's customer ([Upgrading to 0.7.0](upgrade.md#upgrading-to-070)).
- The grants deleted with a folder or customer are role, group, user and temporary grants.
<!-- /private -->

## Sources

A source is one host and how to reach it: a push agent, SSH/SFTP, SMB, WinRM (deprecated), or a local directory on the PerchTail host. [Preparing a source server](source-setup.md) helps you [choose between them](source-setup.md#choosing-how-to-reach-a-host), explains what each protocol needs on the server, how to [move a WinRM source](source-setup.md#moving-a-winrm-source), the **Base path** field, several folders in one source, and the **Browse…** folder picker.

**Settings → Sources** lists the sources you can view, with a filter box, the **Protocol**, **Status** and credential-age lists, and sortable columns.

- **+ Add source** opens the source editor.
- A source's name opens its page: details, **Browse**, **Test connection** (with `manage_source`), **Edit**, the file-name index's **File names** line, the agent enrollment token for push-agent sources, and its rules.
- **Edit** and **Delete** need **Create new sources** and `manage_source` on that source.
- **Update credentials** sets one new username and password, or SSH key, on up to 200 ticked sources. With **Test the new credential on each source first and update only where it works** (ticked by default), a source the new credential can't reach keeps its old one. Each updated source is audited as `source.credential_update`, without the secret.

**Enabled** in the source editor turns a source off without deleting it: nothing can be listed, opened, followed, downloaded or checked on it, whatever the user's grants (409 `source_disabled`).

Changing a source's host, port, base path or folders makes its rules apply to whatever is at the new location: check that they still match. It also clears the source's file-name index, the alerts' positions in its files and its status.

<!-- private -->
- The list shows each source's customer and folder, protocol, status, credential age and number of rules; click a column header to sort.
- A new source opens on its own page when it's saved.
- **Update credentials**: each source keeps its own encrypted copy and is saved on its own, so one that fails doesn't undo the others. The popup says how many sources were updated, failed and skipped, with the reason for each one not updated: a source without a credential (push agent, local) is skipped, and so is one on which your role lacks `manage_source`, shown only by its number as "Not found" and recorded in the audit log as `access.denied`.
- A disabled source keeps its configuration, but it leaves the Viewer and open tabs from it close. Because of the 409 code, the viewer offers no **Try again**, and a tab following a file from it stops Tail.
<!-- /private -->

### Archives and large folders

These limits decide what the explorer lists and what can be downloaded; the [User guide](user-guide.md#archives) describes what users see.

- **Open from the end above** (**Settings → Explorer and limits**, **Limits** card, 50 MB by default): a bigger file opens in the viewer at its last 1 MB, without copying the whole file to scratch; users load the rest with **Load earlier** or **Load whole file**. `.gz` files and files inside archives always open whole. `0` opens every file whole. Lower it where a whole copy is slow (WinRM), raise it if users mostly need whole files.
- **Listings and downloads at once**, **At once on one source** and **Downloads per user** (same card, 32, 8 and 2 by default, at most 32, 16 and 8) bound the work on the sources; a request over a limit is answered "busy", with **Try again**. Downloads and folder ZIPs never take a source's last slot, so listings, opens and Tail keep working.
- **Entries per listing** (same card, 5000 by default): a folder or an archive lists at most that many entries, folders first, with "Showing the first N entries; narrow with the search." When the source cut the listing itself (a push agent lists at most 50,000 entries of a folder): "The source listed only part of this folder; showing the N entries it listed."
- A `.tar.gz` or `.tgz` is read only up to its first 50,000 entries and 8 MiB of names; a bigger one lists its first entries ("This archive has more entries than were read; showing the N read.") and its members past them can't be opened. Split such archives.
- A `.zip` with more than 50,000 entries can't be read (409 `archive_unreadable`, audited). Split such archives.
- An encrypted `.zip` member, or one compressed with a method PerchTail can't read, answers "This archive member is encrypted or compressed with a method PerchTail can't read, so it can't be opened.", audited as `file.open_denied` or `file.download_denied` with the reason `member_encrypted` or `member_unsupported_compression`.
- A damaged archive, or one that isn't really an archive, answers "This archive can't be read: it is damaged, or it isn't really a .zip or .tar.gz file."; a bad `.gz` file "This compressed file can't be read: it is damaged, or it isn't really a .gz file." Both are 409 `archive_unreadable`, audited with the reason `archive_unreadable`. On SSH, SMB and WinRM sources, a `.zip` that changes size while it is read gets the same answer; try again once the file is stable.
- A folder ZIP is refused before it starts with "This folder has more entries than a ZIP can list; narrow it to a subfolder" (reason `listing_truncated`) or "This folder is nested too deeply for a ZIP; narrow it to a subfolder" (`too_deep`, 32 levels or more), both audited as `file.download_denied`, and with a message naming its size and the limit when its files add up to more than `MAX_FETCH_MB`.

<!-- private -->
- Open from the end: the last 1 MB is read with ranged reads, as Tail does. With `0`, the warning shows above 200 MB.
- Downloads and folder ZIPs never take the last slot of a source nor the last one in all (when that limit is 2 or more). The explorer and the viewer offer **Try again** on "busy".
- `.tar.gz`: read in one pass; the 50,000 count files, folders and links together. The cut-short message shows unless the entries read fill **Entries per listing**. Past the limit, a download of the whole archive is refused when the source has an exclude rule, and a redacted download of it is refused. An archive with more than 1 MiB of headers for one entry, or of global headers in all, can't be read.
- `.zip` over 50,000 entries (files and folders together): refused before its index is loaded, as a damaged archive is ("This archive can't be read…"), when it is expanded and when a file inside it is opened or downloaded, also on a push agent.
- Encrypted member on a push agent that reads archives on its host (every agent from 0.7, with or without redaction): the same answer; a member compressed with a method the agent can't read gets the source's generic error.
- Unreadable archive: it can't be expanded and its files can't be opened or downloaded; the audit entry (`file.open_denied` or `file.download_denied`) is for a file inside it. On a push agent that lists and reads archives on its host (every agent from 0.7, with or without redaction), the agent says it can't read them, and the answer is the same. A `.tar.gz` that ends before its first whole file once decompressed (a few bytes, nothing at all, or only headers such as a long file name or a global header) can't be read either; one that holds only its end-of-archive blocks is an empty archive. A `.zip` whose index is intact but one of its files is damaged still expands, and only that file is refused. A `.zip` changing size (still being written, rotated or replaced) logs the error type `RemoteFileChangedError` in `archive.unreadable`.
- Folder ZIP: `listing_truncated` is when the source cut a folder's listing short (a push agent lists at most 50,000 entries of a folder); `too_deep` when there is a visible folder 32 or more levels below the folder being zipped.
<!-- /private -->

### The built-in application-log source

PerchTail creates one system source on first start, **PerchTail application logs**, marked **system**. It reads PerchTail's own log directory (`LOG_DIR`) with one include rule, `**/*`. Only super admins reach it: no grant gives access to it, it can't be edited, moved or deleted, and alerts can't watch it.

<!-- private -->
- It reads `LOG_DIR` on the PerchTail host. No grant, however broad, gives access to it. Its rules can't be edited either.
<!-- /private -->

## Rules

Rules decide which files and folders of a source are visible. They are edited on the source's page (**Settings → Sources**, then the source's name), with `manage_rules` on the source; `view` can read them there.

- Each rule is an **include** or an **exclude** with a pattern: a glob, or with `re:` a regular expression, for example `re:^access.*\.log$`.
- Patterns match the path relative to the base path, for example `iis/W3SVC1/u_ex2611.log`; for a source with several folders, the path starts with the folder's label.
- In a glob, `*` matches within one folder, `?` one character, `**/` any number of folders (`**/*.log` matches `app.log` and `var/log/app.log`), and `**` on its own anything. A glob must match the whole path; a regular expression matches anywhere unless anchored with `^` and `$`. Rules use RE2: backreferences and lookaround are refused when you save.
- Rules are evaluated in order and the **last matching rule wins**. A path no rule matches is hidden, and a source with **zero rules shows nothing**.
- Include rules ignore letter case on SMB and WinRM sources and on push agents running on Windows, and respect it elsewhere. Exclude rules ignore letter case on every source.
- Links are judged by where they lead: on SSH, local and push-agent sources, a symlink (or a Windows junction) is listed and read only when both its own path and its target are visible and the target is inside the base path. Otherwise it answers as if it didn't exist, audited with the reason `link_target_hidden`. SMB and WinRM sources never follow links.
- A file or folder whose name contains a control character (a newline, a tab) is never listed.
- A source has at most 500 rules, and a pattern (with its `re:` prefix) at most 1000 characters. Rules saved before these limits keep working, but can't be changed or re-applied until they fit.

A folder is shown only if some file below it could be visible. To hide a whole folder reliably, use a glob exclude such as `secret/**`. See [Preparing a source server](source-setup.md#principles-that-apply-to-every-protocol).

The **Rules** card has two modes:

- **Rows**: one row per rule, with ▲ and ▼ to reorder, the type, the pattern, optional notes and **Delete**; **Add rule** appends a rule.
- **Raw text**: one rule per line, top to bottom; `!` starts an exclude, `re:` a regular expression, and blank lines and lines starting with `#` are ignored. **Apply** replaces every rule of the source; a bad line refuses the whole text. Notes are not kept.

For example, this shows every `.log` file except those under `secret/`, and still shows `secret/public.log`:

```text
**/*.log
!secret/**
secret/public.log
```

Every rule change is audited. A change that hides files removes their names from the file-name index at once.

<!-- private -->
- The source's page warns about a source with zero rules, and **Browse** stays disabled until there is a rule.
- Include rules follow the source's filesystem. Exclude rules, glob and `re:` alike, ignore letter case, so `secret/**` also hides `SECRET/` and `Secret/` on SSH, local and Linux-agent sources.
- Links: this holds for a link anywhere on the path, a folder above the file included. A link to a file or folder the rules hide, or out of the base path, is left out of listings, and opening, Tail or downloading it answers as if it didn't exist. A link to a visible file, such as `current.log` to today's log, keeps working. SMB and WinRM sources never follow a link or a junction.
- The limits apply in the rows, the raw text and a YAML import alike. For rules saved before these limits: a source that already has more than 500 rules can't get another until some are deleted, any change in the rows to a rule whose pattern is longer is refused until its pattern is shortened (it can still be moved or deleted), and raw text or an import that keeps them is refused.
- The source-setup section linked explains how folders, archives and links are handled.
- **Add rule** appends at the end. Raw text shows the whole chain as text; a bad line leaves the rules as they were, and applying replaces the rules without notes.
<!-- /private -->

## Roles and capabilities

A role is a set of global capabilities plus access grants; each user has exactly one role. **Settings → Roles** has **+ New role**, and **Edit**, **Duplicate** and **Delete** on each row (no **Delete** on built-in roles).

The role editor has **Name**; **Super-admin (bypasses all grants, reaches system sources)**, which only a super admin can turn on or off; **Global capabilities**, one switch each; and, once the role is saved, **Access grants**: pick a scope type (**Customer**, **Folder** or **Source**), a target and capabilities, then **Add grant**. Grants are saved at once; to change one, remove it and add it again. A role holds at most one grant per scope, and a grant needs at least one capability. A role with no grants can't see any source.

<!-- private -->
- A grant saved without any capability before 0.7.0 gives nothing, not even a view of the customer or folder names.
<!-- /private -->

### Global capabilities

| On screen | Key | What it allows |
|---|---|---|
| **Create new sources** | `create_source` | **Settings → Folders** and **Settings → Agents**. With `manage_source` where it applies: add, edit, move and delete sources, add, rename, move and delete folders, rename and delete customers, change credentials in bulk, regenerate agent tokens, use **Browse…** with a saved credential, and upgrade push agents. |
| **Manage users** | `manage_users` | **Settings → Users**: create users, change their role, name and email, reset passwords, deactivate and reactivate. Also group members, each user's own grants (see [Groups and a user's own grants](#groups-and-a-users-own-grants)) and [temporary access](#temporary-access). |
| **Manage roles** | `manage_roles` | **Settings → Roles** and **Settings → Groups**: roles, groups and their grants. Short of super admin, only those within your own access (see [Delegated administrators](#delegated-administrators)). |
| **Manage SSO settings** | `manage_sso` | **Settings → Single sign-on**: the OIDC provider and the group-to-role mappings. With **Manage roles**, also which identity provider group fills a group (see [Groups filled by the identity provider](#groups-filled-by-the-identity-provider)). |
| **Manage system settings (feature toggles)** | `manage_system_settings` | **Settings → Source defaults**, **Sign-in security**, **Severity indicators**, **Explorer and limits**, **Alerts**, **Backups and updates**, **Monitoring** (the monitoring token), the settings on **Audit log**, and the system-wide agent upgrade policy and window. |
| **View audit log** | `view_audit_log` | **Settings → Audit log**, including **Verify now**. |
| **Create and edit alerts (webhooks export log content)** | `manage_alerts` | Create, edit, test, turn on and off your own alerts. Alerts send log lines to an outside URL, so viewing a source doesn't imply this. |
| **View access report** | `view_access_report` | The access report, see [Access review](#access-review). Read-only; **Manage users** and **Manage roles** don't include it. |

Some actions are for super admins only, whatever the capabilities: creating customers, **Settings → Redaction**, **Settings → Email** and **Settings → Import / export**, **Mark as known** on the audit log, the **Updates** card under **Settings → Backups and updates**, shortening the audit log retention, turning **Audit folder listings** off, the **Two-factor authentication** and **Password recovery** cards, removing or turning off the SSO provider, the super-admin flag, and the built-in application-log source.

<!-- private -->
- **Create new sources** lists only the customers and folders the role's grants reach.
- **Manage users** also reads the groups within the admin's own access (either capability lists the groups); temporary access is on **Settings → Temporary access**.
- **Manage roles**: create, edit, duplicate and delete roles and their grants; short of super admin, only the roles and groups within your own access are listed.
- **View access report** only reads, so a reviewer can review access without being able to change it.
<!-- /private -->

### Grant capabilities

A grant gives capabilities in one customer, folder or source. The role editor shows each by name (hover for what it does); the import/export YAML, the API and the audit log use the key.

| Name (key) | What it allows |
|---|---|
| **View** (`view`) | See the source in the Viewer and in **Settings → Sources**, browse it, open files, use Tail and read its rules. Opening a file sends its whole content to the browser. Every open is audited. |
| **Download** (`download`) | Download single files and folders as a ZIP. Every download is audited. |
| **Manage rules** (`manage_rules`) | Edit the source's rules and its own severity indicators. |
| **Manage sources** (`manage_source`) | **Test connection** and checking a source's status. With **Create new sources**: add, edit, move and delete sources and folders here, rename the customer and delete it when the grant is on the customer, the agent token, saved credential and agent upgrades. No access to the rules. |
| **Run now** (`run_now`) | **Index now** on the source's page: list the source's files for the file-name index ahead of schedule. |

Give `manage_rules` and `manage_source` together with `view`: the source's page and editor need `view` to load.

<!-- private -->
- `view` can therefore read whole files.
- `manage_source` status checks work from **Settings → Sources** or the explorer; folders here can also be renamed. Without **Create new sources**, `manage_source` only allows **Test connection** and checking the source's status; editing, moving, deleting and adding sources and folders also need **Create new sources**.
<!-- /private -->

### How a grant is chosen

For each source, PerchTail uses the most specific grant of a role and ignores the others:

1. a grant on the source itself;
2. otherwise a grant on the source's folder;
3. otherwise a grant on the nearest parent folder that has one;
4. otherwise a grant on the customer;
5. otherwise no access.

The most specific grant wins even when it gives less: `view` and `download` on a customer with only `view` on one of its folders means no downloads in that folder.

Grants also come from the user's groups, from the user's own grants and from unexpired temporary grants (to the user or one of their groups). Each is resolved the same way on its own, and the user holds everything any of them gives: a narrower grant only narrows its own role, group or user. Global capabilities come from the role alone. Super admins pass every check; the built-in application-log source is reachable only by super admins.

<!-- private -->
- Example of the union: if the role gives only `view` on a folder but a group of the user gives `download` on the whole customer, the user can download in that folder. A temporary grant stops giving anything the moment it expires.
<!-- /private -->

### Moving never widens access

Moving a source or a folder needs `manage_source` on it and where it goes (the destination folder, or the customer for its top level). A move is also refused when it would give the mover more than they already have: every capability they would hold on the item where it lands must already be held on it where it is now, and for a folder on everything below it.

Adding a source or a folder needs **Create new sources** and `manage_source` where it goes. Only a super admin adds a source with neither a customer nor a folder, and only a super admin creates customers.

<!-- private -->
- What counts is the mover's effective access, the union of what their role, groups, own grants and temporary grants give. A grant on the item itself keeps applying wherever it goes; the rest comes from wherever it lands. For a folder, the same is checked on every folder and source below it where any of the mover's grants is set, so a move can't widen access anywhere inside the folder either.
- A user with **Create new sources** adds sources and folders only in customers where someone gave them `manage_source`.
<!-- /private -->

### Delegated administrators

A delegated administrator has **Manage users**, **Manage roles** or **Manage SSO settings** without being a super admin. They can only hand out what they hold themselves; their effective access here is what their role, groups and own grants give, never their temporary grants.

- They can't change their own role, nor edit or delete the role they hold, nor create or edit a super-admin role.
- They give a role only global capabilities they hold, and add a grant only when they hold its capabilities at that scope and below.
- They assign a role, create a user with it, duplicate it or map an SSO group to it only when the whole role is within their own access.
- They can't reset the password of, deactivate or edit a user whose role, groups, own grants or active temporary grants reach beyond their own access. Their own account is always within reach, but changing their own role is refused.
- Only a super admin resets the password of, deactivates, changes the role of, changes the groups or own grants of, or gives or revokes temporary access for a user whose role has **Manage users** or **Manage roles**: refused as `access.denied` with the reason `peer_admin`. The rule also applies through a group: only a super admin gives, changes or removes a grant of, gives or revokes temporary access for, changes the identity provider group of, removes the identity provider members of, or deletes a group one of whose members has such a role; renaming it or changing its description stays open to delegated admins.
- They see only roles and groups within their own access; others answer as if they didn't exist, on every action (reading, changing, duplicating, deleting, grants, members, temporary access), and in the access report and **Why can this user see…?** such a group is shown as "a group you can't manage", without its name. A change that would take a group or a user beyond their access is refused and undone.
- They can't change their own access: a group they are in, their own memberships or grants, or temporary access for themselves or their groups. Refused as `access.denied` with the reason `own_access`.

The role editor's **Target** list shows the customers and folders within their reach and the sources they can view.

<!-- private -->
- Grants: also in any folder or source below the scope where their own effective access gives less.
- Peer admins: the rule applies even within the delegated administrator's own access.
- Roles beyond their access are left out of the roles list and the role pickers, and opening one, or its grants, answers as if the role didn't exist. In **Users**, a user holding such a role shows it by id and can't be changed.
- Groups: they only see, change, duplicate or delete a group whose grants are all within their own access, and only add a grant to a group or to a user when it is within it. Removing a narrower grant can widen a broader one, which is why such a change can be refused.
- Own access: they can't change a group they are in, add themselves to a group or remove themselves from one, change their own grants, or give or revoke temporary access for themselves or a group they are in, because that would change their own access.
<!-- /private -->

### Built-in roles

Two built-in roles, marked **Built-in**, can't have their name, capabilities or grants changed, nor be deleted, but can be duplicated:

- **Super Admin**: the role of the first account, created on first start.
- **No Access**: no capabilities and no grants. An SSO account gets it at each sign-in when no group mapping gives it another role (see [Group-to-role mapping](#group-to-role-mapping)).

A role can't be deleted while users hold it or an SSO group mapping points at it. The super-admin flag can't be taken off the last role that active super admins hold.

<!-- private -->
- The copy of a duplicated built-in role can be edited.
<!-- /private -->

### Groups and a user's own grants

Besides their role, a user can be in any number of **groups** and have **grants of their own**. Both carry only grants on customers, folders and sources (no global capabilities), at most one per scope, each with at least one capability; the user holds everything their role, groups and own grants give (see [How a grant is chosen](#how-a-grant-is-chosen)). No group or own grant reaches the built-in application-log source.

- Groups and their grants need **Manage roles**; members and a user's own grants need **Manage users**. Either lists the groups and their members.
- A group can name an **identity provider group**, which SSO sign-ins then fill (see [Groups filled by the identity provider](#groups-filled-by-the-identity-provider)); setting it needs **Manage SSO settings** as well.
- Duplicating a group copies its description and grants, not its members nor its identity provider group.
- Deleting a group deletes its grants, memberships and temporary grants; each temporary grant still active is audited as `access.revoked` with the reason `group_deleted`.
- Every change is audited (`group.*`, `group_grant.*`, `group_member.*`, `user_grant.*`, see [audit-events.md](audit-events.md)).

**Settings → Groups** lists the groups with **Edit**, **Duplicate** and **Delete**; **+ New group** or **Edit** opens a popup:

- **Name**, **Description (optional)** and, with **Manage SSO settings**, **Identity provider group (optional)**, saved with **Save**.
- **Members**, each **By hand** or **By SSO**. With **Manage users**, **Add member** finds an active user by part of their username or display name, and **Remove** takes out a member added by hand. Once the group has no identity provider group, **Remove members added by SSO** removes those at once.
- **Access grants**, the same editor as a role's, saved at once.

A user's groups and own grants are also under **Access** in **Settings → Users** (see [Users](#users)).

<!-- private -->
- A group has a unique **name**, an optional **description**, its members and its grants. Setting, changing or clearing the identity provider group needs **Manage SSO settings** as well as **Manage roles**. A user's own grants are managed with **Manage users**, like their role.
- The Groups list shows each group's identity provider group, description, number of members and number of grants; **Delete** asks first. The group popup sits over the list, as for roles.
- Identity provider group left empty: the group is filled by hand only. A new group moves on to its own popup, to add its members and grants. Closing with unsaved changes asks first.
- **User to add**: matches are listed by username, the first 50 at most; arrow keys and Enter, or a click, pick one. A member added by SSO has no **Remove**, and the popup says why. **Remove members added by SSO** appears once the group has no identity provider group (saved) and asks first.
- The built-in application-log source isn't offered in a group's grant editor.
<!-- /private -->

### Temporary access

An administrator with **Manage users** can give a user or a group access to a customer, folder or source until a given time, for an incident or a ticket, without changing roles or groups.

- It is off on every install: a super admin turns it on with **Allow temporary access** on **Settings → Sign-in security** (`temporary_access_enabled`, see [configuration.md](configuration.md#temporary-access)). While off, giving it is refused (`access.denied`, reason `temporary_access_disabled`); the list and **Revoke** keep working.
- Turning it off, the super admin picks in the **Turn off temporary access** popup which active temporary access to revoke at once (all ticked by default). Each one revoked is audited as `access.revoked` with the reason `feature_disabled`; the others run to their end.
- It names one user or group, a scope, at least one capability, an end and a **reason** (1 to 500 characters, required). It only adds access, covers everything below its scope, and several can be given on one scope.
- The end must be in the future and at most `temporary_access_max_hours` ahead (168 hours by default; 1 to 2160, see [configuration.md](configuration.md#settings--sign-in-security)).
- It can't be given to a deactivated user; a group's later members hold it too. It never reaches the built-in application-log source.
- The administrator gives no more than they hold there (role, groups and own grants, never their own temporary access), only to users and groups within their access, and, short of super admin, never to themselves, their groups or a user whose role has **Manage users** or **Manage roles** (`own_access`, `peer_admin`). The same applies to **Revoke**.
- Once the end passes it gives nothing on the next request, cleaned up or not: a download already being sent finishes, the next poll of a Tail is refused. The `temporary_access_expiry` job deletes ended ones every minute.
- It can't be extended: revoke it and give a new one. Deleting its scope or its group ends it.
- Every step is audited: `access.temporary_granted`, `access.revoked` and `access.expired`, each with its reason (see [audit-events.md](audit-events.md)).

**Settings → Temporary access** lists the active temporary access within your purview, soonest to end first, with whom, the scope, capabilities, end, reason and who gave it, and **Revoke**. **+ Grant temporary access** opens the popup; **Ends (your time zone)** is sent to the server in UTC. The same popup, for one user, is under **Access** in **Settings → Users**. Users see their own temporary access and groups in **My profile**.

<!-- private -->
- The popup has a box per temporary access, with **Select all** and **Select none**; those not revoked keep giving access until they end and can still be revoked.
- A temporary access gives everything below its scope, like any grant. The maximum is 7 days by default. Lowering it doesn't shorten temporary access already given. A group with no members can be given it; whoever joins the group before it ends holds it too.
- The list shows, to whoever has **Manage users**, the ones whose customer, folder or source they reach and whose user or group is within their own access; a super admin sees them all. Revoke: nobody but a super admin revokes their own temporary access or a group's they are in, or that of a user whose role has **Manage users** or **Manage roles**.
- Times on the page are in the browser's time zone; **Revoke** asks first. The popup picks a user or a group by typing part of the username, display name or group name (as for a group's members), then the scope, capabilities, end and **Reason**. While temporary access is off, the page says so and where it is turned on, and doesn't offer **+ Grant temporary access**; the list and **Revoke** stay.
<!-- /private -->

## Users

**Settings → Users** lists every account with its role, status, sign-in type (**Local** or **SSO**) and last login, with filters and sortable columns.

- **+ New user** creates a local account: **Username**, optional **Display name** and **Email**, a **Temporary password** that follows the password policy, and a **Role**. The user must choose a new password at first sign-in (**must change password** until then).
- **Edit** changes a local account's display name and email, the role and **Active**; an SSO account's name and email come from the identity provider. Usernames can't be changed. The **Role** list in each row changes the role at once.
- **Access** opens the user's role, groups, own grants and temporary access, each changeable within your own access (see [Delegated administrators](#delegated-administrators)), and **Why can this user see…?** (see [Why can this user see a source?](#why-can-this-user-see-a-source)).
- **Reset password** (local accounts only) creates a random temporary password, shows it once, signs the user out everywhere and makes them choose a new one at next sign-in.
- **End sessions** signs the user out on every device, audited as `session.revoke` (`reason`: `admin`). Only a super admin can do it to an account whose role manages users or roles.
- **Deactivate** ends all the user's sessions, stops them signing in and stops their alerts; their audit history is kept. **Reactivate** restores the account without the old sessions.

Users are never deleted, only deactivated. The last active super admin can't be deactivated or moved to a role without super admin.

Users manage their own MFA in **My profile**; there is no way to reset another user's MFA from the Settings pages. Local accounts of super admins and of roles with any global capability must use MFA; **Require MFA for local accounts** (**Settings → Sign-in security**) extends that to every local account ([configuration.md](configuration.md#two-factor-authentication-card)). Such an account sets MFA up right after signing in.

<!-- private -->
- Filters: text, **Role**, **Status** and **Sign-in**; click a column header to sort. A click on the username also opens **Edit**.
- **Access** popup in detail: **Groups**, with **Add to group** (typing part of the group's name) and **Remove** (a membership added by SSO can't be removed by hand); **Own grants**, with the same editor as a role's; **Temporary access**, given to them or to one of their groups, with **Revoke** and, while temporary access is on, **+ Grant temporary access**; **Why can this user see…?** takes one of the sources you reach and, with **Explain**, shows each capability the user holds there and what gives it. Each change is saved at once. On your own account it only shows: short of a super admin, nobody changes their own groups, grants or temporary access. For a user beyond your own access, the popup shows only the server's refusal.
- The server refuses **Reset password** for SSO accounts, which sign in only through the identity provider.
- **End sessions** asks first; the user signs in again.
- An account that must use MFA and hasn't set it up can only set it up after signing in.
<!-- /private -->

## Access review

The access report answers who holds what, where, for periodic access reviews. It uses the same grant resolution that decides every request (see [How a grant is chosen](#how-a-grant-is-chosen)), at the moment it is generated, from one consistent read. It needs **View access report**; nothing is stored, and each report is generated anew.

<!-- private -->
- So it shows what PerchTail actually enforces. Because it reads from one read transaction, a change saved while it is being generated is either wholly in the report or not at all.
<!-- /private -->

### The Access review page

**Settings → Access review** shows when the report on screen was generated and by whom; a delegated reviewer also sees that it is limited to their scope (see [Delegated reviewers](#delegated-reviewers)).

- **By user** lists each user with their role, groups, sign-in method, last sign-in, MFA, global capabilities and flags, with a filter box and flag checkboxes. **Access** on a row shows their access by customer and folder, with each source's capabilities and every grant that gave them.
- **By source** lists each source with its customer and folders and, per capability, the users holding it and the grants that gave it.
- **Days without sign-in** (90 by default, 1 to 3650) sets when an account counts as inactive.
- **Export CSV** and **Export JSON** download the report from the server for the view and days on screen, generated and audited like any report; the page's filters don't apply.

<!-- private -->
- The tab appears only to roles with **View access report**. The time is shown in the viewer's time zone. Opening the page, switching views and changing the number of days each generate a new report.
- By user: the sign-in method shows, for an SSO account, the identity-provider group that gave the role. The filter box matches usernames, display names, roles and groups; the flag checkboxes keep the users with any of the flags picked. A user's access is grouped by customer and folder, each group collapsed until opened, with a search box that matches customers, folders and sources and opens what matches. The grants shown are their role's, a group's, their own grant or a temporary grant (with whom it was given to, when it ends, in your time zone, and its reason).
- By source: also each user's role. The search box matches sources, customers and folders.
- Exports are stamped like any other report; the searches on the page don't apply to them either.
<!-- /private -->

The exports are named `perchtail-access-report-<view>-<UTC date>.csv` or `.json`, `<view>` being `users` or `sources`. Each carries `generated_at` (UTC) and `generated_by`: at the top of the JSON file, and as the first two columns of every CSV row. The JSON file also has `scope` (`full` or `delegated`), `view` and `parameters` (`inactive_days`).

### What it lists

Only active accounts are listed. For each user:

| Field | What it is |
|---|---|
| `username`, `display_name` | The account. Emails are not included. |
| `role` | The user's role (id and name). |
| `groups` | The user's groups (id and name), by name. |
| `auth_provider` | `local` or `oidc`. |
| `sso_role_group` | For an SSO account, the identity-provider group whose mapping gave the role at the last sign-in. Only this group name is kept, never the account's other groups. |
| `last_login_at` | The last sign-in, UTC; empty if never. |
| `mfa` | `enabled` or `disabled` for a local account; `idp` for an SSO account. |
| `global_capabilities` | The role's global capabilities; all of them for a super admin. |
| `flags` | See below. |
| `reaches_all_sources` | `capabilities`: what the user holds on every source in the report (the system source aside). `customer_grant_on_every_customer`: whether the user also has a grant on every customer, so sources added later are reached too. |
| `access` (`users` view) | One entry per source where the user holds a capability: the source, its customer and folders, the `capabilities`, and `via`. |

The `sources` view lists every source in the report, with its customer and folders and, for each user holding something on it, the `capabilities` and `via`; a source nobody holds anything on has no users.

`via` has one entry for each of the user's principals that gives something there:

- `principal_type`: `role`, `group`, `user` (own grants) or `temporary`;
- `principal_id` and `principal_name`: the role or group; for own grants the user's id and username; for a temporary grant its id and the name of whom it was given to, with `holder_type` (`user` or `group`);
- `capabilities`: what that principal gives on the source;
- for a temporary grant, `expires_at` (UTC) and `reason`, empty for the others;
- the scope of the deciding grant: `scope_type` (`customer`, `folder`, `source`, or `super_admin`), `scope_id` and `scope_name`. A grant above what the report's author may see keeps its `scope_type`, has no id or name, and `above_your_scope` is `true`.

<!-- private -->
- `sso_role_group` is empty when no mapping matched, when an administrator changed the role by hand afterwards, and until the user's first sign-in after upgrading to the release that added it.
- `mfa` `idp`: the SSO account's second factor is the identity provider's.
- `reaches_all_sources.customer_grant_on_every_customer` counts the user's role, groups, own grants or temporary grants.
- `via` lists every principal because a user holds what all of them give together (see How a grant is chosen). A temporary grant's holder is the user or a group they are in. `super_admin` is for a super admin, whom no grant decides.
<!-- /private -->

### Flags

| Flag | Meaning |
|---|---|
| `super_admin` | The role is a super-admin role: it passes every check. |
| `global_capabilities` | The role has at least one global capability: a privileged account. |
| `local_without_mfa` | A local account without MFA. |
| `must_change_password` | An account created with a temporary password that hasn't chosen its own yet. |
| `inactive` | Never signed in, or not for more than `inactive_days` days. |
| `reaches_all_sources` | The user holds at least one capability on every source in the report; `reaches_all_sources.capabilities` says which. |
| `temporary_access` | A temporary grant gives the user something on a source in the report. One outside the reviewer's scope doesn't set it. |

### Delegated reviewers

A super admin's report covers every user and source, the built-in application-log source included (`scope` `full`). Anyone else with **View access report** gets a report limited to their scope (`scope` `delegated`):

- only the sources where they hold a capability themselves;
- every active user who holds something there (super admins included), with only that access; users without access there only when the reviewer also has **Manage users**;
- folder names above the reviewer's own grant are left out (`folder_path_truncated` `true`, `…` in the CSV), and so are the id and name of a grant scope above it and a temporary grant's `reason` there;
- `groups` lists only the groups within the reviewer's own access;
- a source's customer is always shown, since the reviewer already sees it in the Sources list.

<!-- private -->
- Every active user is listed whatever their own privileges. The `reason` of a temporary grant above the reviewer's scope is left out because it could name that scope; the CSV leaves out its `(reason: …)`. `reaches_all_sources` and its customer detail only consider the sources and customers within that scope.
- Groups are limited as the Groups page does (see Delegated administrators).
- The customer is shown as `customer_id` and `customer_name` and at the start of `path`, even when the reviewer's grant is on a folder below it; a grant on that customer still shows as `above_your_scope` in `via`, without its id or name.
<!-- /private -->

### CSV columns

One row per user and source (**By user**) or per source and user (**By source**); a user without access, or a source without users, gets one row with the other side empty. Lists in a cell are separated by `; `. A cell that a spreadsheet could run as a formula gets a leading `'`.

- **By user** (`users`): `generated_at`, `generated_by`, `username`, `display_name`, `role`, `groups`, `auth_provider`, `sso_role_group`, `last_login_at`, `mfa`, `global_capabilities`, `flags`, `source_id`, `source`, `path`, `capabilities`, `via`.
- **By source** (`sources`): `generated_at`, `generated_by`, `source_id`, `source`, `path`, `username`, `display_name`, `role`, `capabilities`, `via`.

`path` is the customer and folders, separated by ` / `. `via` reads like `role Operators: folder Web servers`, `group Night shift: customer Acme`, `user alice: source web-01` (an own grant), `temporary (user alice) until 2026-12-01T10:00:00Z: source web-01 (reason: INC-42)`, `role Operators: customer above your scope` or `role Super Admin: super admin`.

Every report generated, shown or downloaded is audited as `access_report.generate`, with the view, format, scope, `inactive_days` and how many users and rows it held, never its content. A request without **View access report** is refused and audited as `access.denied`.

<!-- private -->
- Formula guard: a cell starting with a tab, a carriage return or a line feed, or with `=`, `+`, `-`, `@` or their full-width forms (`＝`, `＋`, `－`, `＠`) after any leading spaces, gets the leading `'`.
- `groups` lists the user's groups.
<!-- /private -->

### Why can this user see a source?

For one user and one source, PerchTail shows the capabilities the user holds there and the principals giving each, with the same `via` entries and scope cuts as the report. It is shown under **Access** on a user in **Settings → Users** and needs **Manage users** or **View access report**. It answers only about:

- a source the caller holds a capability on (any source for a super admin);
- a user the caller may see: within their own access with **Manage users**, or an active user holding something on that source with **View access report**.

Anything else answers `404`, audited as `access.denied` with the reason `source_out_of_reach` or `user_beyond_authority`. Each answer is audited as `access_report.explain`, naming the user and the source, never what it said.

<!-- private -->
- It is decided exactly as the report and every request decide. A super admin may ask about the built-in application-log source too. "Within their own access" is as on the Users page; "holding something on that source" is as in the report.
- The 404 is the same as for a user or source that doesn't exist. The source is checked before the user, so a source outside the caller's reach answers the same whether the user exists or not.
- The Users page shows it under **Access**, which needs **Manage users**.
<!-- /private -->

## Single sign-on

PerchTail supports one OIDC provider at a time. [SSO setup](sso-setup.md) covers registering PerchTail with Entra ID, Okta, Google Workspace, Keycloak or Authentik, and the fields under **Settings → Single sign-on**. With a provider enabled, the sign-in page shows **Sign in with** and its name.

### Auto-provisioning

The first SSO sign-in creates the account, named by its email when the identity provider says it is verified (otherwise `preferred_username`, or the subject), with the **No Access** role unless a group mapping matches. A username already taken by another account blocks the sign-in until the clash is resolved.

The display name and email are updated from the identity provider at every sign-in. SSO accounts have no PerchTail password or MFA, and the local sign-in form refuses them.

<!-- private -->
- With **No Access**, the account signs in but sees no sources. The identity provider handles password and second factor.
<!-- /private -->

### Group-to-role mapping

**Group → role mapping** on **Settings → Single sign-on** assigns a role from the user's IdP groups; it needs **Group claim** set on the provider.

- **+ Add mapping** takes an **IdP group name** and a **Role**, added after the existing ones; to reorder, remove and add again.
- The last matching mapping wins, as with rules. At every SSO sign-in a matching mapping sets the role, even over one an administrator gave, audited as `user.sso_role_synced`.
- With no match, the user gets **No Access** (`user.sso_role_synced`, reason `no_matching_mapping`), except the last active super admin, who keeps the role (`sso.role_sync_kept_last_super_admin` in the log).
- A change takes effect at the user's next SSO sign-in; open sessions keep the current role. To remove access at once, deactivate the user.

A delegated administrator only creates, changes or deletes mappings whose role is within their access, placed before every mapping beyond it, and can't enable the provider or change its issuer, client ID or group claim while any mapping points beyond their access. Only a super admin removes the provider or turns it off.

<!-- private -->
- Mappings are evaluated in order. Removing a user from a mapped group, or removing the mapping, takes the role away at their next sign-in.
- Deactivate is in **Settings → Users**.
- The position rule exists because the last matching mapping wins. **Remove** on **Settings → Single sign-on** removes the provider. The page shows a delegated administrator every mapping, but a role beyond their access as "A role outside your access", without its name, and offers **Remove** only on the mappings they may remove.
<!-- /private -->

### Groups filled by the identity provider

A PerchTail group can follow an IdP group: set its **identity provider group** to the IdP group's name exactly as the group claim sends it. Each IdP group can be named by one PerchTail group only. This needs **Manage SSO settings**, **Manage roles** and the group within your access, and is audited as `group.update` with `idp_group_before` and `idp_group_after`.

At every SSO sign-in, once the role is decided:

- The user becomes a member, **By SSO**, of each group whose identity provider group is in their claim.
- Each membership added by SSO whose group is no longer in the claim is removed.
- Memberships added by hand are never touched by a sign-in.
- Each change is audited as `group_member.add` or `group_member.remove` with `via` `sso` and the group's `idp_group`, never the whole claim.

The user holds the union of their role and all their groups; a mapping can give the role while matched groups add grants on top.

A member added by SSO can't be removed alone (409): remove them at the identity provider, or clear the group's identity provider group, after which each goes at their next sign-in. To cut access at once, **Remove members added by SSO** (with **Manage users**) removes every such member, each audited as `group_member.remove` with `source` `idp`; it is refused as a whole if any is beyond your access, is you, or, short of super admin, has a role with **Manage users** or **Manage roles**. Until removed, a member keeps what the group gives, in every session.

<!-- private -->
- The name comparison is the same as for a group-to-role mapping's **IdP group name**.
- Someone already in the group, added by hand, stays a member added by hand. With no group claim, or none that matches, the user keeps no membership added by SSO. A user an administrator put in a group stays in it when the identity provider takes their groups away, until someone removes them by hand.
- Both ways can be used together.
- Removing one alone is refused because the next sign-in would add them back. Clearing or changing the identity provider group doesn't remove the memberships it added at once. **Remove members added by SSO** works whether or not the group still names an identity provider group, and those still in the identity provider group come back at their next sign-in.
<!-- /private -->

## Email

**Settings → Email** (super admins only) sets the SMTP server PerchTail sends email through. Nothing is configured or sent by default. PerchTail sends only three kinds of message: this page's test message, password-reset links when [password recovery](#password-recovery) is on, and a notice to a user's previous address when they change their own email.

| Field | What it is |
|---|---|
| **SMTP server**, **Port** | The server's host name or IP address and its port. |
| **Security** | **STARTTLS** (usually port 587), refused if the server doesn't offer it, or **Implicit TLS** (usually port 465). There is no mode without TLS. |
| **Username**, **Password** | The account PerchTail signs in with, after TLS is up; blank username for a relay that needs none. The password is encrypted with `CREDENTIAL_ENCRYPTION_KEY` and never shown again; a blank field keeps it, **Remove the saved password** deletes it. |
| **Sender address**, **Sender name** | The `From` of every message; the name defaults to `PerchTail`. |
| **CA certificate** | Optional PEM certificates trusted besides the system's, for an internal CA. The certificate is always checked and must name the host in **SMTP server**. |
| **Enabled** | Turns sending on or off without losing the settings. |

The server can be on a private network or the internet, but not on loopback, a link-local address (cloud metadata services included), or a multicast, unspecified or reserved address. The name is checked when saved and before every message, and PerchTail connects to the address it checked.

**Remove** deletes the saved settings, password included, and stops all sending. **Send test message** (once settings are saved) sends `Test message from PerchTail` to the **Recipient**, or to your own email, and shows the result; at most 5 per minute for the whole installation. Errors never include the password or the server's reply.

Messages are plain text with `Auto-Submitted: auto-generated`, and carry only what their feature needs; no log content is ever emailed. Saving, removing and testing are audited (`smtp_settings.*`), without the password or the message ([Audit log events](audit-events.md)).

<!-- private -->
- Nothing is sent until a server is saved with **Enabled** on.
- STARTTLS: PerchTail connects and upgrades to TLS before anything else; it never sends in plain text. Implicit TLS is TLS from the first byte.
- With a blank username the password is not kept.
- An internal relay is the usual case. Because PerchTail connects to the checked address, a name that later resolves somewhere else is checked again rather than followed.
- The **Send a test message** card appears once settings are saved and uses the saved settings. Errors are short.
- `Auto-Submitted` is there so autoresponders don't answer.
<!-- /private -->

### Password recovery

**Password recovery by email** (**Password recovery** card, **Settings → Sign-in security**) lets local users choose a new password without an administrator. It is off by default; only a super admin turns it on or changes **Links work for** (5 to 60 minutes, 30 by default). It can be on only while email is set up and on and `PUBLIC_BASE_URL` starts with `https://`; otherwise recovery stops and the card says why.

While on, the sign-in page shows **Forgot password?**. The answer is the same, in content and timing, whether or not an account matches.

- Only an active local account with an email gets a link: never super admins, roles with a global capability or SSO accounts. This is checked again when the link is used.
- The email holds only the link and how long it works. The link is `<PUBLIC_BASE_URL>/#/reset-password/<token>`; the token (32 random bytes) never reaches the server or a proxy when the page opens, and PerchTail keeps only its SHA-256.
- A link works once, for the configured minutes, and dies when the password or email changes or another link is asked for.
- The new password follows the password policy and can't be the current one or, with history on, a recent one. Setting it ends every session of the account and signs nobody in; it doesn't lift a sign-in lockout.
- Fixed limits: 10 requests per 15 minutes from one address (then `429`); 3 links per hour per account, or per entered username or email matching none (further ones are answered as usual but send nothing); 20 link checks and uses per 15 minutes from one address.

Requests are audited as `user.password_reset_requested` with their result, also when nothing matches (keeping what was entered), repeats within a minute folded into one entry; using a link as `user.password_reset_completed`, a refused link as `user.password_reset_failed` with the reason. No token, link or password is ever logged or audited ([Audit log events](audit-events.md)).

Users must enter their current password to change their own email in **My profile**, and with email on the previous address is told (`user.email_change_notice`). An administrator can still change a user's email in **Settings → Users**; any reset link already sent stops working.

<!-- private -->
- The secret in the link is why https is required. If email is later turned off or removed, recovery stops working until it's back.
- A user enters their username or email address; the lookup and the email happen after the answer, so neither the answer nor its timing says whether the account exists.
- Accounts without an email never get a link either. The re-check on use means an account that changes role, is deactivated or moves to SSO in the meantime can't use a link it already has.
- The email has no username, name or address, and says to ignore it if you didn't ask. The token sits after `#`, so browsers never send it when the page opens, and the page removes it from the address bar at once.
- Password changes that kill a link: their own change or an administrator's **Reset password**. After a reset the user signs in again, with their second factor if they use MFA.
- More than 10 requests wait. Failed-request audits keep the entered username or email as failed sign-ins keep the username.
- The current-password requirement exists because the email address is where a reset link goes.
<!-- /private -->

## Audit log

**Settings → Audit log** lists every sign-in, every change to sources, rules, roles, users, customers, folders, SSO and system settings, every file open, Tail start, download and folder ZIP, and every alert change.

- Columns: **Time**, **User**, **Action**, **Target**, **From** (the client's address and User-Agent), **Session** (a short reference, never the token) and **Details**. Times are in your browser's time zone. **Time**, **User**, **Action** and **Target** sort every matching entry.
- Filter by **Action**, by target and by **Date range**; **Clear filters** resets them.
- Targets link to the object while it exists; a deleted one shows its id. Pages hold 50 entries.

The **Audit log** switch (below the log) hides the log page and answers 404 to everyone except a super admin, whom the API still answers; events are still recorded, and whoever manages system settings still sees the page to turn it back on. **Audit folder listings** records every folder listed below a source's root; only a super admin can turn it off. Every event is listed in [audit-events.md](audit-events.md).

<!-- private -->
- The time zone is named in the **Time** header and next to each time. The sort covers every matching entry, not only the page on screen.
- The target filter has one list per target type, to pick single targets by name or every target of that type, including deleted ones.
- Pages have **Previous** and **Next**.
<!-- /private -->

### Integrity

Each audit entry is chained to the previous one with a keyed hash derived from `CREDENTIAL_ENCRYPTION_KEY`, so changing a row, or deleting a row other than the newest, breaks the chain from that row on. Deleting the most recent rows is not detected ([security-model.md](security-model.md)). [Rotating the key](credential-key-rotation.md) re-signs the chain.

The banner shows the last check:

- **Audit log integrity verified**, with the time.
- **Tampering detected**, with the row where the chain breaks; nothing from there on can be trusted as unaltered.
- A warning for breaks from **the #213 race**, written by PerchTail itself through concurrent writes in versions before 0.5.2: a super admin clicks **Mark as known**, then **Record as known**, and verification then accepts exactly those rows. Any other break is still tampering.
- **Audit log integrity has not been checked yet**.

The check runs every `AUDIT_INTEGRITY_CHECK_INTERVAL_DAYS` days (1 by default). **Verify now** runs it at once. A broken chain turns `/monitoring/health` to `degraded` ([Monitoring](monitoring.md)).

<!-- private -->
- Concurrent writes before 0.5.2 could fork the chain. **Mark as known** is clicked once.
- A second click on **Verify now** within 30 seconds returns the result already stored.
<!-- /private -->

### Retention

**Audit log retention** (**Settings → Audit log**) keeps entries 365 days by default; at least 90, or 0 to keep them forever. Only a super admin can shorten it. A daily purge (`AUDIT_PURGE_INTERVAL_SECONDS`) removes older entries and is itself audited as `audit.purge`; it doesn't count as a chain break.

<!-- private -->
- The purge removes entries from the oldest up. The chain keeps the hash of the last removed entry, which is why a purge doesn't count as a break.
<!-- /private -->

## Alerts

An alert calls a webhook when a new line matching its query is written to the files it watches. **Alerts** in the top bar shows the alerts you own; each user sees only their own, super admins included.

### Turning alerts on and off

Alerts are off on a new install, so nothing calls a webhook until a super admin turns on **Allow alerts** on **Settings → Alerts** (`alerts_enabled`, see [configuration.md](configuration.md#settings--alerts)); an install upgraded from an earlier version keeps them on. Only a super admin changes it; whoever else manages system settings sees it but can't change it.

- While off, the **Alerts** menu and page are gone (the page says "Alerts are turned off."), no file is read and no webhook is called. Existing alerts are kept but paused: they can still be listed and deleted through the API, while creating, changing or testing one is refused (409, `alerts_disabled`, audited as `access.denied`).
- Turning it off asks first, then drops every webhook call waiting to be sent or retried; the `system_settings.update` entry records how many (`dropped_deliveries`).
- Turning it on again starts each alert at the current end of its files, as the [file-name index](#file-name-index) lists them: nothing written while alerts were off fires.

### Who can create alerts

The **Alerts** menu shows only to super admins and roles with **Create and edit alerts (webhooks export log content)**, while alerts are on; anyone else opening the page is told "You can't use alerts.". Creating, editing, testing and turning alerts on or off needs that capability; without it you can still delete your own through the API. An alert runs only while its owner is active and holds that capability, and reads only sources its owner can currently view.

<!-- private -->
- The owner's state is checked at every pass.
<!-- /private -->

### Creating an alert

**+ New alert** opens a form:

- **Name**.
- **Query**: plain text, or with **Regular expression** an RE2 regular expression, matched anywhere in a line, ignoring case.
- **Watch**: one source, a folder with its subfolders, a customer, or **Every source I can view**; not the built-in application-log source.
- **Files**: a glob over each source's visible files, `**/*.log` by default. `.gz` files and archives are never read.
- **Webhook URL**: `https://` only, since calls carry log lines.

The webhook URL is stored encrypted and never shown again: the list shows its scheme, host and port, and leaving the field empty when editing keeps it.

The list shows each alert's scope, query, files, webhook host, last check, last firing and failed deliveries, with **Test** (one sample call, at most 5 a minute per user), **Edit**, an on/off switch and **Delete**. An account owns at most 100 alerts.

An alert saved with an `http://` URL before `https://` was required keeps sending, flagged as unencrypted in the list and logged as `alert.webhook_insecure` at each call; give it an `https://` URL.

<!-- private -->
- `http://` is refused when saving. **Delete** removes the alert with its file positions and pending calls. The list shows the webhook's scheme, host and port. To add an alert over 100, delete one first.
<!-- /private -->

### How alerts read files

- A pass runs every **Check alerts every** (**Settings → Alerts**, 60 seconds by default, 15 seconds to an hour).
- An alert sees only files the [file-name index](#file-name-index) lists, so a new file is watched once indexed, and a source left out of the index gives it none.
- A new file is read from its end; then each pass reads only what was appended, up to 1 MiB per file, matching whole lines. A file that shrank or was rotated is read again from the start.
- Each source gets at most 20 files and 15 seconds per alert per pass; the rest wait, and the backlog shows in `/monitoring/health`.
- No file content is kept, apart from the matching lines of a call waiting to be retried.
- With [redaction](configuration.md#settings--redaction) on for a source, the query runs on redacted lines and only redacted lines are kept and sent. A file redaction can't read isn't matched, logged once as `alert.file_read_failed`.

<!-- private -->
- Reading is like Tail. "Rotated" means the first bytes changed (rotated or rewritten).
- Files that don't fit wait for the next passes, the least recently checked first.
- Redaction applies to every alert, so a value that was replaced can't be matched. A line with no end within one read is replaced by a `[redacted: ...]` marker. A file in an encoding or compressed format redaction can't read waits where it is, logged once until its size, modification time or first bytes change. A call still waiting to be sent or retried is redacted again as it goes out, with the rules that apply then, so turning redaction on also covers calls queued before; while the rules can't run, it isn't sent.
<!-- /private -->

### Webhook calls

Each pass sends at most one call per alert: a JSON `POST` with `alert_id`, `alert_name`, `query`, `regex`, `matched_count` and up to 50 `hits`, each with `source_id`, `source_name`, `file_path`, `offset` (byte position) and `line` (cut at 2000 characters). A test call has `"test": true`.

A failed call is retried with a growing delay for up to an hour, then dropped and counted on the alert with its error. Pending calls are dropped when the alert is turned off or its owner may no longer alert. Errors never include the webhook URL; the audit log records only its host.

The webhook host must resolve only to public addresses: loopback, private, link-local, carrier-grade NAT, reserved, multicast and IPv4-carrying IPv6 addresses are refused when saved and at each call, and the call goes to the checked address. An unreachable receiver shows only "connection failed"; the reason is in the server log.

Deleting a source, folder or customer deletes the alerts scoped to it.

<!-- private -->
- The IPv4-carrying IPv6 addresses are those for a translator or tunnel: NAT64, 6to4, Teredo, IPv4-translated and IPv4-compatible addresses. A receiver on an internal network can't be used directly.
- "connection failed" covers every reason (refused, timed out, reset, TLS), in the alert and the test.
<!-- /private -->

## File-name index

The file-name index lists each source's rule-visible files in the background and keeps their names, sizes and modification times, never their content. It powers the explorer's search ([User guide](user-guide.md#searching-for-sources-and-files)) and tells alerts which files exist.

- **Index file names** (**Settings → Source defaults**, on by default) turns it on or off for everyone; names already indexed stay until a source changes.
- **List each source's files every**: 30 minutes by default, 15 minutes to a day.
- **Index file names** in the source editor leaves one source out and drops its names at once.

Sources are listed four at a time, oldest index first, down to 32 folder levels; folders that can't be listed or are deeper are skipped, keeping their names already indexed. Disabled, left-out and backing-off sources are skipped.

The source's **File names** line shows how many files were found and when, or why the last pass stopped short. **Index now** lists it again (needs `run_now`; refused while the index is off).

A source's names are dropped when its index is turned off, it is disabled or deleted, or its host, port, base path or folders change. A rule change removes the names it hides at once, and search checks the current rules, so a hidden file never shows.

`/monitoring/health` reports the sources taking part, those never indexed, the oldest pass and failed or short passes ([Monitoring](monitoring.md)).

<!-- private -->
- Turning it off for everyone stops the listings. The interval is how old a source's index may get before it's listed again.
- Every minute, PerchTail queues the sources whose index is older than the interval. Each listing walks the source through its rules, like the explorer. Backing off means after failed checks.
- **Index now** is refused while the index is off for everyone or for that source.
- Changing host, port, base path or folders drops the names since that is a different set of files.
<!-- /private -->

## Background source checks and statuses

PerchTail checks in the background that each source answers, so the explorer shows which ones are down before anyone opens them.

- **Check sources in the background** (**Settings → Source defaults**): 10 minutes by default, 0 turns it off.
- Sources are checked four at a time, stalest first, by listing each base path; no answer in time counts as failing. Push-agent sources aren't checked: their status is their live connection.
- Every browse, open and Tail poll also updates the status; only errors reaching the source (unreachable, credentials, host key, TLS) count as failing.
- After three failed checks in a row, a source's background checks and index passes back off up to 30 minutes; browsing it is never blocked.
- Changing a source's host, port, base path or folders, credential, CA certificate, WinRM configuration or SMB signing and encryption clears its status.

**Settings → Sources** shows the **Status**:

| Status | Meaning |
|---|---|
| ✓ reachable | the last check or operation worked |
| ✕ failing | the last check or operation couldn't reach the source; hover for the reason |
| ⏱ check | not checked yet; click to check now (shown as **not checked yet** without `manage_source`) |
| ✕ failed | the check you just clicked couldn't reach the source; hover for the reason |
| ✓ connected | a push agent is connected |
| ✕ last seen … | a push agent is not connected |
| never connected | a push agent has never connected |
| disabled | the source is turned off |

With `manage_source`, clicking a status checks again. In the explorer, a coloured dot before each source shows the same status.

<!-- private -->
- Every minute, the sources whose status is older than the interval are checked. A source with several folders has each folder listed.
- An error about one file changes nothing.
- The back-off skips for a growing time. The source stays failing until any operation on it works.
- The explorer dot has the reason in its tooltip.
<!-- /private -->

## Agents

**Settings → Agents** (roles with **Create new sources**) lists the push agents of the sources you can manage, with their version, and upgrades agents to the server's version from the portal: off by default, then by hand or automatically inside a weekly window. Upgrading, setting an agent's policy or resuming needs `manage_source` on its source; the system-wide policy and window need **Manage system settings (feature toggles)**.

An agent older than 0.7 is marked **Update required**: its folders can be browsed, but opening, Tail, downloads, folder ZIPs and archives are refused with "This source's agent must be updated…" (audited with the reason `agent_update_required`) and alerts skip its files. Such agents must be [upgraded by hand](agent-service.md#upgrading-by-hand) once.

See [Push agent as a service](agent-service.md) and [Upgrades from the portal](../agent/README.md#upgrades-from-the-portal).

<!-- private -->
- An agent older than 0.7 doesn't tell the server where links lead, so the server reads no file through it; alerts skip its files until it is updated.
- The agent-service guide covers running the agent; the README section covers what the agent's host needs for portal upgrades.
<!-- /private -->

## Severity indicators

Severity indicators colour matching text in the viewer by level (error, warning, info, debug). They only change how lines look, never what can be opened.

- **Settings → Severity indicators** holds the global set (needs **Manage system settings (feature toggles)**).
- A source's own set, in its source editor (needs `manage_rules`), replaces the global set entirely; leave it empty to keep the global one.

A pattern is plain text matched anywhere in a line, ignoring case, or a regular expression with `re:`. Each has a level and switches: **line** tints the whole line, **nav** includes it in the previous and next problem buttons, **on** turns it on or off. Open viewers pick changes up when you go back to them.

Patterns run in each viewer's browser with the rules' limits: at most 1000 characters, RE2 syntax (no backreferences or lookaround), matched on the first 2000 characters of each line. A pattern that takes more than a second is turned off until the page is reloaded, with the warning "A severity indicator took too long to match and is turned off until you reload the page: …"; simplify it, for example without a repeated group inside another (`(a+)+`).

A pattern saved before these limits keeps working and can still be switched off, relevelled or deleted; only a change to its pattern must follow the rules' syntax.

<!-- private -->
- The global set is used by every source without its own set.
- **line** tints the whole line instead of only the matched text.
- Going back to the viewer, it asks again for the patterns of each source with open tabs and keeps showing the ones it had until they arrive.
- Matching runs in a background worker, apart from the page. The one-second budget is in all, over the lines in view, or over the whole file for the previous and next problem buttons; a pattern that gets stuck on a line is turned off too. The other patterns keep working.
- "Before these limits" means with lookaround, a backreference or more than 1000 characters; it can still be given another level or switches.
<!-- /private -->

## Redaction

Redaction replaces secrets, payment card numbers and personal data in file content with `[redacted: ...]` for every user, super admins included: in the viewer, Tail, alerts and, while **Redact downloads too** is on (the default), downloads. Only super admins configure it: **Settings → Redaction** holds the switches, the eleven built-in rules and the custom rules for every source, and each source's editor can turn system rules off for that source and add its own. Redaction is best effort: see [Redaction](redaction.md) for the rules, false positives, where content is redacted and what it doesn't cover.

<!-- private -->
- The per-source settings are the **Redaction** section of each source's editor. Nobody but super admins sees either.
<!-- /private -->
