# Running the push agent as a service

How to install the PerchTail push agent on a Linux or Windows host and keep it running and up to date as a service.

Related guides: [configuration.md](configuration.md), [upgrade.md](upgrade.md), [admin-guide.md](admin-guide.md), [user-guide.md](user-guide.md), [troubleshooting.md](troubleshooting.md#push-agent), [source-setup.md](source-setup.md#agent-push-agent-for-hosts-not-reachable-inbound) and the agent's reference, [agent/README.md](../agent/README.md).

<!-- private -->
Audience: administrators who keep the agent running and up to date as a service. configuration.md covers server settings, upgrade.md upgrading the server, admin-guide.md sources, rules and roles.
<!-- /private -->

## How the agent works

The agent is for hosts PerchTail can't reach over SSH, SMB or WinRM. It dials out and keeps one WebSocket connection open; the server sends list and read commands when a user browses or opens a file. It never sends files on its own and nothing is copied ahead of time. It reads only under `PERCHTAIL_BASE_PATH`, and the source's rules decide what users see.

One agent serves one source: give each host its own source and token. A second agent with the same token replaces the first (and they keep replacing each other), audited as `agent.connection_replaced` with both addresses; the source's page then warns that two agents may share the token.

<!-- private -->
The warning shows when the two addresses differ, until an agent next connects without taking over another connection.
<!-- /private -->

### What the agent tells the server

On each connection the agent reports its operating system (**Agent OS**), version (**Agent version**) and features. Agents older than 0.7 can still be browsed but their files can't be read until they are upgraded (see [Upgrading](#7-upgrading)). With agents from 0.7:

- links (symbolic links, Windows junctions) are followed only to targets the source's rules show (see [Permissions](#6-permissions-of-the-agents-account));
- when redaction applies, content is redacted on the host, so the original never leaves it; otherwise the server redacts ([redaction.md](redaction.md#where-content-is-redacted));
- a `.zip`, `.tar.gz` or `.tgz` is listed on the host and only the file asked for inside it is sent (a whole archive downloaded, a folder ZIP and a plain `.gz` file are still sent whole);
- long reads report progress, so they aren't given up after 30 seconds (see [Limits](#limits)).

<!-- private -->
PerchTail decides from the features, not from the version, what it can ask of the agent. Agents from 0.7 announce these; older ones announce none:

- `links/1`: the agent says where each path really is when a link leads elsewhere, and reads a file only once the server has checked its rules on that target. PerchTail reads no file content from an agent without it.
- `redaction/1`: the agent redacts files, archive members, decompressed `.gz` files, Tail and alert reads, with the rules the server sends with each request, and lists and reads archives there. With or without redaction, an agent with this feature lists an archive on its host when it is expanded in the explorer and extracts there the file asked for when it is opened or downloaded; the rules are still checked on the server for each file inside before it is asked for. Without the feature, the server reads archives from a copy of the whole file.
- `progress/1` (from 0.7.0): while the agent reads for a request that returns content and has nothing to send yet (a file near the end of a large `.tar.gz`, which it must read up to first, always when it extracts it on its host, or a large `.tar.gz` it must read through to list its members when it is expanded or downloaded whole), it tells the server every 10 seconds that it is still working. It does so only while its read moves forward: a read that hangs (a stuck disk or network share) sends nothing and fails after 30 seconds, as before.
<!-- /private -->

### Limits

- A folder or archive listing holds at most 50,000 entries (fewer once the answer nears 8 MiB) and says when it stopped; rules are applied afterwards on the server, so a huge folder may show fewer matches than it holds.
- At most 8 commands at once, of which at most 2 redact; the others wait.
- Content travels in pieces of at most 1 MiB; the server's `MAX_FETCH_MB` and `MAX_DECOMPRESSED_MB` apply, and a refusal names the limit passed ([configuration.md](configuration.md#sources-and-connectors)).
- A command fails after 30 seconds without an answer, a new piece or (agents from 0.7.0) a progress message.

<!-- private -->
- The server sends both size limits in each request and the agent refuses past them. `MAX_FETCH_MB` is the file as stored, `MAX_DECOMPRESSED_MB` once decompressed or extracted.
- An agent older than 0.7.0 doesn't say which limit was passed; the server tells them apart by size, so with both limits at the same value (the default) an archive or `.gz` file over `MAX_FETCH_MB` that such an agent was asked to redact is reported as over `MAX_DECOMPRESSED_MB`.
- Without `progress/1`, while a file is being sent, the 30 seconds count from the last piece. Progress is sent only while the agent reads more of the file; the size limits still bound how much it reads.
<!-- /private -->

## Before you start

- You need the **Create new sources** global capability and `manage_source` where the source goes (its customer or folder). A super admin has both.
- The host needs outbound HTTPS to the PerchTail server (443 behind the usual reverse proxy); nothing inbound.
- For portal upgrades, it also needs the server's `/agent/binaries/` path, or `github.com` when the server doesn't carry the agent binaries (see [Upgrading from the portal](#upgrading-from-the-portal)).

## 1. Create the source and its token

1. **Settings → Sources** → **+ Add source**, **Protocol** **Agent (push)**.
2. Fill in **Name**, and in **Host** a label for the host (PerchTail doesn't connect to it). **Base path** is optional and only a note: the agent's `PERCHTAIL_BASE_PATH` decides; an agent source serves one folder.
3. **Save**, then under **Agent enrollment** click **Generate token** and copy it: it is shown once, and PerchTail keeps only a hash.
4. Add at least one include rule, such as `**/*.log`; a source with no rules shows nothing.

**Regenerate token** (same place, on the edit page) invalidates the old token at once and closes the agent's connection. Disabling or deleting the source also closes it and refuses it from then on.

<!-- private -->
Step 1 is **+ Add source** on **Settings → Sources**; after **Save** the source page opens. The agent can't come back after a regenerated token until its configuration has the new one.
<!-- /private -->

## 2. Configuration

Environment variables only, no configuration file or command-line options.

| Variable | Required | Example | Meaning |
|---|---|---|---|
| `PERCHTAIL_SERVER_URL` | yes | `wss://perchtail.example.com/agent/connect` | The server's agent endpoint. The path is always `/agent/connect`. |
| `PERCHTAIL_AGENT_TOKEN` | yes | the token from step 1 | The source's enrollment token. |
| `PERCHTAIL_BASE_PATH` | yes | `/var/log/myapp` or `D:\Logs\MyApp` | The only local folder the agent reads from. |
| `PERCHTAIL_ALLOW_INSECURE` | no | unset | `true` allows a plain `ws://` server URL. |
| `PERCHTAIL_REMOTE_UPGRADE` | no | unset (upgrades allowed) | `false` refuses every upgrade from the portal. |

Checked once at startup; a failure is logged and the agent exits with code 1:

- `PERCHTAIL_SERVER_URL is required`, `PERCHTAIL_AGENT_TOKEN is required`, `PERCHTAIL_BASE_PATH is required`.
- `PERCHTAIL_SERVER_URL "<value>" is not a valid URL` (no host).
- `PERCHTAIL_SERVER_URL must start with wss:// (got "https")`; `ws://` only with `PERCHTAIL_ALLOW_INSECURE`, which is true for `1`, `true`, `yes`, `on` (any case) and false for anything else, a typo included.
- `PERCHTAIL_BASE_PATH "<path>" doesn't exist`, `... is not a folder`, `... can't be read: <reason>`, `... is not readable by the agent's account: <reason>`.
- `PERCHTAIL_REMOTE_UPGRADE must be true or false (got "<value>")`: it accepts `true`, `1`, `yes`, `on` and `false`, `0`, `no`, `off` (any case); unset or empty allows upgrades.

A path below the base path that the account can't read fails when browsed with "The source account has no read permission for this path"; **Test connection** checks the base path through the agent.

The agent logs to standard error, one dated line per event, for example `agent: connected to wss://perchtail.example.com/agent/connect`, and its version after the configuration check: `perchtail-agent 0.7.0`.

<!-- private -->
The strict parsing of `PERCHTAIL_REMOTE_UPGRADE` is so that a typo can't leave upgrades on; a typo in `PERCHTAIL_ALLOW_INSECURE` keeps the agent on `wss://`.
<!-- /private -->

## 3. Connection, TLS and the reverse proxy

### wss:// and ws://

Use `wss://`: the token (in the `Authorization` header) and every file travel over this connection. The agent refuses `ws://` unless `PERCHTAIL_ALLOW_INSECURE=true`, only for a test or a fully trusted network:

```text
PERCHTAIL_SERVER_URL uses unencrypted ws://, which would send the agent token and every fetched file in clear text; use wss://, or set PERCHTAIL_ALLOW_INSECURE=true for a trusted network (e.g. testing)
```

The server's certificate is checked against the host's trust store (add an internal CA there; on Linux `SSL_CERT_FILE` and `SSL_CERT_DIR` also work). `HTTPS_PROXY` and `NO_PROXY` apply to the connection and to upgrade downloads.

<!-- private -->
`SSL_CERT_FILE` and `SSL_CERT_DIR` are read because the agent is a Go program.
<!-- /private -->

### Reverse proxy

The proxy must pass WebSocket upgrades on `/agent/connect`; the [README's nginx block](../README.md#deployment-reverse-proxy-nginx--tls) does. To proxy the agent path on its own:

```nginx
location = /agent/connect {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 3600s;
}
```

For portal upgrades, also forward `/agent/binaries/` (plain HTTPS, same host, `binaries/` in place of `connect`). Without the WebSocket headers the agent logs `dial: websocket: bad handshake`.

<!-- private -->
The agent builds the binaries address from `PERCHTAIL_SERVER_URL`.
<!-- /private -->

### Keepalive and reconnects

- The agent pings every 25 seconds and reconnects after 75 silent seconds; the server pings every 30 and drops an agent silent for 90. A silently dropped connection is replaced within about 90 seconds, the source showing the agent as not connected meanwhile.
- Reconnects wait from 1 up to 30 seconds (randomised), and keep going as long as the agent runs, also when the server refuses it (wrong token, disabled source): check its log if it doesn't come back.
- On a stop signal (`systemctl stop`, Ctrl+C) it closes cleanly and exits with code 0.

<!-- private -->
The wait doubles from 1 second up to 30 seconds, and starts again from 1 second after a connection that stayed up for at least a minute. Each wait is random between half and one and a half times the current step, so agents don't all reconnect at the same moment after a server restart. The silent drop is typically a NAT device or firewall.
<!-- /private -->

## 4. Install on Linux with systemd

Binaries for Linux (amd64, arm64) are on every [GitHub release](https://github.com/quaresma870/perchtail/releases); check them first (see [Upgrading by hand](#upgrading-by-hand)).

1. A system account with no login shell, with read access to the log folder only (the default ACL covers files created later):

   ```bash
   sudo useradd --system --no-create-home --shell /usr/sbin/nologin perchtail-agent
   sudo setfacl -R -m u:perchtail-agent:rX /var/log/myapp
   sudo setfacl -R -d -m u:perchtail-agent:rX /var/log/myapp
   ```

2. The binary in a folder of its own, owned by the agent's account for portal upgrades (otherwise root, with `PERCHTAIL_REMOTE_UPGRADE=false`; see [Permissions](#6-permissions-of-the-agents-account)):

   ```bash
   sudo install -d -o perchtail-agent -g perchtail-agent -m 0755 /opt/perchtail-agent
   sudo install -o perchtail-agent -g perchtail-agent -m 0755 perchtail-agent-0.7.0-linux-amd64 /opt/perchtail-agent/perchtail-agent
   ```

3. The environment file, readable only by root:

   ```bash
   sudo install -m 0600 -o root -g root /dev/null /etc/perchtail-agent.env
   sudoedit /etc/perchtail-agent.env
   ```

   ```ini
   PERCHTAIL_SERVER_URL=wss://perchtail.example.com/agent/connect
   PERCHTAIL_AGENT_TOKEN=<the token>
   PERCHTAIL_BASE_PATH=/var/log/myapp
   ```

4. `/etc/systemd/system/perchtail-agent.service`:

   ```ini
   [Unit]
   Description=PerchTail push agent
   After=network-online.target
   Wants=network-online.target

   [Service]
   User=perchtail-agent
   EnvironmentFile=/etc/perchtail-agent.env
   ExecStart=/opt/perchtail-agent/perchtail-agent
   Restart=always
   RestartSec=5

   [Install]
   WantedBy=multi-user.target
   ```

5. Start it and look for `agent: connected to wss://...`:

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now perchtail-agent
   journalctl -u perchtail-agent -f
   ```

<!-- private -->
systemd reads the environment file before it starts the agent as `perchtail-agent`. `Restart=always` brings the agent back after any exit, a configuration error included (it then retries every 5 seconds and logs why). After an upgrade from the portal, the agent restarts in place with the same process ID, so systemd doesn't see it stop.
<!-- /private -->

## 5. Install on Windows with a service wrapper

The agent is a console program: run it under a wrapper such as [NSSM](https://nssm.cc/) or [WinSW](https://github.com/winsw/winsw) that starts it again whenever it exits. After a portal upgrade it exits with code **3** to start the new binary; if nothing restarts it, the upgrade ends as "Didn't come back" after 10 minutes. Put `perchtail-agent-<version>-windows-amd64.exe` in a folder of its own, renamed, for example `C:\Program Files\PerchTail Agent\perchtail-agent.exe`.

<!-- private -->
It doesn't register itself as a Windows service. Exiting is the only way the new version starts, because a running program can't be replaced on Windows; without a restart the agent stays stopped. The prebuilt Windows binary is amd64.
<!-- /private -->

### With NSSM

```powershell
nssm install PerchTailAgent "C:\Program Files\PerchTail Agent\perchtail-agent.exe"
nssm set PerchTailAgent AppEnvironmentExtra "PERCHTAIL_SERVER_URL=wss://perchtail.example.com/agent/connect" "PERCHTAIL_AGENT_TOKEN=<the token>" "PERCHTAIL_BASE_PATH=D:\Logs\MyApp"
nssm set PerchTailAgent AppExit Default Restart
nssm set PerchTailAgent AppRestartDelay 5000
nssm set PerchTailAgent AppStderr "C:\ProgramData\PerchTail Agent\agent.log"
nssm start PerchTailAgent
```

`AppExit 3 Restart` instead restarts only after an upgrade. The service account needs write access to the `AppStderr` folder.

<!-- private -->
NSSM restarts a program that exits by default; `AppExit Default Restart` makes it explicit. `AppStderr` keeps the agent's log in a file.
<!-- /private -->

### With WinSW

The WinSW executable and this XML side by side, for example in `C:\Program Files\PerchTail Agent\`; the XML holds the token, so only Administrators and the service account may read it:

```xml
<service>
  <id>PerchTailAgent</id>
  <name>PerchTail Agent</name>
  <description>PerchTail push agent</description>
  <executable>C:\Program Files\PerchTail Agent\perchtail-agent.exe</executable>
  <env name="PERCHTAIL_SERVER_URL" value="wss://perchtail.example.com/agent/connect"/>
  <env name="PERCHTAIL_AGENT_TOKEN" value="the token"/>
  <env name="PERCHTAIL_BASE_PATH" value="D:\Logs\MyApp"/>
  <onfailure action="restart" delay="5 sec"/>
</service>
```

### Recovery actions

A safety net with any wrapper, and needed with one that stops the service when the program exits (`failureflag 1` also covers a non-zero exit code):

```powershell
sc.exe failure PerchTailAgent reset= 86400 actions= restart/5000/restart/5000/restart/5000
sc.exe failureflag PerchTailAgent 1
```

### The service account

Not LocalSystem: a dedicated account or the service's virtual account (no password). Modify on the agent's folder only for portal upgrades:

```powershell
sc.exe config PerchTailAgent obj= "NT SERVICE\PerchTailAgent"
icacls "D:\Logs\MyApp" /grant "NT SERVICE\PerchTailAgent:(OI)(CI)RX"
icacls "C:\Program Files\PerchTail Agent" /grant "NT SERVICE\PerchTailAgent:(OI)(CI)M"
```

On a Windows agent, include rules ignore letter case (as NTFS does); exclude rules ignore it on every agent.

<!-- private -->
The case rule follows the OS the agent reports at each connection (**Agent OS**); exclude rules are case-insensitive on Linux agents too.
<!-- /private -->

## 6. Permissions of the agent's account

- **Read** on `PERCHTAIL_BASE_PATH` and below; never write.
- **Write on its own binary folder**, only for portal upgrades (the new binary and a `<binary>.old` backup go there); without it the upgrade fails before anything changes and says so. If change control forbids it, keep the folder read-only, set `PERCHTAIL_REMOTE_UPGRADE=false` and upgrade by hand.
- Nothing else: no administrator rights, no login shell, no other folders.

Paths leaving `PERCHTAIL_BASE_PATH`, through a link or junction too, are refused, but the operating system's permissions remain the real boundary. A link inside it is followed only to a file or folder the rules show: `current.log -> app-2026-11-16.log` works; a link to a hidden file is left out and can't be opened.

<!-- private -->
How: the agent tells the server where each path really is, and reads it only once the server, having checked its rules on that target, asks for it. On Windows a junction is treated like a symbolic link. The upgrade writes the new binary next to the running one and moves it in place.
<!-- /private -->

## 7. Upgrading

The agent upgrades only when you replace the binary, or when the server asks and the host allows it.

From 0.7, the server reads files only from agents from 0.7 on. An older agent stays connected and can be listed (browsing, **Test connection**, the file-name index), but opening, Tail, downloads, folder ZIPs and archives are refused with 409 "This source's agent must be updated before its files can be read. Ask an administrator to update it from Settings → Agents.", audited with the reason `agent_update_required`. Alerts skip its files (the server log has `alert.agent_update_required` once per alert and source) and resume where they were once it is updated. **Settings → Agents** shows "Update required: its files can't be read until it's updated". Upgrade such agents by hand once, right after the server.

<!-- private -->
The reason is the `links/1` feature: the server must know where links lead before it reads (see "What the agent tells the server").
<!-- /private -->

### Upgrading by hand

The only way for agents older than 0.7 (once), agents with `PERCHTAIL_REMOTE_UPGRADE=false`, and local builds (version `dev`).

1. Download the host's binary, `SHA256SUMS` and `SHA256SUMS.sig` from the [GitHub release](https://github.com/quaresma870/perchtail/releases):

   ```bash
   VERSION=0.7.0
   BASE=https://github.com/quaresma870/perchtail/releases/download/v$VERSION
   curl -fLO "$BASE/perchtail-agent-$VERSION-linux-amd64"
   curl -fLO "$BASE/SHA256SUMS"
   curl -fLO "$BASE/SHA256SUMS.sig"
   ```

2. Check the SHA-256 (on Windows, compare `Get-FileHash .\perchtail-agent-<version>-windows-amd64.exe` with its line):

   ```bash
   sha256sum --check --ignore-missing SHA256SUMS
   ```

3. Check the Ed25519 signature with the release public key, `agent/internal/agent/upgrade_signing_key.pub` at the release's tag (OpenSSL 3.0+; on Windows, check on a machine with OpenSSL). It prints `Signature Verified Successfully`.

   ```bash
   openssl pkeyutl -verify -pubin -inkey upgrade_signing_key.pub -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig
   ```

4. Replace the binary and restart the service. Linux:

   ```bash
   sudo systemctl stop perchtail-agent
   sudo install -o perchtail-agent -g perchtail-agent -m 0755 perchtail-agent-0.7.0-linux-amd64 /opt/perchtail-agent/perchtail-agent
   sudo systemctl start perchtail-agent
   ```

   Windows:

   ```powershell
   Stop-Service PerchTailAgent
   Copy-Item .\perchtail-agent-0.7.0-windows-amd64.exe "C:\Program Files\PerchTail Agent\perchtail-agent.exe" -Force
   Start-Service PerchTailAgent
   ```

5. Once it reconnects, the source page's **Agent version** shows the new version.

<!-- private -->
Windows has no built-in tool for the signature check: check the files on a machine with OpenSSL, then copy them over.
<!-- /private -->

### Upgrading from the portal

**Settings → Agents** (from 0.7) lists every push-agent source with **Connection**, **Agent** and **Server** versions, **Policy** and **Last result**; agents older than the server are marked outdated. Users with **Create new sources** see the agents of sources where they have `manage_source`, and can upgrade, change the policy and resume them; the system-wide settings at the top need **Manage system settings**.

- **Remote upgrades** (all agents): **Off** (default), **Manual** (**Upgrade** on a row, **Upgrade all outdated agents**) or **Automatic** (also inside the window).
- **Policy** (per agent): **Follow the system** (default), or its own **Off**, **Manual** or **Automatic**, overriding the system either way.
- **Automatic window**: days, **Start** and 1–24 hours in the server's time zone (shown; UTC in the Docker image unless `TZ` is set in `.env`), may run past midnight; default every day from 02:00 for 4 hours.
- **Failure limit** (1–10, default 3): after that many failed, refused or timed-out upgrades in a row, automatic upgrades skip the agent ("suspended after N failures") until **Resume** clears the count; a new server version doesn't resume it. **Upgrade** still works on it: success clears the count, failure adds to it.
- **At once** (1–50, default 5): agents the schedule upgrades at the same time.

Inside the window, connected, outdated, unsuspended Automatic agents are upgraded, each asked at most once per window if it didn't work; the page summarises the last window (upgraded, failed, suspended). **Upgrade** is unavailable, with a tooltip saying why, when upgrades are off for the agent, the source is disabled, the agent isn't connected or reports a non-release version, or an upgrade is running.

During an upgrade, the server sends only its own version; within 15 seconds the agent accepts or refuses (refusing if `PERCHTAIL_REMOTE_UPGRADE=false`, if built without the release key, if its version isn't a release, or if the server's isn't newer: never a downgrade). It downloads `SHA256SUMS`, `SHA256SUMS.sig` and its binary from the server's `/agent/binaries/` (with its token), or from the GitHub release when the server has no valid copy, never from an address the server names; checks the Ed25519 signature with its two built-in release keys (it must verify with either; the agent's log says which, `primary` or `reserve`) and the binary's SHA-256; keeps the old binary as `<binary>.old` (`perchtail-agent.exe.old` on Windows, deleted at the next upgrade); and restarts, in place on Linux, by exiting with code 3 on Windows. A failed download or check leaves the current binary running; a failed Linux restart puts the previous one back; **Last result** says why. It counts as **Upgraded** only when the agent reconnects with the new version, and as **Didn't come back** after 10 minutes without news.

Click **Last result** for every attempt (start, who asked — a user or **Schedule** —, versions, result, duration); the source page shows the last result too.

Release Docker images carry the signed agent binaries of their version, so offline hosts can upgrade. A source install or an image built from a checkout doesn't ("This server doesn't carry the agent binaries", with the reason), and agents then need `github.com`; or put the release's `SHA256SUMS`, `SHA256SUMS.sig` and `perchtail-agent-*` files of the server's version in a folder and set `AGENT_BINARIES_DIR` ([configuration.md](configuration.md)). A host can always refuse with `PERCHTAIL_REMOTE_UPGRADE=false`.

<!-- private -->
The new binary is written next to the running one and moved in place; on Windows the running binary is renamed. On Linux the restart keeps the same process ID.
<!-- /private -->

### Agents too old for the upgrade command

- A 0.6 agent shows as outdated; an upgrade ends as **Too old to upgrade remotely** ("This agent is too old to upgrade remotely: upgrade it once by hand, and later versions can be upgraded from here"), not counted toward the failure limit, and not asked again automatically until it reports another version.
- An agent older than 0.6 reports no version: it shows as unknown and can't be upgraded from the portal.

Upgrade them [by hand](#upgrading-by-hand) once, making sure the service restarts the agent on exit and its account can write to the binary's folder.

<!-- private -->
Agents older than 0.7 don't know the upgrade command; a 0.6 agent reports its version but doesn't understand the command. The two checks are so the next upgrades can come from the portal.
<!-- /private -->

## Checking that it works

- The source page shows **Agent** connected, **Agent OS** and **Agent version**; in the Viewer, the source's dot reads "Agent connected" or "Agent not connected (last seen ...)".
- **Test connection** lists the base path through the agent, and a file opens in the Viewer. Listing alone doesn't show that an agent older than 0.7 must be updated; **Settings → Agents** does.

If not, see [Push agent](troubleshooting.md#push-agent).
