# Preparing a source server for PerchTail

PerchTail reaches a host through the push agent, a small binary on the host that dials *out* to PerchTail, or with nothing installed over SSH/SFTP, SMB or WinRM (deprecated), each with a **dedicated, least-privilege account**. This guide helps you choose, and covers what to configure on the host before you add it under **Settings → Sources**.

<!-- private -->
The agent is a Go binary.
<!-- /private -->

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

<!-- private -->
Details behind the table: the enrollment token is stored as its SHA-256 hash. The agent is fastest because it reads its own disk and streams over its connection; WinRM is slow because PowerShell sends each file as base64 text inside WS-Management responses. Agent redaction is the `redaction/1` feature; on the other protocols the original arrives first and is redacted on the server. The agent lists and extracts `.zip`, `.tar.gz` and `.tgz` on the host, so only the file asked for travels; over SSH, SMB and WinRM a `.zip` is read in place (its index, then only the file asked for). Links: symlinks, and junctions on Windows agents (`links/1`). The agent checks every path against `PERCHTAIL_BASE_PATH`; an SFTP chroot narrows what an SSH account can read. Portal upgrades install only a newer binary signed with the release key.
<!-- /private -->

### Why the push agent

- **No inbound port and no login account.** The agent dials out over `wss://`. PerchTail keeps only a hash of a per-source enrollment token, shown once; regenerating it disconnects the old agent.
- **It reads only its folder**, `PERCHTAIL_BASE_PATH`, checked on the host for every path, and never sends files on its own.
- **Content leaves the host redacted** when redaction applies; the server rejects any answer not redacted with the rules it sent.
- **Only what is asked for travels**: archives are listed and extracted on the host.
- **Links are checked where they lead**, so a link swapped in between isn't followed.
- **Signed upgrades from the portal** (Settings → Agents), only to a newer release signed with the release key; `PERCHTAIL_REMOTE_UPGRADE=false` turns this off on a host.
- **As fast as SSH**, far faster than WinRM.

