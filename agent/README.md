# perchtail-agent

The PerchTail push agent, for hosts PerchTail can't reach inbound over SSH, SMB or WinRM. It dials **out** to the server and keeps one WebSocket connection open for the server's list and read commands; it never pushes files on its own and nothing is copied ahead of time. Running it as a service: [docs/agent-service.md](../docs/agent-service.md).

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

## Connection

The agent pings every 25 seconds and reconnects after 75 silent seconds (the server: 30 and 90), with a randomised backoff from 1 to 30 seconds.

## What it tells the server

The agent reports its operating system, version and features. **The server reads no file content from an agent older than 0.7**: it can be browsed, but opening, Tail, downloads, folder ZIPs and archives are refused and alerts skip its files until it is upgraded (Settings → Agents says "Update required"). From 0.7, the agent follows links only to targets the rules show, redacts on its host when redaction applies (so the original content never leaves it), lists archives on its host and sends only the member asked for (a whole archive downloaded, a folder ZIP and a plain `.gz` file are still sent whole), and reports progress during long reads so they aren't given up after 30 seconds.

## Limits

- Listings (folders, `.tar.gz` members) stop at 50,000 entries or near 8 MiB, marked as cut short; a `.tar.gz` is read only up to its first 50,000 entries, so a member past them can't be opened; a `.zip` with more than 50,000 entries, whose entries overlap, or whose member's own header names another member is refused with `archive_unreadable`, as on the server.
- At most 8 commands at once, at most 2 of them redacting.
- Content goes in pieces of at most 1 MiB (a Tail read at most 1 MiB); the server's `MAX_FETCH_MB` and `MAX_DECOMPRESSED_MB` apply, and a refusal names the one passed.
- Upgrade downloads: 256 MiB for the binary, 10 minutes each; an upgrade must be accepted or refused within 15 seconds.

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

