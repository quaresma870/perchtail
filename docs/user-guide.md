# User guide

For everyone who browses, reads and downloads log files with PerchTail: signing in, the explorer, the viewer, Tail, downloads, archives, file search, My profile and Help.

Related guides: [Administrator guide](admin-guide.md) (sources, rules, roles, users, alerts, audit log); [Configuration](configuration.md), [Upgrading](upgrade.md), [Push agent as a service](agent-service.md) and [Troubleshooting](troubleshooting.md), for whoever runs PerchTail.

What you can see and do depends on your role, your groups and any access given to you alone or for a limited time (listed in **My profile**). If something described here is missing, ask an administrator. With **View access report**, **Settings** also shows **Access review**, see [Access review](admin-guide.md#access-review).

## Contents

- [Signing in](#signing-in)
- [The explorer](#the-explorer)
- [Searching for sources and files](#searching-for-sources-and-files)
- [Tabs](#tabs)
- [The viewer](#the-viewer)
- [Tail](#tail)
- [Downloads](#downloads)
- [Archives](#archives)
- [My profile](#my-profile)
- [Help](#help)

## Signing in

**With a PerchTail account:** enter your **Username** and **Password** and click **Sign in**.

- Your administrator may show a notice above the sign-in form, for example about who may use the system. It is plain text set by a super admin.
- With two-factor authentication, enter the 6-digit **Authentication code** from your app, or a backup code, and click **Verify** (**Back** starts again).
- A new account, a reset password or an expired password must first **Set a new password**: enter the temporary or current password, then the new one, following the rules shown under the field.
- By default, 5 failed attempts in a row lock that username for 5 minutes, and 5 failed attempts from one address lock that address for 5 minutes. The page says "Too many failed login attempts. Try again later."

### Forgotten password

When an administrator has turned on password recovery, the sign-in page shows **Forgot password?**. Enter your **Username or email** and click **Send the link**; the page answers the same whatever you entered.

- The link works once, within the time the email says (30 minutes by default); asking for another ends the earlier one.
- On **Choose a new password**, enter the **New password** and click **Set the password**. You're signed out everywhere; sign in again with the new password (and your authentication code, if you use one).
- SSO accounts, administrator accounts and accounts without an email address can't use it: ask an administrator to reset your password. No email? Check your spam folder or ask your administrator.

**With single sign-on:** click **Sign in with** and your organisation's provider, which handles your password and second factor. Your account is created at the first sign-in, and your role follows your identity provider groups at every sign-in: with no mapped group, you see nothing until an administrator maps one.

A session lasts 12 hours by default, and ends sooner after an hour without use (also by default). A running Tail counts as use; a browser left open on the explorer doesn't. Signing in with another account in the same browser ends the previous session. **Log out** is in the menu with your name at the top right, and closes your open tabs.

Your administrator may limit how many sessions one account has at once (browsers and devices signed in as you). At the limit, signing in either ends your session used longest ago, or is refused with "You already have the most sessions allowed. Sign out of one of them, or wait for it to end.": sign out on another device, or end a session under **My profile → Sessions** where you are still signed in.

## The explorer

**Viewer** in the top bar opens the explorer on the left and the viewer on the right. The explorer lists the sources you can view, as a **List** or as a **Tree** by customer and folder (sources without a customer under **No customer**). Your choice follows you to other browsers; if your administrator turned the switch off, the buttons are hidden.

Click a source, then folders, to expand them, and files to open them. Hover over a file for its exact size and last modification. Folders come first; the file order is set by your administrator.

Only files the source's rules allow are listed. A folder whose files all turn out to be hidden shows "empty"; "Nothing visible here — check the source's rules." means the rules show nothing at the top level.

A link (symlink, or junction on a Windows push agent) is listed and opens only when the rules show its own path and it leads to something inside the source the rules also show, such as `current.log` pointing to today's log. Otherwise it isn't listed and opening it answers as if it didn't exist. SMB and WinRM sources never list links.

A folder or archive lists at most 5000 entries by default ("Showing the first N entries; narrow with the search."). A push agent lists at most 50,000 entries of a folder ("The source listed only part of this folder; showing the N entries it listed.").

### Status

A coloured dot before each source shows whether it answers: reachable, failing, an agent not connected, or not checked yet. Hover for details. If your role can manage the source, **✓?** (or **Check now** in its right-click menu) checks it now.

### Refresh

Open folders are listed again every 30 seconds by default (never the file content, and not while the browser tab is hidden), and new files are marked. **⟳** lists a source or folder again at once.

### Right-click menus in the explorer

Right-click a file, folder, source, or a customer or folder of sources (Tree view), or press the Menu key or Shift+F10 on it. Only entries that apply and that your role allows are listed. The keys work as in the viewer's menus; Escape puts you back on the item.

A file:

- **Open**, even while **Compare** is waiting for a file.
- **Open with Tail**, and **Open the end** (its last 1 MB, without Tail): not for `.gz` files or files inside archives.
- **Compare with active tab**, when the tab shown is another file.
- **Download**, if your role can download from the source.
- **Copy path** (for a file inside an archive: the archive's path, `›`, then its path in it) and **Copy link** (not inside an archive).

A folder (a source's top folders too): **Refresh** (while expanded), **Search here** (limits the search box to this folder, see "Searching sources live"), **Collapse all**, **Download as ZIP** (if your role can download) and **Copy path**. A folder inside an archive has only **Refresh**, **Collapse all** and **Copy path**; an archive has these plus **Download**.

A source: **Refresh**, **Search here** and **Collapse all**; **Check now** (if you can manage it); **Index file names now** (if your role can run it and the index is on); **Copy host**; **Edit source** and **Edit rules** (open its page in Settings, if you can manage it or its rules). The application logs source has no Copy host, Edit source nor Edit rules.

A customer or folder of sources (Tree view): **Search here** (every source in it), **Check all now** (each enabled source in it you can manage), **Expand all** and **Collapse all**.

### Recent sources

With no file open, the viewer shows **Recent**: up to 8 sources you opened last. Click one to go to it in the explorer.

## Searching for sources and files

The box at the top of the explorer, **Search sources and files**, finds:

- **Sources** whose name, host, customer or folder matches. Click one to show it in the tree.
- **Files** in every source you can view, from the file-name index, with name, size, source and folder. Click to open; **Show more files** loads more.

The results replace the tree until you clear the box. Matching always ignores letter case:

| You type | It matches |
|---|---|
| text, such as `error` | file names that contain it |
| a glob with `*` or `?`, such as `app-*.log` | whole file names; `*` stays within one folder, `**` crosses folders |
| a regular expression between slashes, such as `/app\.log\.\d/` | file names in which the expression is found |
| any of these with a `/`, such as `iis/*.log` | the file's path in the source instead of its name |

The index is refreshed every 30 minutes by default, so results can be that old; the **Files** heading says when the files were last listed. A file a rule now hides never shows. If the index is off, or some sources are left out of it, the results say so: **Select** searches those sources live.

### Searching sources live

**Filter sources**, next to **List** and **Tree**, adds checkboxes. Tick sources, folders in them, or customers and folders of sources, then type: PerchTail lists every folder below them, live, and shows the matching files, also for sources left out of the index. It is slower than the index on large sources.

- **Search here** in a right-click menu does the same for that item, replacing what was ticked.
- **Add or change** goes back to the checkboxes, **Show the files** back to the results, **Stop** ends one search and **Stop all** every search, **Clear all** unticks everything.

## Tabs

Each file opens in its own tab; tabs of several sources show the source's name and a coloured dot. Hover for the source and path.

- **×** or a middle click closes a tab. Right-click it (or Menu key, Shift+F10) for **Close**, **Close others**, **Close to the left**/**right**, **Close all**, **Reload**, **Download**, **Compare with active tab** and **Copy path**.
- Drag a tab onto another to move it; a line shows on which side it will land. The tab shown stays the same, and the tabs reopen in their new order after a maintenance.
- Keyboard, anywhere in the viewer but in a text field, a list or a popup: **Alt+W** closes the tab shown, **Alt+PageUp** and **Alt+PageDown** show the previous and next tab (going round at either end), and **Alt+Shift+PageUp** and **Alt+Shift+PageDown** move the tab shown one place left or right. Ctrl+W and Ctrl+Tab stay the browser's.
- At most 30 tabs: a 31st shows "30 files are open, the most the viewer keeps at once. Close a tab to open another."
- Tabs stay open while you move around PerchTail, and close on page reload, sign-out, or when their source is disabled, deleted or no longer granted to you.

## The viewer

The viewer is read-only: nothing you do changes the file on the source. Each open is a fresh read from the source.

### Opening files

Click a file in the explorer or in search results.

A file bigger than **Open from the end above** (Settings → Explorer and limits, 50 MB by default) opens at its end: the last 1 MB, at once, Tail off, with a bar such as "Showing the last 1 MB of 300 MB":

- **Load earlier** adds the previous 1 MB at the top. Off while Tail is on ("Stop Tail to load earlier lines") and once 32 MB are loaded ("Load the whole file to see more").
- **Load whole file** opens the whole file in the same tab (with the 200 MB warning below).

Until the start is loaded, line numbers, **Go to line** and Copy lines are off ("Line numbers need the whole file"); Find all and Compare say "In the loaded part only". `.gz` files and files inside archives always open whole.

When opening a whole file takes more than a second, a bar shows its progress (for example "128 MB of 300 MB", or "128 MB" when the size isn't known, as on a push agent source whose agent is older than 1.1.0) and **Cancel**. It may say "Waiting for the source…", "Redacting…", "Finishing…" and "Receiving…". At most three files are opened whole at once per browser tab; the others show "Queued" and wait their turn. Cancel stops the read on the source (or takes a queued file out of the queue).

Opened whole, a file over 200 MB first shows a warning offering **Tail the end** (last 1 MB with Tail; not for `.gz` files or files inside archives), **Download** (if you can) and **Open anyway** (can be slow).

A `.gz` file opens decompressed; a `.zip`, `.tar.gz` or `.tgz` opens as a folder, see [Archives](#archives).

When a file can't be opened, the viewer says why, for example that it "wasn't found, or is hidden by this source's rules", or that it is over the server's size limit. **Try again** appears only when retrying may help.

On a push-agent source whose agent is older than 0.7, folders list but nothing can be opened, followed or downloaded: "This source's agent must be updated before its files can be read. Ask an administrator to update it from Settings → Agents."

### Toolbar

| Control | What it does |
|---|---|
| **Find** (Ctrl/Cmd+F) | Opens the find bar, see below. |
| **Go to line** (Ctrl/Cmd+G) | Jumps to a line number. |
| **Compare** | Pick a second file (explorer or another tab, any source) to see both side by side with their differences. **✕ Exit compare** ends it. |
| **Wrap** | Wraps long lines. |
| **Show chars** | Shows spaces, tabs and other invisible characters. |
| **Beautify** and **Minify** | JSON and XML: reformat for reading, or collapse to one line. Display only. |
| **Highlight** | Colours every occurrence of a text, or a regular expression as `re:…`, ignoring case; several, each in its own colour. **×** removes one, **Clear highlights** all. |
| **Tail** | Shows new lines as they're written, see [Tail](#tail). |
| Copy lines | Copies the selected lines with their line numbers. Off while only the end of a file is loaded. |
| Bookmark (Ctrl/Cmd+F2) | Toggles a bookmark on the current line; the arrows (Shift+F2 and F2) jump between bookmarks, and **⋯** (Bookmark actions) copies or clears them, see [Bookmarks](#bookmarks). |
| Previous and next problem | Jump between lines the severity indicators mark. |
| Reload | Reads the file again from the source. |
| Download | Downloads the file, if your role can download. |

Wrap, Show chars, highlights and bookmarks belong to the tab and are lost when it closes.

### Bookmarks

A bookmarked line is tinted and has a dot in the narrow column left of the line numbers.

- Click that column to bookmark a line, or to take its bookmark off; it is there also while the line numbers are hidden.
- With the focus in the file (click a line first): **Ctrl+F2** (Cmd+F2 on macOS) toggles the bookmark of the cursor's line, **F2** goes to the next bookmark and **Shift+F2** to the previous one, going round at either end. Without bookmarks, F2 and Shift+F2 do nothing.
- **Copy bookmarked lines** copies the bookmarked lines in their order, one per line. **Copy bookmarked lines with line numbers** puts each line's number before it, as **Copy with line numbers** does, and is hidden when that is. **Clear bookmarks** takes every bookmark of the tab off. All three are in the line's right-click menu and under the toolbar's **⋯** (Bookmark actions), while the tab has bookmarks.
- Bookmarks and highlights stay on their lines while Tail adds lines, and when Tail drops the oldest ones.

### Right-click menu

Right-click a line (or press the Menu key or Shift+F10 for the cursor's line). Only entries that apply are listed:

- **Copy** (Ctrl+C): the selection, or the whole line.
- **Copy with line numbers**.
- **Find all of selection** and **Highlight selection**: for a selection on one line.
- **Toggle bookmark** (Ctrl+F2), and, while the tab has bookmarks, **Copy bookmarked lines**, **Copy bookmarked lines with line numbers** and **Clear bookmarks**.
- **Go to line…** (Ctrl+G) and **Copy link to line** (not inside an archive).

Copy with line numbers, Go to line and Copy link to line are hidden while only the end of a file is loaded, and once Tail has dropped older lines. In any menu, arrows, Home and End move, Enter or Space chooses, Escape closes; Shift+right-click shows the browser's menu. Copying needs HTTPS (or localhost): "Copy needs a secure page (HTTPS or localhost)".

### Severity highlighting

Severity words (error, warning, info, debug) are coloured by level, and some patterns tint the whole line; your administrator sets them, for all sources or one. **Previous problem** and **Next problem** step through the marked lines.

Indicators are matched on the first 2000 characters of each line. One that takes more than a second is turned off until you reload the page: "A severity indicator took too long to match and is turned off until you reload the page:" followed by the pattern. Tell your administrator which pattern it was.

### Redacted content

When your administrator has turned on redaction, secrets and personal data (passwords, tokens, card numbers, email addresses…) are replaced on the server, or on a push agent's host, before the file reaches your browser, for every user. Each shows as `[redacted: <what it was>]`, and the toolbar counts them, for example "3 values redacted".

- A line still being written shows as `[redacted: incomplete line]` until complete; **Tail the end** starts at the next whole line.
- A line over 1 MiB keeps its start, redacted, then `[redacted: line over 1 MiB]`.
- UTF-32 content shows as `[redacted: unsupported encoding]` from where it starts; a file that is UTF-32 from the start, or compressed in a format PerchTail doesn't decompress, isn't shown.
- UTF-16 files are shown as UTF-8. Files inside `.zip` and `.tar.gz` archives open one by one, redacted; a `.gz` file opens decompressed and redacted.

See [What users see](redaction.md#what-users-see) in the redaction guide.

### Find and Find all

The find bar searches the open file, in your browser, without reading the source again:

- Type the text, with **Match case** (Aa), **Whole word** (ab) and **Regex** (.*) as needed. The bar shows "3 of 120", or "Invalid regex".
- **Enter** next, **Shift+Enter** previous, **Escape** closes.
- **Find all** (Alt+Enter) lists every matching line in a resizable panel below the file; double-click a line to jump to it.

Right-click in the Find all panel (or Menu key, Shift+F10) for **Copy selected lines**, **Copy with line numbers**, **Search in these results…**, **Exclude lines matching…** (chainable; **All results** or an earlier step goes back) and **Go to line**.

## Tail

**Tail** shows new lines as they're written, like `tail -f`. A dot on the button and the toolbar show how often it checks (1, 2, 5 or 10 seconds, set by your administrator).

- It fetches only what was appended, only for the active tab, and nothing while the browser tab is hidden.
- If you scrolled up, a button shows how many new lines arrived; click it to jump to the end.
- A rotated or truncated file is reloaded from the start, and the tab says so.
- If the file disappears or the rules come to hide it, Tail stops with "wasn't found, or is hidden by this source's rules", keeping what the tab had.
- A refusal that won't change (disabled source, agent that must be updated, content redaction can't read) stops Tail: "The tab keeps what it had; Tail stopped." A file locked on the source is tried again at the next check.
- With redaction, an unfinished line shows as `[redacted: incomplete line]` until complete.
- A tab keeps at most the last 200,000 lines; older lines are dropped and the toolbar says so. Then **Go to line** and Copy lines are off ("Line numbers need the whole file"). **Reload** reads the file again.

`.gz` files and files inside archives are reloaded whole at each check. A large file opens at its end and Tail goes on from there; for files opened whole, use **Tail the end** in the 200 MB warning. See [Opening files](#opening-files).

## Downloads

Downloads need the download capability on the source; without it, the download buttons and entries don't appear.

- **A file:** the download icon in the toolbar or the explorer, or **Download** in a right-click menu. A `.gz` file downloads decompressed, without `.gz`.
- **A folder:** its download icon or **Download as ZIP**: a ZIP of every visible file inside it, subfolders included.

Every download is a fresh read from the source and is recorded in the audit log.

When downloads are redacted too, the button is labelled **Download (redacted)** and the file usually has `.redacted` in its name (`app.redacted.log`). A whole archive is rebuilt redacted, without the files the rules hide; a folder ZIP holds every file redacted. What can't be redacted (encrypted archive members, archives inside archives, unreadable encodings or compressed formats) is left out and listed in `REDACTION-SKIPPED.txt`. See [Downloads](redaction.md#downloads) in the redaction guide.

Server limits:

- A file, or a folder's total, larger than `MAX_FETCH_MB` (2048 MB by default) is refused with a message naming the size and limit. A `.zip` on an SSH, SMB or WinRM source is read in place, so its files can be listed and opened even when the archive is larger, as long as each needs less. A `.gz` file or archive member decompressing to more than `MAX_DECOMPRESSED_MB` is refused too.
- 2 downloads or folder ZIPs in progress per user by default. When busy, PerchTail answers "try again in a few seconds".
- When the server is out of space for temporary files, downloads are refused until space is freed.

A folder ZIP streams at once, one file at a time, so the browser doesn't know its size; a file whose name wouldn't be safe to extract on every system (a backslash, a `..` or empty part, a leading `/`, a drive letter such as `C:`, or a control character) is left out, and so is one that can't be read when its turn comes (it was removed, or the source account has no permission to read it); each is listed in `SKIPPED.txt` (`REDACTION-SKIPPED.txt` when downloads are redacted) and the ZIP goes on. If the source fails midway (a lost connection, a timeout), a file is locked by another process or the files grow past the limit, the ZIP is incomplete. A folder download also ends, incomplete, when the session it was started from ends or when you can no longer download from the source, and when an administrator changes the redaction rules for it or the source's connection settings (download it again). `.gz` files go in as they are. A folder is refused before anything is sent with:

- "This folder is nested too deeply for a ZIP; narrow it to a subfolder": folders 32 or more levels down.
- "This folder has more entries than a ZIP can list; narrow it to a subfolder": a push agent cut a listing inside it short (50,000 entries).

Download a subfolder instead.

## Archives

`.zip`, `.tar.gz` and `.tgz` files appear as folders; a plain `.gz` file opens decompressed, like any file. Expand an archive to list its files, then open or download each like any other file. The source's rules apply by the path through the archive, for example `logs/old.zip/app.log`. An archive inside an archive is listed as a file and doesn't expand.

Limits:

- A `.tar.gz` or `.tgz` with more than 50,000 entries, or more than 8 MiB of names, lists only its first entries: "This archive has more entries than were read; showing the N read." Files past them can't be opened from it.
- A `.tar.gz` whose headers are too large or chained too deep, and a `.zip` with more than 50,000 entries, can't be read.
- A damaged archive: "This archive can't be read: it is damaged, or it isn't really a .zip or .tar.gz file." A `.zip` whose entries overlap, or whose member's own header names another member, gets the same answer. A damaged `.gz`: "This compressed file can't be read: it is damaged, or it isn't really a .gz file."
- A file whose name inside the archive starts with a drive letter (`C:/app.log`) is shown, opened and rebuilt without it (`app.log`).
- An encrypted `.zip` member, or one compressed with an unsupported method: "This archive member is encrypted or compressed with a method PerchTail can't read, so it can't be opened." Through a push agent, an unsupported method answers "The source returned an error".

An archive can be downloaded whole only when the rules hide none of its files on purpose; otherwise: "This archive can't be downloaded whole: open or download its files one by one." With any exclude rule on the source, a whole archive is also refused when it can't be read as an archive, its listing was cut short, or it holds another archive. With redacted downloads, it is rebuilt instead (see [Downloads](#downloads)), except a `.tar.gz` whose listing was cut short. A folder ZIP leaves such archives out and lists them in `SKIPPED.txt` (or `SKIPPED (PerchTail).txt` if the folder already has one).

## My profile

Open the menu with your name at the top right and click **My profile**.

### Name and email

A PerchTail account can change its **Display name** and **Email** (**Save**). Changing the email also asks for **Current password, to change your email**, and your previous address is told when PerchTail sends email. An unusable address is refused with "That email address can't be used. Enter another one." Your **Username** can't be changed. SSO accounts get these from the identity provider at each sign-in.

### Notifications sent to me

**Send me the alert emails of other users' notification channels** is on by default. Turned off, the alert emails of channels other users made for you stop; the emails of your own channels, and account emails such as password recovery, still come.

### Password

A PerchTail account: enter your **Current password** and a **New password** (rules shown under the field), then **Change password**. You're signed out everywhere else.

### Two-factor authentication

A PerchTail account can add a code from an authenticator app (TOTP); SSO accounts use their provider's second factor.

It is required of super admins, roles with any global capability (such as **Manage users** or **View audit log**), and every PerchTail account when **Require MFA for local accounts** is on. Such an account without it goes to **Set up two-factor authentication** after sign-in and can't use anything else until it's done (turning it off brings you back there).

To turn it on:

1. Click **Enable two-factor authentication**, enter your current password and click **Continue**.
2. Scan the QR code with your authenticator app, or enter the key shown under it.
3. Enter the 6-digit code the app shows and click **Confirm**.
4. Save the 10 backup codes (each works once, and they are shown only this time; **Copy codes** copies them). Click **Done**.

**Regenerate backup codes** replaces them with 10 new ones; **Disable MFA** turns it off and also asks for an **Authentication code** (app or backup code). Both ask for your current password. Turning it on or off signs you out everywhere else.

If you lose both your app and your backup codes, you can't sign in with that account; an administrator can't turn your two-factor authentication off from Settings.

### Groups

**Groups** lists the groups an administrator or your identity provider put you in. You hold everything your role and each group give. You can't change them here.

### Temporary access

**Temporary access** lists access you hold for a limited time, to you or through a group: the customer, folder or source, what it allows, when it ends (in your browser's time zone), the group, if any, and the reason. When it ends, or an administrator revokes it, you lose it on your next action, without signing out.

### Sessions

**Sessions** lists every browser or device signed in as you, with sign-in and last activity; **This device** is yours. **Revoke** signs another session out; on your own it is **Log out**.

## Help

Open the menu with your name at the top right and click **Help**. It shows these guides inside PerchTail, only the parts about what your role lets you do: this guide and the troubleshooting you may meet on screen for everyone, and the administrators' guides for those who administer what they describe. The guides are listed on the left (above the page on a narrow screen, under **Contents**); **Search help** finds the sections holding every word you type (the results drop down under the box: Escape or a click outside closes them, and clicking in the box opens them again), and **Previous** and **Next** move through a guide. A part your role doesn't cover says "This help section isn't available."