See [Agent](#agent-push-agent-for-hosts-not-reachable-inbound) below and [agent-service.md](agent-service.md).

<!-- private -->
- The agent refuses a plain `ws://` URL unless told otherwise; the host needs no listening service and no firewall rule for PerchTail, and PerchTail keeps no password or key for it. The agent only answers commands.
- Redaction on the host uses a port of the server's engine, checked against the same test vectors (`redaction/1`). Over SSH, SMB and WinRM the original crosses the network and is redacted on the server.
- Long reads: while the agent reads far into a large archive before it can send anything, it reports progress every 10 seconds (`progress/1`), so the read isn't given up as unanswered; a read that hangs still fails after 30 seconds. When the server gives up on a read, the agent stops reading the file.
- Links: the agent reports where each symlink or junction really leads and reads a file only when it is where the server checked its rules, with the same open file (`links/1`).
- Upgrades: on request or by itself within an upgrade window; it installs a binary only when `SHA256SUMS` carries a valid Ed25519 signature from one of the two release keys built into it (the release key or the reserve key, kept offline so the release key can be replaced) and the version is newer than its own.
- Speed: it reads its own disk and streams the file over its one connection.
<!-- /private -->

### Which to use

- **The push agent** wherever you can install it, on Linux and on Windows.
- Where you can't: **SSH / SFTP** on Linux; on Windows, an **SMB** share of the log folder, or the **OpenSSH server** that comes with Windows (see [Moving a WinRM source](#moving-a-winrm-source) for its setup).
- **Local disk** for logs already on the PerchTail host.
- **WinRM** only for existing sources, until they are moved. It is deprecated in 1.0: it keeps working through 1.x, gets no further performance work, and will be removed in a later major release. The source editor and sources list mark it.

<!-- private -->
The sources list labels WinRM sources **deprecated**, and **Settings → Sources** shows how many there are.
<!-- /private -->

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
- **Links are judged by where they lead.** On SSH, local and agent sources, a link is listed and read only when it leads inside the base path to something the rules show; otherwise it answers 404, audited with the reason `link_target_hidden`. SMB and WinRM never follow a junction or symlink.
- **SSH, SMB and WinRM need inbound access** from PerchTail on their port. If the host can't accept inbound connections, use the [agent](#agent-push-agent-for-hosts-not-reachable-inbound).
- **The credential lives only in PerchTail**, encrypted with a key derived from `CREDENTIAL_ENCRYPTION_KEY` ([credential-key-rotation.md](credential-key-rotation.md)). Don't reuse it, and rotate it like any service account credential.

<!-- private -->
- One account per source contains a credential compromise to that source. Never grant write, delete or execute rights beyond what the protocol inherently requires to list and read.
- Include rules ignore case on Windows because Windows treats `Logs` and `logs` as the same folder. An agent reports its OS each time it connects (**Agent OS** on the source's page); agents older than 0.5.1 don't, and their include rules stay case-sensitive until upgraded. Exclude rules, glob or `re:`, hide the path in any case (`secret/**` hides `SECRET/`) even where file names are case-sensitive.
- Folder visibility: sub-folder names of an excluded folder are hidden too; with only `include app/**`, other top-level folders don't appear. A later include can re-open part of an excluded folder, and then only the folders leading to it are shown. The analysis works on glob rules: a regex include keeps folders visible, and a regex exclude isn't assumed to cover a whole folder.
- Archives: a `.zip` or `.tar.gz` browses as a folder. An archive is refused whole when some file's last matching rule is an exclude. The refusal and `SKIPPED.txt` don't say why; the audit log records each refused archive (`file.open_denied` and `file.download_denied`; one left out of a folder's ZIP is recorded once the ZIP ends, with the folder in `folder`). Files no rule matches don't count: with only `include **/*.zip`, the archive's files aren't listed but it still downloads whole. An inner archive's own files aren't matched against the rules, so an archive holding another archive is refused, whether the outer one or the inner one taken on its own.
- Links: on a Windows agent junctions count as links too. The rules are checked on the link's own path, on its target and on every folder a path goes through; `current.log -> app-2026-11-16.log` keeps working when both are visible. A hidden or escaping link is left out of listings, and opening, following or downloading it answers 404. On SMB and WinRM, junctions and symlinks are left out of listings and any path through one answers 404. Why: on Windows a junction needs no special privilege, so anyone who can write to the log folder could otherwise point it at any folder the service account can read.
- Inbound access matters for isolated networks or strict firewalls; the agent dials out, so nothing needs to accept an inbound connection. The credential is stored in the source config, encrypted at rest.
<!-- /private -->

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

<!-- private -->
One key per source so a leaked key only affects that source. Password authentication can also be disabled globally, per your policy.
<!-- /private -->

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

<!-- private -->
Why the block is required: the default `Subsystem sftp …/sftp-server` is started through the user's shell, so `nologin` prints "This account is currently not available." and the client reads "This" as a length (1416128883). The chroot keeps the SSH account from seeing anything else on the host; on Debian/Ubuntu `/var/log` is `root:syslog 775`. If the chroot is the log folder itself, the Base path is `/`; the connection check reports the "Not found" case.
<!-- /private -->

### 4. Grant read access to the log directories

Add `perchtail` to the log-owning group (`adm` on Debian/Ubuntu), or set ACLs, including a default ACL so rotated files stay readable:

```bash
sudo setfacl -R -m u:perchtail:rX /var/log/appname
sudo setfacl -R -d -m u:perchtail:rX /var/log/appname   # default ACL for new/rotated files
```

PerchTail refuses any path that resolves outside the base path, symlinks included, and hides links to files the rules hide. A chroot is still recommended as an OS-level boundary.

<!-- private -->
Whatever produces the logs (the app, syslog, logrotate) must leave them readable by this account. The default ACL matters because rotated files are new inodes and PerchTail lists the folder live each time: a one-time `chmod` won't cover what logrotate creates tomorrow. PerchTail resolves every path on the server before listing or reading it; a link such as `escape -> /etc` is hidden from listings and can't be opened.
<!-- /private -->

### 5. Firewall

Allow TCP 22 (or your custom SSH port) inbound from the PerchTail connector's IP only.

### 6. Host-key pinning

Host keys are pinned in `SSH_KNOWN_HOSTS_PATH` (`/data/db/ssh_known_hosts` in Docker); a changed key fails the connection. Deleting a source, or changing its host or port, removes a key no other source uses (audited `source.pins_removed`). `SSH_HOST_KEY_POLICY` decides what happens the first time:

- `tofu` (default) pins the key on first connect, logged as `ssh.host_key_pinned` with its `SHA256:` fingerprint. Compare it with `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the server.
- `strict` refuses unknown hosts. Add each one first, from a trusted machine, checking the fingerprint:

  ```bash
  ssh-keyscan -p 22 app01.example.com >> /data/db/ssh_known_hosts
  ```

<!-- private -->
Failing on a changed key is the man-in-the-middle check; a key is removed only when no other source uses that host and port. `tofu` is OpenSSH's `StrictHostKeyChecking=accept-new`; `ssh.host_key_pinned` is logged at WARNING, with an OpenSSH-style fingerprint.
<!-- /private -->

## SMB (Windows shares)

### 1. Create a dedicated account

A local or domain account such as `svc-perchtail`, with no admin rights and, if your policy allows, no interactive logon.

<!-- private -->
"Log on locally" can be disabled because the account only ever needs network (SMB) logon.
<!-- /private -->

### 2. Scope the share

Share exactly the log folder, on whatever drive it is:

```powershell
New-SmbShare -Name "AppLogs" -Path "C:\ProgramData\AppName\Logs" -ReadAccess "DOMAIN\svc-perchtail"
```

**Don't use `C$` or any `<drive>$` admin share** (PerchTail refuses them): it exposes the whole drive and only lets local Administrators connect. For logs in several places, create one share per folder and add them as [several folders of one source](#several-folders-in-one-source), or use the [push agent](#agent-push-agent-for-hosts-not-reachable-inbound).

<!-- private -->
Logs under `C:\ProgramData\...`, `C:\inetpub\logs\...` or another system-drive path are normal and no reason to use `C$`. A non-admin account is denied on `C$` even with correct NTFS permissions on the folder, due to UAC remote restrictions on local accounts, so `C$` would force `svc-perchtail` to become a local admin, defeating a least-privilege account. A folder-scoped share avoids both problems. Even with logs scattered across many unpredictable paths, don't fall back to `C$`.
<!-- /private -->

### 3. Match the NTFS ACL to the share

Share and NTFS permissions both apply: give the account read on the same folder in both.

```powershell
icacls "C:\ProgramData\AppName\Logs" /grant "DOMAIN\svc-perchtail:(OI)(CI)RX"
```

### 4. Protocol version and auth

- Require SMB 3; disable SMBv1.
- PerchTail authenticates with NTLM (never Kerberos): require NTLMv2 at least.
- **Require signing** (under **SMB security**, `smb_require_signing` in a bulk import) is on by default; turn it off only for a server that can't sign (the source page then warns). **Encrypt (SMB 3)** (`smb_encrypt`) asks for encryption and refuses a server that can't; it starts ticked in the editor, and is off when an API call or bulk import doesn't set it.

<!-- private -->
- Disable SMBv1 on the host entirely: it's deprecated and insecure.
- NTLM is used even on domain-joined hosts, because the stored credential is only a username and password, with no realm or keytab for Kerberos.
- With signing required, a server that doesn't sign is refused; when it is off, the editor warns too. Encryption covers the whole session; without it the server decides. Untick it only for a server that can't encrypt.
<!-- /private -->

### 5. Firewall

Allow TCP 445 inbound from the PerchTail connector's IP only.

## WinRM (Windows, fallback when SMB isn't open)

> **WinRM is deprecated.** It works through 1.x and will be removed in a later major release. It is much slower than the agent, SSH or SMB ([Large files](#4-large-files)). For new Windows sources use the agent, an SMB share or OpenSSH ([Choosing how to reach a host](#choosing-how-to-reach-a-host)), and [move existing ones](#moving-a-winrm-source).

> **Two ways to connect, very different in what the credential can do:**
>
> - **The read-only JEA endpoint (recommended).** Set **JEA endpoint (optional)**. The endpoint only lists and reads files under the folders you allow, refusing links; the account needs no admin rights and no remote shell. See step 2, option A.
> - **A WinRS remote shell** (JEA endpoint empty). The account must be a local **Administrator** or be granted in the WinRM `RootSDDL` (`GXGR`): either way it has a **full remote shell**. See step 2, option B.

<!-- private -->
The JEA endpoint dates from 0.6; PerchTail speaks PSRP to it. It runs in `NoLanguage` mode and exposes only PerchTail's own functions, so a leaked credential can read those logs and nothing else. Windows only lets an account open a WinRS shell if it is a local Administrator or the WinRM service's `RootSDDL` is widened to grant it. An [SMB share](#smb-windows-shares) or the [push agent](#agent-push-agent-for-hosts-not-reachable-inbound) are still simpler where possible; the agent also needs no inbound port or account.
<!-- /private -->

### 1. Enable WinRM over HTTPS

```powershell
winrm quickconfig
```

Add an HTTPS listener (port 5986) and set **Scheme** to HTTPS (the default). For an internal or self-signed CA, paste its certificate (PEM) into **CA certificate (PEM, optional)**: it is trusted for that source only. Plain HTTP (5985) doesn't authenticate the server: use it only on a network you control.

<!-- private -->
The listener's certificate must be one the PerchTail host can verify. A source's CA certificate doesn't change the server-wide trust store and needs no `REQUESTS_CA_BUNDLE`. Deleting the source, or changing its host, port or CA certificate, removes the old certificate's file when no other source uses it, audited as `source.pins_removed`. Over plain HTTP NTLM still encrypts the WinRM messages, but a machine in the middle can impersonate the server; the source editor warns when **Scheme** is HTTP. Sources created before 0.5.0 have no scheme stored and keep the old rule until edited: HTTPS on port 5986 or with no port, HTTP on any other port; saving the source in the editor stores the scheme.
<!-- /private -->

### 2. Create a dedicated account

A dedicated account such as `svc-perchtail`, for this host only, with NTFS read access to the log folders only.

**Option A -- the read-only JEA endpoint (recommended).** Put the account in a group of its own, copy [`docs/examples/jea`](examples/jea) to the host, and run as an administrator:

```powershell
.\Register-PerchTailJea.ps1 -Group 'CONTOSO\PerchTail Readers' -Roots 'D:\Logs', 'C:\inetpub\logs'
```

This registers the endpoint `PerchTail`, allowed to read only those folders. Set **JEA endpoint** to `PerchTail`; the **Base path** must be one of those folders or inside one. The account needs nothing else. Details: [`docs/examples/jea/README.md`](examples/jea/README.md).

**Option B -- a WinRS shell.** Leave **JEA endpoint** empty (the editor warns). The account needs either membership of local **Administrators**, or read and execute (`GXGR`) in the WinRM `RootSDDL`:

```powershell
winrm configSDDL default
```

**Remote Management Users** alone isn't enough (`Access is denied`).

<!-- private -->
The account is local or domain and used for nothing else. The script installs the role and records the allowed folders in `%ProgramData%\PerchTail\jea-roots.txt`, changeable by administrators only. With option A the account needs neither Administrators, **Remote Management Users** nor `RootSDDL`. With option B the source's page warns too; in the `configSDDL` dialog add the account with read and execute rights: it still gets a remote shell but stays out of Administrators, so it reads only what its NTFS permissions allow.
<!-- /private -->

### 3. Firewall

Allow TCP 5986 (HTTPS), or 5985 only if HTTPS genuinely isn't an option, inbound from the PerchTail connector's IP only.

### 4. Large files

WinRM sends files as base64 text through PowerShell: minutes rather than seconds for a few hundred MB. Use SMB or the agent for hosts with large logs. Files over **Open from the end above** (Settings → Explorer and limits, 50 MB) open at their end (last 1 MB), with **Load earlier** and **Load whole file**. A `.zip` is read in place, so it expands quickly; a `.tar.gz` is read whole.

If the server's `MaxEnvelopeSizekb` is below 500 (the default since Windows Server 2012), reads are about three times slower and log `winrm.envelope_fallback`. Check with `winrm get winrm/config` and restore with `winrm set winrm/config '@{MaxEnvelopeSizekb="500"}'`, as an administrator.

<!-- private -->
WinRM has no file transfer of its own; the base64 travels inside WS-Management responses, one at a time. With **Open from the end above** at 0, **Tail the end** in the warning for files over 200 MB opens only the last part of a file. Expanding a `.zip` reads only its index at its end, and opening one of its files only that file's compressed bytes, a few PowerShell requests; a large file inside it still takes as long as its compressed size. Each response carries up to 500 KB (envelopes of 512000 bytes); a server below 500 refuses that size, and PerchTail asks again with 150 KB envelopes, about three times as many responses, logging `winrm.envelope_fallback` each time.
<!-- /private -->

## Moving a WinRM source

A source's protocol can't be changed: add a source over another protocol for the same folder, check it, then delete the WinRM source. Both can exist side by side meanwhile.

### 1. Choose what replaces it

- **The push agent (recommended).** Install it as a service ([agent-service.md](agent-service.md#5-install-on-windows-with-a-service-wrapper)) with `PERCHTAIL_BASE_PATH` set to the WinRM source's base path, run as an account that can only read it. An agent serves one folder: for several, add one agent source per folder, or use a parent folder and let the rules narrow it.
- **SMB.** Share exactly the folder the WinRM source read ([SMB](#smb-windows-shares)), so the rules keep matching; a folder on another drive is another share, as another folder of the same source.
- **The OpenSSH server included with Windows** (Server 2019+, Windows 10/11): `Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0`, start `sshd` automatically, give a dedicated non-administrator account read access to the log folders and its public key, and restrict it in `%ProgramData%\ssh\sshd_config` with a `Match User` block holding `ForceCommand internal-sftp`. Allow TCP 22 from PerchTail only. Add an **SSH / SFTP** source with a base path like `/D:/Logs/MyApp`.

On an SSH source to Windows, include rules are case-sensitive and 8.3 names or trailing dots aren't refused, so exclude rules can be sidestepped: keep secret files out of reach with NTFS permissions, or use the agent or SMB instead.

<!-- private -->
- Agent: for example `PERCHTAIL_BASE_PATH=D:\Logs\MyApp`; the host then needs no WinRM listener, no inbound port and no account in PerchTail. With a parent folder, the rules should show only what the WinRM source showed.
- SMB: the source's base path is the share name, which is why the share must be exactly the folder.
- OpenSSH: the feature is **OpenSSH Server**. For a member of Administrators, OpenSSH reads `administrators_authorized_keys` instead, hence a non-administrator account. The base path is the folder as the SFTP server names it, with forward slashes and a leading slash.
- An SSH source doesn't know its host runs Windows, so it doesn't refuse the other spellings Windows accepts (8.3 short names like `SECRET~1`, trailing dots or spaces). Exclude rules still ignore case. The agent reports its operating system, and SMB and Windows agents get case-insensitive include rules and refuse those spellings, as WinRM did.
<!-- /private -->

### 2. Add the new source

Add it under **Settings → Sources** in the same customer and folder, so the same grants cover it, with a different name (YAML import matches sources by name). For an agent, generate its token and start the agent.

<!-- private -->
The grants meant are those on that customer or folder; a YAML import finds a source by its name within its customer.
<!-- /private -->

### 3. Copy the rules

Rules are relative to the base path, so they carry over unchanged when the new source reads the same folder.

- In the rule editor: open the WinRM source's rules in **Raw text**, copy them, and paste them into the new source's rule editor in **Raw text**.
- With YAML (super admins, **Settings → Import / export**): export, keep the WinRM source's entry, change `name`, `protocol`, `host`, `port` and `base_path` (or `roots`), remove `winrm_scheme` and `tls_ca_pem`, add a `credential` (or set it later), and import. The rules and redaction settings come along; the WinRM source is left as it is ([bulk-import.md](bulk-import.md)).

<!-- private -->
The `credential` is for SMB or SSH, or set in the source editor afterwards. The fields carried over are `rules`, `redaction_rules` and `redaction_disable`.
<!-- /private -->

### 4. Grants and alerts

Grants on the customer or on a folder above the source apply to the new source by themselves. Grants on the WinRM source itself, and alerts scoped to it, don't move: add them again on the new source (Settings → Roles, Alerts). Deleting the WinRM source deletes its own grants and the alerts scoped to it.

### 5. Check it, then delete the WinRM source

**Test connection**, browse, and open a few files, including one the rules hide, which must stay hidden. Then delete the WinRM source (its audit entries stay). On the host, remove what only PerchTail used: the JEA endpoint ([JEA README](examples/jea/README.md)), the WinRM listener and firewall rule if unused, and the account.

<!-- private -->
**Test connection** is on the new source's page; open files the WinRM source showed. The new source's file-name index fills on its next pass, and alerts read its files from where they are when they first see them. The WinRM source is deleted under **Settings → Sources**; the listener meant is the WinRM HTTPS listener.
<!-- /private -->

## Agent (push-agent, for hosts not reachable inbound)

The host connects *to* PerchTail over one outbound WebSocket, so it needs no login account, inbound port or stored credential. Files are still read live, on request; nothing is pushed ahead of time. Full reference: [`agent/README.md`](../agent/README.md).

<!-- private -->
PerchTail relays live `list`/`fetch` commands down the connection exactly as it would call any other connector; the always-fresh, nothing-persisted rule applies to agent sources too. `agent/README.md` is the full build and configuration reference.
<!-- /private -->

### 1. Add the source and generate an enrollment token

Create a source with protocol **Agent (push)**, save it, then click **Generate token** under **Agent enrollment**. The token is shown once. **Regenerate token** invalidates it and disconnects the agent using it.

<!-- private -->
The source is created under **Settings → Sources**; **Generate token** is on the source's page or in its editor. Copy the token before you leave the page.
<!-- /private -->

### 2. Install the agent binary on the source host

Download the binary for the host from the release and check it against `SHA256SUMS` ([Download](../agent/README.md#download)), or [build](../agent/README.md#build) it. Put it in a folder of its own (e.g. `/opt/perchtail-agent/`), writable by the agent's account if you want upgrades from the portal.

Use an agent of the server's release. Agents older than 0.7 stay connected and can be browsed, but their files can't be read ("This source's agent must be updated…", **Update required** in **Settings → Agents**) until they are updated.

<!-- private -->
Download the binary for the host's OS and architecture; build it from `agent/` with the version set. The server reads files only from an agent that tells it where links lead (0.7 on); from an older one, opening, Tail, downloads, folder ZIPs and archives are refused, and alerts skip its files.
<!-- /private -->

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

<!-- private -->
The startup error names the problem (readable by the agent's account). On Windows the agent is a console program, not a Windows service, hence the wrapper. It reconnects with exponential backoff and jitter and notices a connection that died silently, but something must restart the process if it exits (on failure or reboot). The read-only account is the same least-privilege principle as the other protocols, enforced by the OS account instead of a protocol ACL. The linked section has a systemd unit and the Windows service settings.
<!-- /private -->

### 4. Firewall

No inbound rule. Allow outbound WSS to `PERCHTAIL_SERVER_URL`, and for portal upgrades HTTPS to the PerchTail server and to `github.com` (which redirects to GitHub's download host) when the server has no copy of the release.

<!-- private -->
The outbound rule matters where the source's firewall or proxy restricts outbound traffic.
<!-- /private -->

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

<!-- private -->
A source's base path must sit at or under one of those folders, and reads never follow a symlink out of the base path. Without this, anyone allowed to create sources could reach PerchTail's own files.
<!-- /private -->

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

<!-- private -->
Such a WinRM source is no longer read; the code is a log event. **Browse…** lists `/` and down over SSH; the drives and then folders over WinRM (with a JEA endpoint, the folders it allows); over SMB the shares the account can see (without `C$`/`ADMIN$`/`IPC$`), then folders. For a saved source it needs **Manage sources** on that source, and browsing it always reaches its saved host and port. A connection that can't be made gets the same message whatever the reason; the reason is in the server log. After a base path change the same rules apply to whatever is at the new location; the audit log records the old and new values.
<!-- /private -->

### Several folders in one source

A source can read several folders on one host with one credential (e.g. IIS logs on `D:`, app logs on `E:`), up to **Settings → Source defaults → Folders per source** (20 by default, 1 turns it off, 100 at most). Use **+ Add another folder** and give each a label: it appears at the top level under that label, so `**/*.log` matches every folder and `IIS/**` one. Push-agent sources have a single folder.

<!-- private -->
Lowering the limit doesn't affect sources that already have more folders, but they can't add any. Rules see the same paths as the viewer. The connection test checks each folder and names the ones that fail.
<!-- /private -->

## Testing a source

Once configured, add the source under **Settings → Sources** with the matching protocol, host, port, credential and **Base path**, then click **Test connection** on the source's page (it needs **Manage sources** on the source) to confirm reachability and permissions before attaching rules. To add many sources at once, see [bulk import](bulk-import.md).
