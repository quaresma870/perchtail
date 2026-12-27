# Preparing a source server for PerchTail

PerchTail reaches a host through the push agent, a small binary on the host that dials *out* to PerchTail, or with nothing installed over SSH/SFTP, SMB or WinRM (deprecated), each with a **dedicated, least-privilege account**. This guide helps you choose, and covers what to configure on the host before you add it under **Settings → Sources**.

## Choosing how to reach a host

All five ways read the same files under the same rules and send nothing ahead of time.

| | Push agent | SSH / SFTP | SMB | WinRM (deprecated) | Local disk |
|---|---|---|---|---|---|
| Hosts | Linux (amd64, arm64), Windows (amd64) | Linux, Windows with OpenSSH | Windows shares, Samba | Windows | the PerchTail host |
| Connection | outbound from the host over `wss://`: no inbound port | inbound, TCP 22 | inbound, TCP 445 | inbound, TCP 5986 (5985 over HTTP) | none |
| Host needs | the agent, as a service | an SSH server and an account | a share of the log folder and an account | a WinRM HTTPS listener, an account, ideally the JEA endpoint | nothing |
| PerchTail stores | a hash of the enrollment token, no login credential | the key or password, encrypted | the password, encrypted | the password, encrypted | nothing |
| Large files | fastest | fastest | fast | much slower | read in place |
| Redaction | on the host: content leaves it redacted | on the PerchTail server | on the server | on the server | on the server |
| Archives | listed and extracted on the host | `.zip` read in place; `.tar.gz` copied whole | as SSH | as SSH | read on the PerchTail host |
| Links | followed only inside the base path to what the rules show | as the agent | never followed | never followed | as SSH |
| Can read | only `PERCHTAIL_BASE_PATH` | what the account can read | the share and its NTFS permissions | NTFS permissions and the JEA role's folders | under `LOCAL_SOURCE_ROOTS` |
| Updates | from Settings → Agents, signed releases only | the host's own | the host's own | the host's own | none |

### Why the push agent

- **No inbound port and no login account.** The agent dials out over `wss://`. PerchTail keeps only a hash of a per-source enrollment token, shown once; regenerating it disconnects the old agent.
- **It reads only its folder**, `PERCHTAIL_BASE_PATH`, checked on the host for every path, and never sends files on its own.
- **Content leaves the host redacted** when redaction applies; the server rejects any answer not redacted with the rules it sent and by the same redaction engine version as the server's (agents from 1.1.0; see [Where content is redacted](redaction.md#where-content-is-redacted)).
- **Only what is asked for travels**: archives are listed and extracted on the host.
- **Links are checked where they lead**, so a link swapped in between isn't followed.
- **Signed upgrades from the portal** (Settings → Agents), only to a newer release signed with the release key; `PERCHTAIL_REMOTE_UPGRADE=false` turns this off on a host.
- **As fast as SSH**, far faster than WinRM.

