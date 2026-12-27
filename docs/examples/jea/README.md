# PerchTail read-only JEA endpoint

> **WinRM is deprecated** because of the protocol itself: WinRM carries file content as base64 text inside SOAP messages, through a remote PowerShell, so a read is many times slower than with the agent, SSH or SMB, and nothing on PerchTail's side can make it fast. This endpoint is for existing WinRM sources until they are [moved](../../source-setup.md#moving-a-winrm-source) to the push agent, SMB or OpenSSH.

A Just Enough Administration (JEA) endpoint for PerchTail's WinRM sources. With it, the account PerchTail uses needs **no administrator rights and no remote shell**: it can call five read-only functions, and nothing else.

| Function | What it does |
|---|---|
| `Get-PerchTailRoots` | The folders PerchTail may read |
| `Get-PerchTailListing -Path` | A folder's files and subfolders (name, size, last write) |
| `Get-PerchTailSize -Path` | A file's size |
| `Read-PerchTailBlock -Path -Offset -Length` | Up to 4 MiB of a file |
| `Read-PerchTailRange -Path -Offset -Length -HeadLength` | A range and the file's start, for Tail (incremental follow) |

Every function:

- accepts only paths under the folders in `%ProgramData%\PerchTail\jea-roots.txt`, after resolving `..`;
- refuses a path that goes through a junction or symbolic link below one of those folders, without following it, and lists none;
- checks, on the handle of each file it opens to read, that the file opened is the path asked for (`GetFinalPathNameByHandle`); the module defines that call once, with `Add-Type`, when the endpoint loads it;
- says when a path asked for as a file is a folder, and answers a file deleted between that check and its open as not found;
- only reads: files are opened with `FileShare.ReadWrite | Delete`, so a log a service is still writing can be read, and nothing is ever written;
- runs as the connecting account (no virtual account), so that account's own NTFS permissions still apply.

The endpoint runs in `NoLanguage` mode (`RestrictedRemoteServer`): PerchTail calls the functions by name, with typed parameters, and can't run anything else.

## Install

The host must allow `Add-Type`, which the module runs as the endpoint loads it: where AppLocker, WDAC or an antivirus blocks it, PerchTail can't read files through the endpoint. Allow it before you register the role, or [move the source](../../source-setup.md#moving-a-winrm-source).

On the Windows host, as an administrator, from a copy of this folder:

```powershell
.\Register-PerchTailJea.ps1 -Group 'CONTOSO\PerchTail Readers' -Roots 'D:\Logs', 'C:\inetpub\logs'
```

- `-Group`: the group (or account) of PerchTail's WinRM credential. It needs no other rights: not Administrators, not Remote Management Users, not the WinRM `RootSDDL`.
- `-Roots`: the folders PerchTail may read. A source's **Base path** must be one of them or inside one.
- `-Name` (default `PerchTail`): the endpoint name to put in the source's **JEA endpoint** field.

Run it again to change the folders or the group, and after upgrading PerchTail when the [upgrade notes](../../upgrade.md) say the role changed: an endpoint keeps the module it was registered with until then. `Get-Module -ListAvailable PerchTail.Jea` shows the version installed (1.1.0 for this one). Remove it with (use the `-Name` you chose, if not `PerchTail`):

```powershell
Unregister-PSSessionConfiguration -Name PerchTail
Remove-Item "$env:ProgramFiles\WindowsPowerShell\Modules\PerchTail.Jea" -Recurse
Remove-Item "$env:ProgramData\PerchTail\jea-roots.txt"
```

## In PerchTail

Edit the WinRM source and set **JEA endpoint** to `PerchTail` (or the `-Name` you chose). Keep **Scheme** on HTTPS, with the listener's CA certificate in **CA certificate** if needed. **Browse…** next to **Base path** then lists the allowed folders. Save, and click **Test connection** on the source's page.

## Files

- `PerchTail.Jea/PerchTail.Jea.psm1` -- the functions.
- `PerchTail.Jea/RoleCapabilities/PerchTailReader.psrc` -- the role: those functions and nothing else visible.
- `PerchTail.pssc` -- the endpoint: `NoLanguage`, no virtual account, the role for the given group. Transcripts are off, since they would record file contents; turn them on in this file if you want them.
- `Register-PerchTailJea.ps1` -- installs the module, writes the roots file (changeable by administrators only) and registers the endpoint.
