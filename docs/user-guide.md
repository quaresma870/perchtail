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

- With two-factor authentication, enter the 6-digit **Authentication code** from your app, or a backup code, and click **Verify** (**Back** starts again).
- A new account, a reset password or an expired password must first **Set a new password**: enter the temporary or current password, then the new one, following the rules shown under the field.
- By default, 5 failed attempts in a row lock that username for 5 minutes, and 5 failed attempts from one address lock that address for 5 minutes. The page says "Too many failed login attempts. Try again later."

<!-- private -->
- The two-factor step can be left with **Back** to start again. The address lockout counts failures whatever the usernames; the administrator may have changed both defaults.
<!-- /private -->

### Forgotten password

When an administrator has turned on password recovery, the sign-in page shows **Forgot password?**. Enter your **Username or email** and click **Send the link**; the page answers the same whatever you entered.

- The link works once, within the time the email says (30 minutes by default); asking for another ends the earlier one.
- On **Choose a new password**, enter the **New password** and click **Set the password**. You're signed out everywhere; sign in again with the new password (and your authentication code, if you use one).
- SSO accounts, administrator accounts and accounts without an email address can't use it: ask an administrator to reset your password. No email? Check your spam folder or ask your administrator.

<!-- private -->
- The email is only sent if the account can use recovery; the identical answer means the page doesn't tell you whether an account was found.
<!-- /private -->

**With single sign-on:** click **Sign in with** and your organisation's provider, which handles your password and second factor. Your account is created at the first sign-in, and your role follows your identity provider groups at every sign-in: with no mapped group, you see nothing until an administrator maps one.

A session lasts 12 hours by default, and ends sooner after an hour without use (also by default). A running Tail counts as use; a browser left open on the explorer doesn't. Signing in with another account in the same browser ends the previous session. **Log out** is in the menu with your name at the top right, and closes your open tabs.

<!-- private -->
- The idle timeout is set by the administrator.
<!-- /private -->

## The explorer

**Viewer** in the top bar opens the explorer on the left and the viewer on the right. The explorer lists the sources you can view, as a **List** or as a **Tree** by customer and folder (sources without a customer under **No customer**). Your choice follows you to other browsers; if your administrator turned the switch off, the buttons are hidden.

<!-- private -->
- The view choice is kept on the server. With the switch off, everyone sees the same view.
<!-- /private -->

Click a source, then folders, to expand them, and files to open them. Hover over a file for its exact size and last modification. Folders come first; the file order is set by your administrator.

Only files the source's rules allow are listed. A folder whose files all turn out to be hidden shows "empty"; "Nothing visible here — check the source's rules." means the rules show nothing at the top level.

<!-- private -->
- Each file shows its size. A folder is listed when the source's rules could show some file below it.
<!-- /private -->

A link (symlink, or junction on a Windows push agent) is listed and opens only when the rules show its own path and it leads to something inside the source the rules also show, such as `current.log` pointing to today's log. Otherwise it isn't listed and opening it answers as if it didn't exist. SMB and WinRM sources never list links.

A folder or archive lists at most 5000 entries by default ("Showing the first N entries; narrow with the search."). A push agent lists at most 50,000 entries of a folder ("The source listed only part of this folder; showing the N entries it listed.").

<!-- private -->
- A link is judged both by its own name and by where it leads; one that leads out of the source or to something the rules hide isn't listed.
- The push agent message appears when it stopped at 50,000 with fewer visible entries than the listing limit.
<!-- /private -->

### Status

A coloured dot before each source shows whether it answers: reachable, failing, an agent not connected, or not checked yet. Hover for details. If your role can manage the source, **✓?** (or **Check now** in its right-click menu) checks it now.

### Refresh

Open folders are listed again every 30 seconds by default (never the file content, and not while the browser tab is hidden), and new files are marked. **⟳** lists a source or folder again at once.

<!-- private -->
- The refresh makes files that rotate in and out show up. Only the list of files is refreshed. **⟳** sits next to an expanded source or folder.
<!-- /private -->