See [Agent](#agent-push-agent-for-hosts-not-reachable-inbound) below and [agent-service.md](agent-service.md).

### Which to use

- **The push agent** wherever you can install it, on Linux and on Windows.
- Where you can't: **SSH / SFTP** on Linux; on Windows, an **SMB** share of the log folder, or the **OpenSSH server** that comes with Windows (see [Moving a WinRM source](#moving-a-winrm-source) for its setup).
- **Local disk** for logs already on the PerchTail host.
- **WinRM** only for existing sources, until they are moved. It is deprecated in 1.0 because of the protocol itself: WinRM carries file content as base64 text inside SOAP messages, through a remote PowerShell, so a read is many times slower than with the agent, SSH or SMB, and nothing on PerchTail's side can make it fast. It keeps working through 1.x, gets no further performance work, and will be removed in a later major release. The source editor and sources list mark it.

## At a glance

| Protocol | Used for | Default port | Account type | Key restriction |
|---|---|---|---|---|
| SSH/SFTP | Linux | 22 | dedicated OS user, key-based | SFTP-only chroot jail |
| SMB | Windows shares | 445 | dedicated local/domain user | share + NTFS ACL scoped to one folder |
| WinRM (deprecated) | Windows, existing sources until they are [moved](#moving-a-winrm-source) | 5986 (HTTPS) / 5985 | dedicated account behind the read-only JEA endpoint (or, without it, remote-shell rights) | NTFS read ACLs; the JEA role's allowed folders |
| Agent | Any host not reachable inbound | outbound only, no listener | enrollment token, not a login account | `PERCHTAIL_BASE_PATH` scopes what it can read |
| Local disk | Directories on the PerchTail host (e.g. a read-only bind mount) | n/a | none | off unless the operator sets `LOCAL_SOURCE_ROOTS` |

## Principles that apply to every protocol

- **One dedicated, read-only account per source.** Never a personal or admin account, never shared across sources or customers. It only needs to list folders and read files.
- **OS permissions are the real boundary.** PerchTail's rules decide what is *visible*; the account should only be able to read what should be reachable. Scope both.
- **Include rules follow the source's filesystem**: case-insensitive on SMB, WinRM and Windows agents, case-sensitive elsewhere. Exclude rules ignore case everywhere. Non-canonical paths (`./x`, `a//b`, backslashes; on Windows trailing dots or spaces and 8.3 names like `PROGRA~1`) are refused, so an exclude rule can't be sidestepped.
- **Rules decide which folders show up.** A folder appears only if a file below it could be visible: `exclude secret/**` hides `secret` entirely, and with no rules nothing shows. To hide a folder reliably use a glob exclude like `folder/**` (regex rules are treated conservatively).
- **Rules reach inside archives**, by path through the archive (`logs/old.zip/app.log`). An archive holding a file an exclude rule hides can't be opened or downloaded whole (its other files still can, one by one), and a folder ZIP leaves it out and lists it in `SKIPPED.txt`; the audit log records why. Archives that can't be read, or that hold another archive, are refused whole when the source has an exclude rule.
- **Links are judged by where they lead.** On SSH, local and agent sources, a link is listed and read only when it leads inside the base path to something the rules show; otherwise it answers 404, audited with the reason `link_target_hidden`. After opening a file or folder, PerchTail checks that it is still the one the rules were checked on, and refuses it the same way otherwise, audited with the reason `changed_during_read`. On SSH this narrows, but doesn't close, the window of a change made on the server during a read, as SFTP has no way to open a file without following a link: where someone who must not see some files can write to a folder PerchTail reads, use the push agent. SMB and WinRM never follow a junction or symlink: besides checking every folder of the path before opening it, they check the file they opened, on its handle, and refuse one that isn't the path asked for, with a 404 audited as `link_target_hidden` (before SMB 3.1.1 the check can't cover the folders above the file: see [SMB](#4-protocol-version-and-auth)).
- **Rules are by path, so a hard link counts as the file it names.** A hard link in a visible folder to a hidden file on the same filesystem shows that file's content. Treat anyone who can create links in a visible folder as someone who can read whatever the source's account can read.
- **SSH, SMB and WinRM need inbound access** from PerchTail on their port. If the host can't accept inbound connections, use the [agent](#agent-push-agent-for-hosts-not-reachable-inbound).
- **The credential lives only in PerchTail**, encrypted with a key derived from `CREDENTIAL_ENCRYPTION_KEY` ([credential-key-rotation.md](credential-key-rotation.md)). Don't reuse it, and rotate it like any service account credential.

## SSH / SFTP (Linux sources)

### 1. Create a dedicated account

```bash
sudo useradd -m -s /usr/sbin/nologin perchtail
```

The account never gets an interactive shell, only SFTP.

### 2. Generate and install a key pair

One key per source, without a passphrase (PerchTail would have to store it next to the key; the key itself is encrypted at rest), so a key with a passphrase is refused. Ed25519, ECDSA and RSA, in OpenSSH or PEM format, are accepted:

```bash
ssh-keygen -t ed25519 -N "" -f perchtail_<source-name> -C "perchtail"
```

Install only the **public** key on the source:

```bash
sudo mkdir -p /home/perchtail/.ssh
sudo cp perchtail_<source-name>.pub /home/perchtail/.ssh/authorized_keys
sudo chown -R perchtail:perchtail /home/perchtail/.ssh
sudo chmod 700 /home/perchtail/.ssh
sudo chmod 600 /home/perchtail/.ssh/authorized_keys
```

Paste the **private** key into the source's credential field, and disable password authentication for this account.

### 3. Restrict it to SFTP (required), and optionally chroot it

With a `nologin` shell, SFTP only works through sshd's internal SFTP server (otherwise the client fails with `Received message too long 1416128883`), so this block is **required**:

```
Match User perchtail
    ForceCommand internal-sftp
    PermitTTY no
    AllowTcpForwarding no
    X11Forwarding no
```

**Optional: chroot the account.** Every component of the chroot path must be owned by root and not group- or world-writable, which `/var/log` isn't on Debian/Ubuntu ("bad ownership or modes for chroot directory component"). Use a read-only bind mount:

```
# /etc/fstab
/var/log/appname  /srv/sftp/appname  none  bind,ro  0 0
```

```
Match User perchtail
    ForceCommand internal-sftp
    ChrootDirectory /srv/sftp          # root:root 755
    PermitTTY no
    AllowTcpForwarding no
    X11Forwarding no
```

**With a chroot, the Base path is relative to the chroot**: `/appname` here, not `/var/log/appname` (which gives "Not found on the source").

Restart `sshd` after editing.

On RHEL/Rocky with SELinux enforcing, SFTP reads of `var_log_t` files work without extra policy when the account isn't chrooted; a chroot under SELinux hasn't been tested yet.

### 4. Grant read access to the log directories

Add `perchtail` to the log-owning group (`adm` on Debian/Ubuntu), or set ACLs, including a default ACL so rotated files stay readable:

```bash
sudo setfacl -R -m u:perchtail:rX /var/log/appname
sudo setfacl -R -d -m u:perchtail:rX /var/log/appname   # default ACL for new/rotated files
```

PerchTail refuses any path that resolves outside the base path, symlinks included, and hides links to files the rules hide. A chroot is still recommended as an OS-level boundary.

### 5. Firewall

Allow TCP 22 (or your custom SSH port) inbound from the PerchTail connector's IP only.

### 6. Host-key pinning

PerchTail never negotiates CBC ciphers (3DES included) or SHA-1 and MD5 MACs. Any OpenSSH since 6.2 (2013) and Windows' OpenSSH offer what it uses (CTR or GCM ciphers, SHA-2 MACs, Ed25519, ECDSA or RSA with SHA-2 host keys).

Host keys are pinned in `SSH_KNOWN_HOSTS_PATH` (`/data/db/ssh_known_hosts` in Docker); a changed key fails the connection. Deleting a source, or changing its host or port, removes a key no other source uses (audited `source.pins_removed`). `SSH_HOST_KEY_POLICY` decides what happens the first time:

- `tofu` (default) pins the key on first connect, logged as `ssh.host_key_pinned` with its `SHA256:` fingerprint. Compare it with `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the server.
- `strict` refuses unknown hosts. Add each one first, from a trusted machine, checking the fingerprint:

  ```bash
  ssh-keyscan -p 22 app01.example.com >> /data/db/ssh_known_hosts
  ```

## SMB (Windows shares)

### 1. Create a dedicated account

A local or domain account such as `svc-perchtail`, with no admin rights and, if your policy allows, no interactive logon.

### 2. Scope the share

Share exactly the log folder, on whatever drive it is:

```powershell
New-SmbShare -Name "AppLogs" -Path "C:\ProgramData\AppName\Logs" -ReadAccess "DOMAIN\svc-perchtail"
```

**Don't use `C$` or any `<drive>$` admin share** (PerchTail refuses them): it exposes the whole drive and only lets local Administrators connect. For logs in several places, create one share per folder and add them as [several folders of one source](#several-folders-in-one-source), or use the [push agent](#agent-push-agent-for-hosts-not-reachable-inbound).

### 3. Match the NTFS ACL to the share

Share and NTFS permissions both apply: give the account read on the same folder in both.

```powershell
icacls "C:\ProgramData\AppName\Logs" /grant "DOMAIN\svc-perchtail:(OI)(CI)RX"
```

### 4. Protocol version and auth

- Require SMB 3; disable SMBv1. Prefer a server that speaks **SMB 3.1.1** (Windows Server 2016 and later, Windows 10 and later): only there can PerchTail ask the server, on the file it opened, where that file really is.
- Links: PerchTail refuses junctions and symlinks below the share, checking each folder of a path before opening the file, then the opened file itself, which must not be a link. On SMB 3.1.1 it also asks the server for the opened file's real name and refuses it unless it is the path asked for (404, audited as `link_target_hidden`). Before SMB 3.1.1 PerchTail can't ask, so the check doesn't cover the folders above the file: a junction created in one of them during a read isn't noticed. Don't let others create links in the shared folder, or use the [push agent](#agent-push-agent-for-hosts-not-reachable-inbound), which checks where every file really is on the same open file.
- A server that negotiates SMB 3.1.1 must answer that question (FileNormalizedNameInformation) on every file PerchTail opens. Windows does; a Samba server must implement it too. One that answers with an error instead reads nothing: the viewer says "The SMB server didn't confirm where the opened file is (FileNormalizedNameInformation, NT status …)", and PerchTail's log has `smb.normalized_name_unavailable` with the NT status. Update the server, or reach the host with the [push agent](#agent-push-agent-for-hosts-not-reachable-inbound).
- PerchTail authenticates with NTLM (never Kerberos): require NTLMv2 at least.
- **Require signing** (under **SMB security**, `smb_require_signing` in a bulk import) is on by default; turn it off only for a server that can't sign (the source page then warns). **Encrypt (SMB 3)** (`smb_encrypt`) asks for encryption and refuses a server that can't; it starts ticked in the editor, and is off when an API call or bulk import doesn't set it.

### 5. Firewall

Allow TCP 445 inbound from the PerchTail connector's IP only.

## WinRM (Windows, fallback when SMB isn't open)

> **WinRM is deprecated** because of the protocol itself: WinRM carries file content as base64 text inside SOAP messages, through a remote PowerShell, so a read is many times slower than with the agent, SSH or SMB, and nothing on PerchTail's side can make it fast ([Large files](#4-large-files)). It works through 1.x and will be removed in a later major release. For new Windows sources use the agent, an SMB share or OpenSSH ([Choosing how to reach a host](#choosing-how-to-reach-a-host)), and [move existing ones](#moving-a-winrm-source).

> **Two ways to connect, very different in what the credential can do:**
>
> - **The read-only JEA endpoint (recommended).** Set **JEA endpoint (optional)**. The endpoint only lists and reads files under the folders you allow, refusing links; the account needs no admin rights and no remote shell. See step 2, option A.
> - **A WinRS remote shell** (JEA endpoint empty). The account must be a local **Administrator** or be granted in the WinRM `RootSDDL` (`GXGR`): either way it has a **full remote shell**. See step 2, option B.

Either way, every folder of a path is checked for junctions and symlinks before a file is opened, and the file opened is checked on its handle (`GetFinalPathNameByHandle`) to be the path asked for; one that isn't is refused with a 404 audited as `link_target_hidden`. Over a WinRS shell each read, each Tail poll included, defines that call with `Add-Type`, which compiles it on the host: its PowerShell must allow `Add-Type`, and the C# compiler and the account's `%TEMP%` folder must not be blocked (by AppLocker, WDAC or an antivirus), or the source can't read files. The JEA role defines it the same way, once, when the endpoint loads, so its host must allow it too. Over a WinRS shell that compilation takes about half a second per read, so Tail is slow; the [push agent](#agent-push-agent-for-hosts-not-reachable-inbound) has none of this. Each command goes to the host on cmd.exe's command line (about 8,000 characters once encoded), which still leaves room for a Windows path (base path included) of at least 353 characters, however long the base path is, past the usual 260: a longer path answers as a file that isn't there, audited with the reason `path_too_long`.

Over WinRM, a path longer than Windows' classic limit (260 characters, base path included) can't be read with Windows PowerShell 5.1: it answers as one that isn't there. An SMB source reads longer paths.

### 1. Enable WinRM over HTTPS

```powershell
winrm quickconfig
```

Add an HTTPS listener (port 5986) and set **Scheme** to HTTPS (the default). For an internal or self-signed CA, paste its certificate (PEM) into **CA certificate (PEM, optional)**: it is trusted for that source only. Plain HTTP (5985) doesn't authenticate the server: use it only on a network you control.

### 2. Create a dedicated account

A dedicated account such as `svc-perchtail`, for this host only, with NTFS read access to the log folders only.

**Option A -- the read-only JEA endpoint (recommended).** Put the account in a group of its own, copy [`docs/examples/jea`](examples/jea) to the host, and run as an administrator:

```powershell
.\Register-PerchTailJea.ps1 -Group 'CONTOSO\PerchTail Readers' -Roots 'D:\Logs', 'C:\inetpub\logs'
```

This registers the endpoint `PerchTail`, allowed to read only those folders. Set **JEA endpoint** to `PerchTail`; the **Base path** must be one of those folders or inside one. The account needs nothing else. Its functions refuse junctions and links below those folders, and check on each file they open that it is the path asked for. Run the script again after an upgrade whose notes say the role changed: an endpoint keeps the role it was registered with. Details: [`docs/examples/jea/README.md`](examples/jea/README.md).

**Option B -- a WinRS shell.** Leave **JEA endpoint** empty (the editor warns). The account needs either membership of local **Administrators**, or read and execute (`GXGR`) in the WinRM `RootSDDL`:

```powershell
winrm configSDDL default
```

**Remote Management Users** alone isn't enough (`Access is denied`).

### 3. Firewall

Allow TCP 5986 (HTTPS), or 5985 only if HTTPS genuinely isn't an option, inbound from the PerchTail connector's IP only.

### 4. Large files

WinRM sends files as base64 text through PowerShell: minutes rather than seconds for a few hundred MB. Use SMB or the agent for hosts with large logs. Files over **Open from the end above** (Settings → Explorer and limits, 50 MB) open at their end (last 1 MB), with **Load earlier** and **Load whole file**. A `.zip` is read in place, so it expands quickly; a `.tar.gz` is read whole.

If the server's `MaxEnvelopeSizekb` is below 500 (the default since Windows Server 2012), reads are about three times slower and log `winrm.envelope_fallback`. Check with `winrm get winrm/config` and restore with `winrm set winrm/config '@{MaxEnvelopeSizekb="500"}'`, as an administrator.

## Moving a WinRM source

A source's protocol can't be changed: add a source over another protocol for the same folder, check it, then delete the WinRM source. Both can exist side by side meanwhile.

### 1. Choose what replaces it

- **The push agent (recommended).** Install it as a service ([agent-service.md](agent-service.md#5-install-on-windows-with-a-service-wrapper)) with `PERCHTAIL_BASE_PATH` set to the WinRM source's base path, run as an account that can only read it. An agent serves one folder: for several, add one agent source per folder, or use a parent folder and let the rules narrow it.
- **SMB.** Share exactly the folder the WinRM source read ([SMB](#smb-windows-shares)), so the rules keep matching; a folder on another drive is another share, as another folder of the same source.
- **The OpenSSH server included with Windows** (Server 2019+, Windows 10/11): `Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0`, start `sshd` automatically, give a dedicated non-administrator account read access to the log folders and its public key, and restrict it in `%ProgramData%\ssh\sshd_config` with a `Match User` block holding `ForceCommand internal-sftp`. Allow TCP 22 from PerchTail only. Add an **SSH / SFTP** source with a base path like `/D:/Logs/MyApp`.

On an SSH source to Windows, include rules are case-sensitive and 8.3 names or trailing dots aren't refused, so exclude rules can be sidestepped: keep secret files out of reach with NTFS permissions, or use the agent or SMB instead.

### 2. Add the new source

Add it under **Settings → Sources** in the same customer and folder, so the same grants cover it, with a different name (YAML import matches sources by name). For an agent, generate its token and start the agent.

### 3. Copy the rules

Rules are relative to the base path, so they carry over unchanged when the new source reads the same folder.

- In the rule editor: open the WinRM source's rules in **Raw text**, copy them, and paste them into the new source's rule editor in **Raw text**.
- With YAML (super admins, **Settings → Import / export**): export, keep the WinRM source's entry, change `name`, `protocol`, `host`, `port` and `base_path` (or `roots`), remove `winrm_scheme` and `tls_ca_pem`, add a `credential` (or set it later), and import. The rules and redaction settings come along; the WinRM source is left as it is ([bulk-import.md](bulk-import.md)).

### 4. Grants and alerts

Grants on the customer or on a folder above the source apply to the new source by themselves. Grants on the WinRM source itself, and alerts scoped to it, don't move: add them again on the new source (Settings → Roles, Alerts). Deleting the WinRM source deletes its own grants and the alerts scoped to it.

### 5. Check it, then delete the WinRM source

**Test connection**, browse, and open a few files, including one the rules hide, which must stay hidden. Then delete the WinRM source (its audit entries stay). On the host, remove what only PerchTail used: the JEA endpoint ([JEA README](examples/jea/README.md)), the WinRM listener and firewall rule if unused, and the account.

## Agent (push-agent, for hosts not reachable inbound)

The host connects *to* PerchTail over one outbound WebSocket, so it needs no login account, inbound port or stored credential. Files are still read live, on request; nothing is pushed ahead of time. Full reference: [`agent/README.md`](../agent/README.md).

### 1. Add the source and generate an enrollment token

Create a source with protocol **Agent (push)**, save it, then click **Generate token** under **Agent enrollment**. The token is shown once. **Regenerate token** invalidates it and disconnects the agent using it.

### 2. Install the agent binary on the source host

Download the binary for the host from the release and check it against `SHA256SUMS` ([Download](../agent/README.md#download)), or [build](../agent/README.md#build) it. Put it in a folder of its own (e.g. `/opt/perchtail-agent/`), writable by the agent's account if you want upgrades from the portal.

Use an agent of the server's release. Agents older than 0.7 stay connected and can be browsed, but their files can't be read ("This source's agent must be updated…", **Update required** in **Settings → Agents**) until they are updated.

### 3. Configure and run it

The agent reads five environment variables, and has no configuration file. The first three are required:

| Variable | Example | Meaning |
|---|---|---|
| `PERCHTAIL_SERVER_URL` | `wss://perchtail.example.com/agent/connect` | PerchTail's agent endpoint |
| `PERCHTAIL_AGENT_TOKEN` | (from step 1) | The enrollment token |
| `PERCHTAIL_BASE_PATH` | `/var/log/myapp` | The only local root the agent will read from |
| `PERCHTAIL_ALLOW_INSECURE` | unset | `true` allows a plain `ws://` URL. By default the agent refuses anything but `wss://`. Testing or trusted networks only. |
| `PERCHTAIL_REMOTE_UPGRADE` | unset (allowed) | `false` refuses every upgrade from the portal, whatever the server asks. |

The agent stops at startup, with a non-zero exit code, if `PERCHTAIL_BASE_PATH` doesn't exist, isn't a folder or can't be read.

Run it under a supervisor that restarts it: systemd on Linux; on Windows a service wrapper such as NSSM or WinSW ([agent-service.md](agent-service.md), [agent/README.md](../agent/README.md#what-the-host-needs)). It reconnects on its own. Run it as an account that can only read `PERCHTAIL_BASE_PATH`.

For upgrades from the portal (off by default), the account also needs write access to the binary's folder, and the supervisor must restart the agent when it exits ([Upgrades from the portal](../agent/README.md#upgrades-from-the-portal)).

### 4. Firewall

No inbound rule. Allow outbound WSS to `PERCHTAIL_SERVER_URL`, and for portal upgrades HTTPS to the PerchTail server and to `github.com` (which redirects to GitHub's download host) when the server has no copy of the release.

## Local disk (directories on the PerchTail host itself)

For logs on the PerchTail machine, typically a host folder bind-mounted read-only into the container:

```yaml
# docker-compose.yml
services:
  perchtail:
    volumes:
      - perchtail-data:/data
      - /var/log/myapp:/mnt/host-logs/myapp:ro
```

Local-disk sources are **off by default**. Enable them by listing the allowed parent folders in `LOCAL_SOURCE_ROOTS` (comma-separated, absolute) in `.env`, e.g. `LOCAL_SOURCE_ROOTS=/mnt/host-logs`. It is an environment setting on purpose, so no web admin can point a source at PerchTail's own database or secrets. Mount only what you mean to expose, read-only.

## Base path

What goes in **Base path** depends on the protocol, and PerchTail refuses the kinds of path that can never work when you save the source:

| Protocol | Base path | Example |
|---|---|---|
| SSH/SFTP | absolute path on the host (relative to the chroot, if the account has one) | `/var/log/myapp` |
| SMB | the **share name**, optionally followed by a folder inside it. Not a drive path, and not an administrative share (`C$`, `ADMIN$`) | `AppLogs` or `AppLogs\iis` |
| WinRM | absolute Windows path on a drive of the WinRM host. Not a UNC path (`\\server\share`) or a device path (`\\?\`, `\\.\`): read a share through an SMB source instead | `D:\Logs\MyApp` |
| Local disk | a directory under `LOCAL_SOURCE_ROOTS` | `/mnt/logs/app` |
| Agent | documentation only: the agent's `PERCHTAIL_BASE_PATH` is what counts. Spaces around it are trimmed, and one with control characters is refused | |

A WinRM source saved earlier with a UNC or device path answers "This source's Base path isn't a path on a drive (e.g. D:\Logs): edit the source to correct it" (`winrm.base_path_not_on_drive`): change it to a drive path, or use an SMB source.

**Browse…** next to the field lists folders (never file names) with the host and credential in the form; it needs **Manage sources** and is audited. A saved credential is only ever sent to the host and port it was saved for: to browse or save with another host or port, type it again.

Rules are relative to the base path: when you change it, a folder, the host or the port, check the rules still match. The file-name index and alert positions are reset, and the change is audited.

### Several folders in one source

A source can read several folders on one host with one credential (e.g. IIS logs on `D:`, app logs on `E:`), up to **Settings → Source defaults → Folders per source** (20 by default, 1 turns it off, 100 at most). Use **+ Add another folder** and give each a label: it appears at the top level under that label, so `**/*.log` matches every folder and `IIS/**` one. Push-agent sources have a single folder.

## Testing a source

Once configured, add the source under **Settings → Sources** with the matching protocol, host, port, credential and **Base path**, then click **Test connection** on the source's page (it needs **Manage sources** on the source) to confirm reachability and permissions before attaching rules. To add many sources at once, see [bulk import](bulk-import.md).
