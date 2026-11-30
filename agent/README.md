# perchtail-agent

The PerchTail push agent, for hosts PerchTail can't reach inbound over SSH, SMB or WinRM. It dials **out** to the server and keeps one WebSocket connection open for the server's list and read commands; it never pushes files on its own and nothing is copied ahead of time. Running it as a service: [docs/agent-service.md](../docs/agent-service.md).

<!-- private -->
The server relays live `list`/`fetch` commands down the connection exactly as it would call any other connector directly. Nothing is synced or mirrored, so PerchTail's always-fresh, nothing-persisted rule holds for agent-mode sources too.
<!-- /private -->

## Configuration

Environment variables only; the first three are required:

| Variable | Example | Meaning |
|---|---|---|
| `PERCHTAIL_SERVER_URL` | `wss://perchtail.example.com/agent/connect` | The server's agent endpoint |
| `PERCHTAIL_AGENT_TOKEN` | (from the source's page) | Enrollment token from **Generate token** under **Agent enrollment**; shown once |
| `PERCHTAIL_BASE_PATH` | `/var/log/myapp` | The only folder the agent reads; must exist and be readable by its account |
| `PERCHTAIL_ALLOW_INSECURE` | unset | `true` (`1`, `yes`, `on`) allows `ws://`; only for testing or a fully trusted network |
| `PERCHTAIL_REMOTE_UPGRADE` | unset (allowed) | `false` refuses every portal upgrade; any value but `true`/`false` (`1`/`0`, `yes`/`no`, `on`/`off`) stops the agent |

A configuration error stops the agent with exit code 1 and the reason in its log ([messages](../docs/agent-service.md#2-configuration)).

<!-- private -->
There is no configuration file. The base path is checked at startup: the agent stops with a message naming the problem if it doesn't exist, isn't a folder or can't be read by the agent's account. Without `PERCHTAIL_ALLOW_INSECURE` the agent refuses to start unless the URL is `wss://`, because the token and every fetched file travel over this connection. The strict `PERCHTAIL_REMOTE_UPGRADE` parsing is so that a typo can't leave upgrades on.
<!-- /private -->

## Connection

The agent pings every 25 seconds and reconnects after 75 silent seconds (the server: 30 and 90), with a randomised backoff from 1 to 30 seconds.

<!-- private -->
So a connection a NAT or firewall dropped without a word is replaced instead of hanging. The server does the same the other way. Reconnects back off exponentially, start again from 1 second after a connection that stayed up for a minute, and each delay is random between half and one and a half times the backoff, so agents don't all come back at the same moment after a server restart.
<!-- /private -->

## What it tells the server

The agent reports its operating system, version and features. **The server reads no file content from an agent older than 0.7**: it can be browsed, but opening, Tail, downloads, folder ZIPs and archives are refused and alerts skip its files until it is upgraded (Settings → Agents says "Update required"). From 0.7, the agent follows links only to targets the rules show, redacts on its host when redaction applies (so the original content never leaves it), lists archives on its host and sends only the member asked for (a whole archive downloaded, a folder ZIP and a plain `.gz` file are still sent whole), and reports progress during long reads so they aren't given up after 30 seconds.

<!-- private -->
The features are sent comma-separated with the token on each connection; the server decides from the features, not from the version, what it asks.

- `links/1` (agents from 0.7): a listing says where each entry really is when a symbolic link (or, on Windows, a junction) leads elsewhere inside the base path, and a command that reads content is answered only when the path really is where the server expects, after the server has checked its rules on that target; otherwise it is refused before anything is read. The check and the read use the same open file, so a link swapped in between isn't followed. An agent without it stays connected.
- `redaction/1` (agents from 0.7): the server sends the rules with each request and the agent redacts with a Go port of the server's engine (checked against the same test vectors), and lists and reads archives and decompresses `.gz` files on its host. With or without redaction, a `.zip`, `.tar.gz` or `.tgz` is listed on the host when it is expanded, and the file asked for is extracted there when it is opened or downloaded; the server still checks its rules on each file inside before asking for it. An agent older than 0.7 has neither feature.
- `progress/1` (agents from 0.7.0): when the server asks for it with a request that reads content (a file, an archive member, a decompressed `.gz` file, a Tail or alert read, an archive's members, the listing of an archive), the agent says every 10 seconds that it is still working, while it has read more of the file (or of the archive, up to the member asked for or as far as it has listed it) and hasn't sent anything else in that time; a read that hangs sends nothing, so it still fails after 30 seconds. The server counts that as an answer to its 30-second wait, so a member near the end of a large `.tar.gz`, which the agent must read up to before it sends anything (always the case when it extracts it on its host), or a large `.tar.gz` it must read through to list (when it is expanded, or downloaded whole), is no longer given up. The size limits below still bound how much the agent reads. A server that doesn't ask gets no such message, and an agent without the feature is never asked.
<!-- /private -->

## Limits

- Listings (folders, `.tar.gz` members) stop at 50,000 entries or near 8 MiB, marked as cut short; a `.zip` with more than 50,000 entries is refused with `archive_unreadable`.
- At most 8 commands at once, at most 2 of them redacting.
- Content goes in pieces of at most 1 MiB (a Tail read at most 1 MiB); the server's `MAX_FETCH_MB` and `MAX_DECOMPRESSED_MB` apply, and a refusal names the one passed.
- Upgrade downloads: 256 MiB for the binary, 10 minutes each; an upgrade must be accepted or refused within 15 seconds.

<!-- private -->
A server from 0.7 asks for its own listing cap, never above 50,000. The server sets both size limits in each request; the refusal naming the limit lets the server name the right one even when they are the same number.
<!-- /private -->

## Upgrades from the portal

From 0.7, agents are upgraded from **Settings → Agents** (policies, window, failure limit and who may do what: [docs/agent-service.md](../docs/agent-service.md#upgrading-from-the-portal)). Agents older than 0.7 must be upgraded [by hand](../docs/agent-service.md#upgrading-by-hand) once. `PERCHTAIL_REMOTE_UPGRADE=false` on the host refuses every upgrade, whatever the policy.

The server only names its own version. The agent:

1. refuses if `PERCHTAIL_REMOTE_UPGRADE=false`, if built without the release public key, if its version isn't a release (`dev`), or if the target isn't newer;
2. downloads `SHA256SUMS`, `SHA256SUMS.sig` and `perchtail-agent-<version>-<os>-<arch>[.exe]` from the server (`/agent/binaries/` next to `PERCHTAIL_SERVER_URL`, with its token) or else from `https://github.com/quaresma870/perchtail/releases/download/v<version>/`, never from a URL the server names;
3. checks the Ed25519 signature over `SHA256SUMS` with its two built-in release keys (the signature must verify with either, and the log says which: `primary` or `reserve`), then the binary's SHA-256;
4. keeps the current binary as `<binary>.old` and moves the new one in place;
5. restarts: in place on Linux (same PID), by exiting with code **3** on Windows.

A failed download or check leaves the current binary running; a failed restart puts it back; either way Settings → Agents shows why. The upgrade counts once the agent reconnects with the new version, and fails after 10 minutes without news. The sources, key and newer-version rule are fixed in the agent, so a compromised server can't make it run anything else.

### What the host needs

A binary folder writable by the agent's account (for example `/opt/perchtail-agent/`, or `C:\Program Files\PerchTail Agent\` with Modify for the service account) and a service that restarts the agent: systemd `Restart=always`, or on Windows a wrapper such as NSSM or WinSW that restarts on exit code 3 ([Linux](../docs/agent-service.md#4-install-on-linux-with-systemd), [Windows](../docs/agent-service.md#5-install-on-windows-with-a-service-wrapper)). Otherwise the upgrade fails before anything changes; with change control that forbids it, set `PERCHTAIL_REMOTE_UPGRADE=false` and upgrade by hand.

<!-- private -->
Portal settings, in short: users with the **Create new sources** global capability and `manage_source` on the source see and upgrade its agent; changing **Remote upgrades**, the window and the failure limit needs **Manage system settings**. **Remote upgrades** is **Off** (default), **Manual** (**Upgrade** on an agent, or **Upgrade all outdated agents**) or **Automatic** (also inside a window); each agent can **Follow the system** (default) or have its own policy, either way (upgraded with the system Off, or Off with the system Automatic). The window is days of the week, a start time and 1 to 24 hours in the server's time zone (shown on the page), may run past midnight; inside it connected outdated Automatic agents are upgraded a few at a time (5 by default, 1 to 50), and one whose upgrade didn't work isn't asked again in that window. The failure limit (3 by default, 1 to 10) counts failed, refused or timed-out upgrades in a row; automatic upgrades then skip the agent until **Resume** clears the count; a new server version doesn't resume it; **Upgrade** still works on a suspended agent (success clears the count, failure adds to it); an agent too old for the command isn't counted and isn't asked again until it reports another version. Every attempt is kept (who asked, a user or the schedule, from and to versions, start, end, outcome); clicking an agent's last result shows its history, and the page summarises the last automatic window (upgraded, failed, suspended). Until an agent older than 0.7 is upgraded, the server reads none of its files.

Upgrade details: refusing a non-newer target means no downgrades and no reinstalling the same version. The GitHub release is used only if the server has no valid copy; the two places are the only ones. The release key is `internal/agent/upgrade_signing_key.pub`; the reserve key, `internal/agent/upgrade_signing_key_reserve.pub`, has its private half kept offline and signs releases only once the release key is replaced, so agents already installed keep upgrading from the portal. Downloads are capped in size. The new binary is written next to the current one. On Linux the agent replaces its own process, so systemd keeps tracking it; on Windows the service manager starts the new binary. Both the failure cases report why; a timeout reads "the agent didn't come back".

The host's binary folder is for the new binary and the `.old` backup; put the agent in a folder of its own owned by that account. If change control forbids that, the folder can also just stay read-only for the agent. A systemd unit, `/etc/systemd/system/perchtail-agent.service`:

```ini
[Unit]
Description=PerchTail push agent
After=network-online.target
Wants=network-online.target

[Service]
User=perchtail-agent
# PERCHTAIL_SERVER_URL, PERCHTAIL_AGENT_TOKEN, PERCHTAIL_BASE_PATH, ...
EnvironmentFile=/etc/perchtail-agent.env
ExecStart=/opt/perchtail-agent/perchtail-agent
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

The agent restarts in place after an upgrade, so systemd doesn't even see it stop; `Restart=always` brings it back after any other exit. Keep `/etc/perchtail-agent.env` readable only by root (`chmod 600`): it holds the token.

On Windows the agent is a console program run as a service by [NSSM](https://nssm.cc/) or [WinSW](https://github.com/winsw/winsw):

- NSSM restarts the program whenever it exits by default; to be explicit: `nssm set PerchTailAgent AppExit Default Restart` (or only for the upgrade: `nssm set PerchTailAgent AppExit 3 Restart`), and `nssm set PerchTailAgent AppRestartDelay 5000`.
- WinSW: `<onfailure action="restart" delay="5 sec"/>` in the service's XML.
- For a wrapper that stops the service when the program exits, set recovery actions that also apply to a non-zero exit as well as a crash:

  ```powershell
  sc.exe failure PerchTailAgent reset= 86400 actions= restart/5000/restart/5000/restart/5000
  sc.exe failureflag PerchTailAgent 1
  ```

On Windows the running binary is renamed to `perchtail-agent.exe.old` during the upgrade (a running program can't be replaced, only renamed); it is deleted at the next upgrade.
<!-- /private -->

## Download

Every [GitHub release](https://github.com/quaresma870/perchtail/releases) has binaries for Linux (amd64, arm64) and Windows (amd64), named `perchtail-agent-<version>-<os>-<arch>`, plus `SHA256SUMS` and its Ed25519 signature `SHA256SUMS.sig`. Check before installing:

```sh
sha256sum --check --ignore-missing SHA256SUMS
# and, with the release public key (internal/agent/upgrade_signing_key.pub):
openssl pkeyutl -verify -pubin -inkey upgrade_signing_key.pub -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig
```

On Windows: compare `Get-FileHash .\perchtail-agent-<version>-windows-amd64.exe` with the line in `SHA256SUMS`.

## Build

Go 1.27 or later, from this folder, setting the version (reported by the agent and compared by portal upgrades):

```sh
VERSION=X.Y.Z   # the release tag you checked out, without the "v"
CGO_ENABLED=0 go build -trimpath \
  -ldflags "-s -w -X github.com/quaresma870/perchtail/agent/internal/agent.Version=${VERSION}" \
  -o perchtail-agent .
```

Cross-compile with `GOOS` and `GOARCH`:

```sh
for target in linux/amd64 linux/arm64 windows/amd64; do
  os="${target%/*}"; arch="${target#*/}"
  ext=""; [ "$os" = windows ] && ext=".exe"
  CGO_ENABLED=0 GOOS="$os" GOARCH="$arch" go build -trimpath \
    -ldflags "-s -w -X github.com/quaresma870/perchtail/agent/internal/agent.Version=${VERSION}" \
    -o "perchtail-agent-${VERSION}-${os}-${arch}${ext}" .
done
```

The version must be `X.Y.Z`, `X.Y.Z-rc.N` or `X.Y.Z-beta.N` (a leading `v` is accepted) and only the release your checkout really is (`git checkout vX.Y.Z`): other code labelled with a release version would be treated as that release. Without `-X ...Version=` the agent reports `dev` and refuses portal upgrades, as does a build with an empty `internal/agent/upgrade_signing_key.pub`.

<!-- private -->
The Go version comes from `go.mod`, and the build flags mirror the release workflow (`.github/workflows/release.yml`). A plain `go build .` gives `dev`, which can't tell whether a release is newer than itself.
<!-- /private -->

## Test

```sh
go test ./...
```