### Right-click menus in the explorer

Right-click a file, folder, source, or a customer or folder of sources (Tree view), or press the Menu key or Shift+F10 on it. Only entries that apply and that your role allows are listed. The keys work as in the viewer's menus; Escape puts you back on the item.

<!-- private -->
- The keys are described in "Right-click menu" under "The viewer". A right-click on a link next to an item, such as its download icon, shows the browser's own menu.
<!-- /private -->

A file:

- **Open**, even while **Compare** is waiting for a file.
- **Open with Tail**, and **Open the end** (its last 1 MB, without Tail): not for `.gz` files or files inside archives.
- **Compare with active tab**, when the tab shown is another file.
- **Download**, if your role can download from the source.
- **Copy path** (for a file inside an archive: the archive's path, `›`, then its path in it) and **Copy link** (not inside an archive).

<!-- private -->
- **Open** works as a click does. **Open with Tail** opens it and turns **Tail** on. **Open the end** opens it as a file over the size your administrator set opens; a file already open just becomes the tab shown.
- **Copy path** copies its path on the source; **Copy link** an address that opens this file in PerchTail.
<!-- /private -->

A folder (a source's top folders too): **Refresh** (while expanded), **Search here** (limits the search box to this folder, see "Searching sources live"), **Collapse all**, **Download as ZIP** (if your role can download) and **Copy path**. A folder inside an archive has only **Refresh**, **Collapse all** and **Copy path**; an archive has these plus **Download**.

<!-- private -->
- **Refresh** lists it again as **⟳** does. **Search here** does as ticking it under **Filter sources** does and puts you in the box: type to list its matching files, live. **Collapse all** closes it and every folder below it. **Refresh** on a folder inside an archive reads the archive again. An archive's **Download** depends on your role being able to download from the source.
<!-- /private -->

A source: **Refresh**, **Search here** and **Collapse all**; **Check now** (if you can manage it); **Index file names now** (if your role can run it and the index is on); **Copy host**; **Edit source** and **Edit rules** (open its page in Settings, if you can manage it or its rules). The application logs source has no Copy host, Edit source nor Edit rules.

A customer or folder of sources (Tree view): **Search here** (every source in it), **Check all now** (each enabled source in it you can manage), **Expand all** and **Collapse all**.

<!-- private -->
- **Check now** checks the connection as **✓?** does. **Index file names now** lists its file names for the search now. **Copy host** copies its host name or address.
- **Check all now** checks three at a time and is listed only when there is a source to check. **Expand all** opens every customer or folder of sources below it; the sources stay as they were, since opening one lists it. **Collapse all** closes everything below it.
- Copies and **Check all now** say how they went under the search box, and **Index file names now** under the source.
<!-- /private -->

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

<!-- private -->
- The index is refreshed in the background. A hidden file never shows even if it was listed before.
<!-- /private -->

### Searching sources live

**Filter sources**, next to **List** and **Tree**, adds checkboxes. Tick sources, folders in them, or customers and folders of sources, then type: PerchTail lists every folder below them, live, and shows the matching files, also for sources left out of the index. It is slower than the index on large sources.

- **Search here** in a right-click menu does the same for that item, replacing what was ticked.
- **Add or change** goes back to the checkboxes, **Show the files** back to the results, **Stop** ends one search and **Stop all** every search, **Clear all** unticks everything.

<!-- private -->
- A live search lists folders through the source each time, hence slower. **Search here** works on a folder, source, or customer or folder of sources.
<!-- /private -->

## Tabs

Each file opens in its own tab; tabs of several sources show the source's name and a coloured dot. Hover for the source and path.

- **×** or a middle click closes a tab. Right-click it (or Menu key, Shift+F10) for **Close**, **Close others**, **Close to the left**/**right**, **Close all**, **Reload**, **Download**, **Compare with active tab** and **Copy path**.
- At most 30 tabs: a 31st shows "30 files are open, the most the viewer keeps at once. Close a tab to open another."
- Tabs stay open while you move around PerchTail, and close on page reload, sign-out, or when their source is disabled, deleted or no longer granted to you.

<!-- private -->
- Tabs from several sources can be open side by side; the source's name comes before the file name.
- **Close to the left** and **Close to the right** appear when there are tabs on that side; **Download** if your role can download from its source; **Compare with active tab** on a tab other than the one shown; **Copy path** copies the file's path on the source (for a file inside an archive, the archive's path, then `›` and the file's path in it). Closing several tabs at once closes each as **×** would.
<!-- /private -->

## The viewer

The viewer is read-only: nothing you do changes the file on the source. Each open is a fresh read from the source.

### Opening files

Click a file in the explorer or in search results.

A file bigger than **Open from the end above** (Settings → Explorer and limits, 50 MB by default) opens at its end: the last 1 MB, at once, Tail off, with a bar such as "Showing the last 1 MB of 300 MB":

- **Load earlier** adds the previous 1 MB at the top. Off while Tail is on ("Stop Tail to load earlier lines") and once 32 MB are loaded ("Load the whole file to see more").
- **Load whole file** opens the whole file in the same tab (with the 200 MB warning below).

Until the start is loaded, line numbers, **Go to line** and Copy lines are off ("Line numbers need the whole file"); Find all and Compare say "In the loaded part only". `.gz` files and files inside archives always open whole.

<!-- private -->
- Opening at the end doesn't copy the whole file from the source first. The bar says how much of the file is shown. **Load earlier** keeps the lines on screen where they are; it is off while Tail is on because Tail drops the oldest lines; when the start of the file is reached, the bar goes. **Load whole file** opens it as any other file.
- The line numbers are hidden because the lines aren't counted from the start of the file. Find, Find all, highlights, bookmarks and the next and previous problem work on what is loaded. Tail goes on from the end. **Reload** reads the end again.
<!-- /private -->

When opening a whole file takes more than a second, a bar shows its progress (for example "128 MB of 300 MB", or "128 MB" when the size isn't known, as on a push agent source, whose agent says the size only once it has sent the file) and **Cancel**. It may say "Waiting for the source…", "Redacting…", "Finishing…" and "Receiving…". At most three files are opened whole at once per browser tab; the others show "Queued" and wait their turn. Cancel stops the read on the source (or takes a queued file out of the queue).

<!-- private -->
- The bar shows the file's name and source. The size isn't known when the source didn't give it, as with a push agent. "Waiting for the source…" is before the first byte arrives, "Redacting…" while redaction runs on what was copied, "Finishing…" when the copy is over on the server but the file hasn't started reaching the browser, "Receiving…" while the browser downloads it.
- A file keeps its place among the three opening at once until it has reached the browser; queued files wait in the order you opened them. Cancel closes what was opening, without a message; for **Load whole file**, the tab keeps the end it had.
- Over WinRM the bar moves as the data arrives; with a JEA endpoint it moves in steps of 4 MB, the size of what PowerShell sends at a time.
- The bars are listed in the order the files were opened, and with more than three they scroll in an area about three bars high, so the file you are reading stays in place.
<!-- /private -->

Opened whole, a file over 200 MB first shows a warning offering **Tail the end** (last 1 MB with Tail; not for `.gz` files or files inside archives), **Download** (if you can) and **Open anyway** (can be slow).

A `.gz` file opens decompressed; a `.zip`, `.tar.gz` or `.tgz` opens as a folder, see [Archives](#archives).

When a file can't be opened, the viewer says why, for example that it "wasn't found, or is hidden by this source's rules", or that it is over the server's size limit. **Try again** appears only when retrying may help.

<!-- private -->
- **Tail the end** uses the same bar as a file opened at its end. **Open anyway** loads the whole file into the browser tab.
- "Wasn't found, or is hidden" is the same message whether the file is gone from the source or hidden. **Try again** appears for example when PerchTail is busy or the file is locked on the source, not for a refusal that won't change, such as a disabled source, an agent that must be updated, an archive that can't be read, an encrypted archive member or content redaction can't read.
<!-- /private -->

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
| Bookmark | Toggles a bookmark on the current line; the arrows jump between bookmarks. |
| Previous and next problem | Jump between lines the severity indicators mark. |
| Reload | Reads the file again from the source. |
| Download | Downloads the file, if your role can download. |

Wrap, Show chars, highlights and bookmarks belong to the tab and are lost when it closes.

### Right-click menu

Right-click a line (or press the Menu key or Shift+F10 for the cursor's line). Only entries that apply are listed:

- **Copy** (Ctrl+C): the selection, or the whole line.
- **Copy with line numbers**.
- **Find all of selection** and **Highlight selection**: for a selection on one line.
- **Toggle bookmark**, **Go to line…** (Ctrl+G) and **Copy link to line** (not inside an archive).

Copy with line numbers, Go to line and Copy link to line are hidden while only the end of a file is loaded, and once Tail has dropped older lines. In any menu, arrows, Home and End move, Enter or Space chooses, Escape closes; Shift+right-click shows the browser's menu. Copying needs HTTPS (or localhost): "Copy needs a secure page (HTTPS or localhost)".

<!-- private -->
- A right-click on a line outside the selection moves the cursor to that line first. **Copy with line numbers** works as the toolbar's Copy lines. **Find all of selection** lists every line holding the selected text, as written, in the Find all panel. **Highlight selection** adds it as **Highlight** does. **Toggle bookmark** acts on the line you right-clicked. **Copy link to line** copies an address that opens this file at this line in PerchTail.
- Escape puts you back where you were. A click outside the menu, or scrolling, closes it too.
<!-- /private -->

### Severity highlighting

Severity words (error, warning, info, debug) are coloured by level, and some patterns tint the whole line; your administrator sets them, for all sources or one. **Previous problem** and **Next problem** step through the marked lines.

Indicators are matched on the first 2000 characters of each line. One that takes more than a second is turned off until you reload the page: "A severity indicator took too long to match and is turned off until you reload the page:" followed by the pattern. Tell your administrator which pattern it was.

<!-- private -->
- The indicators are matched apart from the page, so they can't freeze it. The second counts in all over the lines in view (or over the whole file, for **Previous problem** and **Next problem**). The other indicators keep working.
<!-- /private -->

### Redacted content

When your administrator has turned on redaction, secrets and personal data (passwords, tokens, card numbers, email addresses…) are replaced on the server, or on a push agent's host, before the file reaches your browser, for every user. Each shows as `[redacted: <what it was>]`, and the toolbar counts them, for example "3 values redacted".

- A line still being written shows as `[redacted: incomplete line]` until complete; **Tail the end** starts at the next whole line.
- A line over 1 MiB keeps its start, redacted, then `[redacted: line over 1 MiB]`.
- UTF-32 content shows as `[redacted: unsupported encoding]` from where it starts; a file that is UTF-32 from the start, or compressed in a format PerchTail doesn't decompress, isn't shown.
- UTF-16 files are shown as UTF-8. Files inside `.zip` and `.tar.gz` archives open one by one, redacted; a `.gz` file opens decompressed and redacted.

See [What users see](redaction.md#what-users-see) in the redaction guide.

<!-- private -->
- Each replaced value is highlighted. UTF-32 is an encoding redaction can't read.
<!-- /private -->

### Find and Find all

The find bar searches the open file, in your browser, without reading the source again:

- Type the text, with **Match case** (Aa), **Whole word** (ab) and **Regex** (.*) as needed. The bar shows "3 of 120", or "Invalid regex".
- **Enter** next, **Shift+Enter** previous, **Escape** closes.
- **Find all** (Alt+Enter) lists every matching line in a resizable panel below the file; double-click a line to jump to it.

Right-click in the Find all panel (or Menu key, Shift+F10) for **Copy selected lines**, **Copy with line numbers**, **Search in these results…**, **Exclude lines matching…** (chainable; **All results** or an earlier step goes back) and **Go to line**.

<!-- private -->
- The bar shows which match you're on and how many there are. Find all highlights each match; drag the panel's top edge to resize it.
- Entries that need selected lines are listed only when some are selected. Select lines with click, Ctrl/Cmd+click, Shift+click or Ctrl/Cmd+A, or **Select all**. **Search in these results…** keeps only the lines that also match another search; **Exclude lines matching…** removes those that match it. **Go to line** jumps to the selected line.
- Find and Find all work on what the tab holds.
<!-- /private -->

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

<!-- private -->
- The toolbar shows, for example, "every 2 s". Tail doesn't move you when you have scrolled up.
- Rotation or truncation means the file shrank, or its start changed.
- When the server refuses a check, the viewer shows why.
- With redaction, the count of redacted values follows what the tab still holds; an unfinished line is shown complete when a later check finds it so.
- Once lines are dropped, the line numbers aren't the file's, and the right-click menu leaves out Copy with line numbers, Go to line and Copy link to line.
- `.gz` files and files inside archives can't be read from where Tail left off, hence the reload.
<!-- /private -->

## Downloads

Downloads need the download capability on the source; without it, the download buttons and entries don't appear.

- **A file:** the download icon in the toolbar or the explorer, or **Download** in a right-click menu. A `.gz` file downloads decompressed, without `.gz`.
- **A folder:** its download icon or **Download as ZIP**: a ZIP of every visible file inside it, subfolders included.

Every download is a fresh read from the source and is recorded in the audit log.

<!-- private -->
- **Download** is in the right-click menu of the file or of its tab.
<!-- /private -->

When downloads are redacted too, the button is labelled **Download (redacted)** and the file usually has `.redacted` in its name (`app.redacted.log`). A whole archive is rebuilt redacted, without the files the rules hide; a folder ZIP holds every file redacted. What can't be redacted (encrypted archive members, archives inside archives, unreadable encodings or compressed formats) is left out and listed in `REDACTION-SKIPPED.txt`. See [Downloads](redaction.md#downloads) in the redaction guide.

<!-- private -->
- This applies when redaction is on and the administrator has left downloads redacted too. **Download (redacted)** is the button's tooltip; what you download is redacted the same way as in the viewer. `REDACTION-SKIPPED.txt` sits inside the archive or ZIP.
<!-- /private -->

Server limits:

- A file, or a folder's total, larger than `MAX_FETCH_MB` (2048 MB by default) is refused with a message naming the size and limit. A `.zip` on an SSH, SMB or WinRM source is read in place, so its files can be listed and opened even when the archive is larger, as long as each needs less. A `.gz` file or archive member decompressing to more than `MAX_DECOMPRESSED_MB` is refused too.
- 2 downloads or folder ZIPs in progress per user by default. When busy, PerchTail answers "try again in a few seconds".
- When the server is out of space for temporary files, downloads are refused until space is freed.

A folder ZIP streams at once, one file at a time, so the browser doesn't know its size; if something fails midway (a source error, a file that grew past the limit), the ZIP is incomplete. `.gz` files go in as they are. A folder is refused before anything is sent with:

- "This folder is nested too deeply for a ZIP; narrow it to a subfolder": folders 32 or more levels down.
- "This folder has more entries than a ZIP can list; narrow it to a subfolder": a push agent cut a listing inside it short (50,000 entries).

Download a subfolder instead.

<!-- private -->
- A folder ZIP is streamed while it is built, in order: each file, archives included, is read from the source only when its turn comes; a failure once it has started stops the download short.
- A folder ZIP holds every visible file below the folder or nothing, hence the refusals before download.
<!-- /private -->

## Archives

`.zip`, `.tar.gz` and `.tgz` files appear as folders; a plain `.gz` file opens decompressed, like any file. Expand an archive to list its files, then open or download each like any other file. The source's rules apply by the path through the archive, for example `logs/old.zip/app.log`. An archive inside an archive is listed as a file and doesn't expand.

<!-- private -->
- A plain `.gz` file isn't an archive. An archive's list is kept while it stays expanded.
<!-- /private -->

Limits:

- A `.tar.gz` or `.tgz` with more than 50,000 entries, or more than 8 MiB of names, lists only its first entries: "This archive has more entries than were read; showing the N read." Files past them can't be opened from it.
- A `.tar.gz` whose headers are too large or chained too deep, and a `.zip` with more than 50,000 entries, can't be read.
- A damaged archive: "This archive can't be read: it is damaged, or it isn't really a .zip or .tar.gz file." A damaged `.gz`: "This compressed file can't be read: it is damaged, or it isn't really a .gz file."
- An encrypted `.zip` member, or one compressed with an unsupported method: "This archive member is encrypted or compressed with a method PerchTail can't read, so it can't be opened." Through a push agent, an unsupported method answers "The source returned an error".

<!-- private -->
- Entries count files, folders and links together. When the entries read fill the listing limit, the explorer says "Showing the first N entries; narrow with the search." instead. "Chained too deep" means deeper than PerchTail follows.
- A damaged archive includes another kind of file under an archive's name; the message is given when you expand it or open or download a file inside it.
- The encrypted member refusal applies to open and download. The agent case is a source read through a push agent that reads archives on its host (every agent from 0.7, with or without redaction), when the agent can't read the compression method.
<!-- /private -->

An archive can be downloaded whole only when the rules hide none of its files on purpose; otherwise: "This archive can't be downloaded whole: open or download its files one by one." With any exclude rule on the source, a whole archive is also refused when it can't be read as an archive, its listing was cut short, or it holds another archive. With redacted downloads, it is rebuilt instead (see [Downloads](#downloads)), except a `.tar.gz` whose listing was cut short. A folder ZIP leaves such archives out and lists them in `SKIPPED.txt` (or `SKIPPED (PerchTail).txt` if the folder already has one).

<!-- private -->
- The files you can see in a refused archive still open and download one by one. The rebuilt `.tar.gz` with a cut-short listing is refused. The skip list is inside the ZIP.
<!-- /private -->

## My profile

Open the menu with your name at the top right and click **My profile**.

### Name and email

A PerchTail account can change its **Display name** and **Email** (**Save**). Changing the email also asks for **Current password, to change your email**, and your previous address is told when PerchTail sends email. An unusable address is refused with "That email address can't be used. Enter another one." Your **Username** can't be changed. SSO accounts get these from the identity provider at each sign-in.

<!-- private -->
- An unusable address is, for example, one another account already has; the message doesn't say why. The display name is shown in the top bar.
<!-- /private -->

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

<!-- private -->
- The backup codes work in place of a code from the app. **Require MFA for local accounts** is turned on by an administrator.
<!-- /private -->

### Groups

**Groups** lists the groups an administrator or your identity provider put you in. You hold everything your role and each group give. You can't change them here.

### Temporary access

**Temporary access** lists access you hold for a limited time, to you or through a group: the customer, folder or source, what it allows, when it ends (in your browser's time zone), the group, if any, and the reason. When it ends, or an administrator revokes it, you lose it on your next action, without signing out.

### Sessions

**Sessions** lists every browser or device signed in as you, with sign-in and last activity; **This device** is yours. **Revoke** signs another session out; on your own it is **Log out**.

## Help

Open the menu with your name at the top right and click **Help**. It shows these guides inside PerchTail, only the parts about what your role lets you do: this guide and the troubleshooting you may meet on screen for everyone, and the administrators' guides for those who administer what they describe. The guides are listed on the left (above the page on a narrow screen, under **Contents**); **Search help** finds the sections holding every word you type (the results drop down under the box: Escape or a click outside closes them, and clicking in the box opens them again), and **Previous** and **Next** move through a guide. A part your role doesn't cover says "This help section isn't available."
