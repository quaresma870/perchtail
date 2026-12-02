# Sizing guide

Hardware for a number of users and sources, from load tests rather than estimates, each figure with the release it was measured on (none yet). PerchTail is one process ([high-availability.md](high-availability.md)), so sizing means one machine: CPU, memory, and the database and scratch disks. Measurements use one instance with SQLite and the default limits unless a row says otherwise.

<!-- private -->
Every number here was measured with the load-test kit in [`loadtest/`](../loadtest/README.md), on the release named next to it; re-run the kit to check a figure for another release or other hardware. Default limits means `MAX_FETCH_MB`, `SCRATCH_MAX_GB` and the three concurrency limits.
<!-- /private -->

## Profiles

| Profile | Users (concurrent) | Sources | Push agents | CPU | RAM | Scratch disk | Database disk | Measured on |
|---|---|---|---|---|---|---|---|---|
| Small | up to 10 | about 50 (25 SSH, 10 SMB, 2 local, 5 WinRM and the 12 push agents) | about 12 | to be measured | to be measured | to be measured | to be measured | to be measured |
| Medium | up to 50 | about 250 (120 SSH, 50 SMB, 5 local, 25 WinRM and the 45 push agents) | about 45 | to be measured | to be measured | to be measured | to be measured | to be measured |
| Large | up to 200 | about 1000 (500 SSH, 200 SMB, 10 local, 100 WinRM and the 160 push agents) | about 160 | to be measured | to be measured | to be measured | to be measured | to be measured |

A deployment far from these mixes (much bigger files, many more followers, distant sources) should adjust using the sections below. WinRM (deprecated in 1.0) isn't measured and costs far more per read: allow more headroom, or [move those sources](source-setup.md#moving-a-winrm-source).

<!-- private -->
The exact mix of each profile (sources per protocol, file sizes, how long people read, follow and download) is in `loadtest/profiles/small.json`, `medium.json` and `large.json`. The profiles as shipped seed WinRM sources too (5, 25 and 100); set `"winrm": 0` in a profile's `sources` to measure without them. A WinRM read costs far more time, and CPU on both ends, than the same read over the push agent, SSH or SMB, since PowerShell sends the file as base64 text inside WS-Management responses.
<!-- /private -->

## Measured results

Per profile: release and hardware, then per scenario p95 latency, error rate and CPU and memory peaks, and the breaking point (concurrent browsing users where p95 passes 1 s or errors pass 1 %).

<!-- private -->
One short table per scenario, from the "For docs/sizing.md" table of the kit's summary; the peaks are those of the phase the scenario ran in. The ramp's breaking point is judged on each step once its new users have settled. The full tables (p50 and p99, scratch, database and WAL, connector slots, each ramp step) stay in each run's `summary.md`.
<!-- /private -->

### Small

To be measured.

| Phase | Scenario | p95 (ms) | Errors | CPU peak | Memory peak (MiB) |
|---|---|---:|---:|---:|---:|
| mixed | browse | – | – | – | – |

Breaking point: to be measured.

### Medium

To be measured, in the same form as Small.

### Large

To be measured, as Small, plus the same load with the concurrency limits doubled (64, 16, 8).

<!-- private -->
Those are the `mixed-limits-2x` and `ramp-limits-2x` phases, next to the default limits, to show what raising them buys.
<!-- /private -->

### Files that grow while they are read

Each profile checks files written to while they are opened, downloaded and followed: integrity (no line missing, repeated or cut off, across rotations; must be zero errors), the write rate where Follow falls behind (at most about 4 MB/s per file with a 2 s interval: a ceiling set by the viewer, not a measurement), and a busy day-long log, including clean 413 refusals above `MAX_FETCH_MB`.

<!-- private -->
Logs are usually being written while people open, download and follow them. Results go here per profile, from the summary's growing-file tables. Three phases:

- `growing_files`: files of 50 MB that grow at 256 KB/s and rotate every 5 minutes, opened whole, downloaded, downloaded as a folder ZIP and followed, on every protocol. Besides latency per protocol and operation, every answer is checked line by line: the file from its first line, nothing missing, repeated or cut off, never shorter than the server announced, and Follow carrying on exactly where it stopped. A viewer that shows a log with lines missing is wrong, however fast it is.
- `growing_heavy`: files written at 1, 5 and 10 MB/s each, followed at the viewer's pace. The result is the write rate from which Follow stops keeping up (its delay behind the writer keeps growing instead of staying level), with the server's CPU, memory and scratch at each rate. The viewer reads at most 8 × 1 MB per tick (about 4 MB/s with a 2 s interval, a ceiling rather than a measurement); a shorter interval raises the ceiling, at the cost of more requests.
- `daily_log`: one log that grows to 3 GB over a day compressed into an hour, quiet at night and busy in office hours with peaks of several MB/s, like a busy web server's access log. Follow runs all day, and the file is opened and downloaded whole now and then: below `MAX_FETCH_MB` that must work with every line intact, and above it the server refuses while Follow carries on. The result is Follow's delay per hour, above all at the peaks, and the server's CPU, memory and scratch through the day.
<!-- /private -->

To be measured.

### A typical installation: the `production` profile

A typical installation in use: 170 sources (Linux over SSH and push agents, Windows over SMB, WinRM and push agents), mostly quiet logs with a few busy ones, and up to 30 people at the peak of a working day in five kinds of use, plus a 10-minute incident where 20 people follow the same busy log and 4 download its folders as ZIPs, with indexing, checks, alerts and a backup running. It reports latency and errors per kind of person, resources over the day (including a memory-leak trend), the incident's cost, and a multi-day soak.

<!-- private -->
The profiles above load one thing at a time; `production` is the reference for a typical installation. Sources: 90 Linux hosts (60 over SSH, 30 with a push agent) and 80 Windows hosts (40 over SMB, 30 over WinRM, 10 with a push agent), each with its own logs; 70 % write a few KB/s, a quarter hundreds of KB/s, a few as busy as a web server's access log. People: support staff browsing and opening files (40 %), people on call following several logs for hours (25 %), investigators searching names and downloading files and folders (20 %), administrators (10 %) and occasional visitors (5 %), each with a role that shows them only their part. The incident is in the middle of the peak; the ZIPs are of that host's rotated logs. 10 alerts run. Results: latency and errors per kind of person; the server's CPU, memory, scratch and database over the day; the trend per hour of PerchTail's own anonymous memory, since the container's memory as Docker reports it also counts the page cache of the files written to scratch, which the kernel gives back; what the incident costs; whether the day stayed within the limits. A variant, `production-worst`, has the incident's ZIPs take the busy log's own folder (1 GB or more by midday): a worst case kept on purpose, whose result depends on scratch and the connector slots of that one source rather than giving a sizing limit.
<!-- /private -->

To be measured.

### What each protocol and feature costs

A matrix profile measures one protocol or feature at a time (listings, opens, downloads and Follow by size and concurrency, a source's fixed cost, MFA, the audit page, backup and restore, a failing source's effect on others), giving cost units per operation, per MB, per source and per active user.

<!-- private -->
The `protocol_matrix` profile: one source of each protocol (SSH, SMB, push agents on Linux and Windows, local disk, and WinRM with and without JEA when the instance has them, which the published figures leave out), listing folders of 100 to 10,000 entries, opening and downloading files of 1 to 200 MB and following a growing file, one at a time and with 5 and 20 at once, optionally with added network delay towards the source. For each cell it records latency, time to the first byte and throughput, PerchTail's CPU time, memory and network traffic, and the source server's CPU, memory and disk reads. The fixed cost of a source is a reachability check and a file-name index pass; features are measured with and without their cost; the restore of a backup goes into a separate copy, when asked for. `report.py costs` works out the cost units; per active user needs a `production` run.
<!-- /private -->

To be measured.

## What drives each resource

### CPU

Mostly talking to sources (SSH and SFTP, SMB signing, WinRM's XML), decompressing `.gz` files and members, and building folder ZIPs; then serving browsers and the database. Source checks (`source_check_minutes`) and the file-name index (`name_index_minutes`) add a base cost per source with nobody signed in.

<!-- private -->
SSH costs encryption and SFTP framing; WinRM XML and HTTP. The source check lists each source every interval; the file-name index lists each source's whole tree. The `background` phase of each profile measures that base cost.
<!-- /private -->

### Memory

To be measured: resident memory idle and under concurrent opens, follows and transfers. Fetched files stream to scratch, not memory; each connected agent holds a WebSocket and its buffers.

### Scratch disk

Every download from a remote source (SSH, SMB, WinRM, push agent), and every open of a file up to **Open from the end above** (50 MB by default), is fetched whole into scratch; a larger file opens at its end without scratch unless the user loads it whole. Local sources serve plain files in place. Ten people downloading a 500 MB log at once need 5 GB. Decompressed `.gz` files and members count at their decompressed size; Follow uses no scratch.

At its busiest, scratch holds one file per open below **Open from the end above** (`open_from_end_mb`, 50 MB; larger files open at their end without scratch), one per download in progress, and per folder ZIP its largest file (twice that when downloads are redacted). An open's copy stays until its tab closes or `SCRATCH_IDLE_SECONDS` (5 minutes); a download's only for the transfer.

Limits: `SCRATCH_MAX_GB` (oldest unused copies evicted first), `SCRATCH_MIN_FREE_GB`/`SCRATCH_MIN_FREE_PERCENT` (new fetches refused with HTTP 507), and per file `MAX_FETCH_MB` and `MAX_DECOMPRESSED_MB`. `SCRATCH_MAX_GB` is checked as each copy starts, so concurrent copies can exceed it by up to `concurrency_global × MAX_FETCH_MB` (64 GiB with the defaults; a decompressed `.gz` file or archive member counts up to `MAX_DECOMPRESSED_MB`): give the volume that much extra room, or lower `MAX_FETCH_MB` or the concurrency limits. Put scratch on its own volume (see `docker-compose.yml`).

<!-- private -->
An open's copy is its own, for the session that opened it, and can go after the tab closes because the browser already holds the content; copies a closed browser never released are deleted after `SCRATCH_IDLE_SECONDS`. A folder ZIP fetches one file at a time, each when its turn comes (a `.zip` or `.tar.gz` checked and, when downloads are redacted, an archive or `.gz` file redacted then), and deletes it from scratch once it is in the ZIP, so it needs room for the largest file in the folder (twice when redacted: the original and its redacted copy). Local-disk sources use scratch only for `.gz` files, archive members and redacted copies. A file that grows is fetched at the size it has when opened; reopening fetches it again at its new size, and Follow reads only what was appended. The concurrency limits bound how many copies run at once: at most `concurrency_global` copies being fetched at any moment (32 by default), downloads and folder ZIPs at most `concurrency_user_transfers` per user. `SCRATCH_MAX_GB` isn't a hard ceiling: it is checked against what scratch holds when a copy starts; the worst case is 32 × 2048 MB with the defaults. `SCRATCH_MIN_FREE_GB` and `SCRATCH_MIN_FREE_PERCENT` are what keep the disk itself from filling: once free space is below them, no new copy starts. A separate volume means a burst of large opens can't fill the database's disk.
<!-- /private -->

### Database disk and writes

The file-name index (a row per file) and the audit log grow the database; writes matter more than size, as SQLite takes one writer at a time. Writes include every sign-in, open, download, Follow start, audited folder listing and file-name search, session last-seen times (once a minute per session), source check results and index passes.

<!-- private -->
The database itself stays small. Folder listings are written for every folder listed below a source's root while **Audit folder listings** is on, the default; each file-name search is audited. The WAL grows during bursts of writes and is checkpointed back.
<!-- /private -->

### Network and source latency

Nothing is cached: every expanded folder is a live listing and every open a full fetch, so a source's latency adds to what users wait and holds a connector slot. Request rates:

- Follow: `followed tabs ÷ tail_interval_seconds` ranged reads a second.
- Auto-refresh: `users × expanded folders ÷ explorer_refresh_seconds` listings a second, plus one source list per user per interval (60 s when off).
- Background: `sources ÷ (source_check_minutes × 60)` listings and `sources ÷ (name_index_minutes × 60)` recursive listings a second.

<!-- private -->
Network latency and the source's disk make up the time a source takes to answer. Polling multiplies the requests a single open page makes: Follow sends one request every `tail_interval_seconds` per followed tab, each a ranged read on the source; auto-refresh lists each expanded folder again every `explorer_refresh_seconds`; the background listings for the file-name index are full recursive ones.
<!-- /private -->

### Push agents

Each connected agent holds one WebSocket (pings every 25 s from the agent, 30 s from the server); requests cost the round trip and the agent host's disk. A configured agent that is down costs only a failing status.

<!-- private -->
Listings and fetches are relayed down that connection.
<!-- /private -->

## Settings that trade load for freshness

In **Settings → Explorer and limits** (follow, refresh, limits, listing cap), **Settings → Source defaults** (checks, file-name index) and **Settings → Alerts**.

| Setting | Default | Raising it |
|---|---|---|
| **Tail interval** (`tail_interval_seconds`) | 2 s | Fewer Follow polls; new lines appear later. |
| **Refresh open folders** (`explorer_refresh_seconds`) | 30 s | Fewer re-listings; new files show later. 0 = off. |
| **Check sources in the background** (`source_check_minutes`) | 10 min | Less base load; a broken source is noticed later. 0 = off. |
| **Index file names**, **List each source's files every** (`name_index_enabled`, `name_index_minutes`) | on, 15 min | Fewer recursive listings and database writes; staler search. Off per source too. |
| **Check alerts every** (`alerts_interval_seconds`) | 60 s | Less reading of watched files; alerts fire later. |
| **Listings and downloads at once**, **At once on one source**, **Downloads per user** (`concurrency_global`, `concurrency_per_source`, `concurrency_user_transfers`) | 32, 8, 4 | More parallel work and load; past the limit, HTTP 503 with `Retry-After`. |
| **Entries per listing** (`listing_max_entries`) | 5000 | Bigger, slower listings of huge folders. |

<!-- private -->
What each setting drives: Tail interval, Follow polls per followed tab; Refresh open folders, re-listing every expanded folder per open page (fewer listings on every source); background check, one listing per source per interval (less base load per source); file-name index, a full recursive listing of each indexed source per interval and its rows in the database (less load on sources; search results are staler); alerts, reading the files that alerts watch (less load); concurrency, how many listings, opens, Tail polls and fetches run at once, in all and per source, and how many downloads and folder ZIPs each user may have in progress (more CPU and source load); downloads and folder ZIPs never take the last slot of a source nor the last one in all; entries per listing, the largest folder listing returned (more time per listing in huge folders). The measured effect of the file-name index is the difference between the `mixed` and `mixed-index-off` phases of each profile.
<!-- /private -->

## Limits of a single SQLite process

Ceilings that more hardware doesn't lift:

- **One writer at a time**: writes queue and fail after 30 s waiting for the lock. To be measured: the write rate where this shows in p95.
- **Bounded thread and connection pools**: a slow source call holds a server thread, but not a database connection: connections are only taken while the database is worked on, and given back before a source is read, before an answer is sent and between the steps of a request (checking the sign-in, checking permissions, the request itself), so a request waiting for a server thread holds none. More requests than threads queue for a thread instead of failing. When every connection is still busy after 10 seconds, the request gets 503 `database_busy` with `Retry-After`, not a 500.
- **Connector limits** are deliberate back-pressure: the 33rd concurrent source operation gets 503 with `Retry-After`; downloads and ZIPs take at most 31 of the 32, and 7 of a source's 8.
- **No horizontal scaling**: past the large profile, split users and sources over separate instances.

<!-- private -->
SQLite in WAL mode lets reads run during a write; sign-ins, audited opens and downloads, and file-name index passes compete for the lock. The API's endpoints are synchronous and run in the server's thread pool. Database access goes through a connection pool of `DATABASE_POOL_SIZE` (10) plus `DATABASE_MAX_OVERFLOW` (20), on SQLite as on PostgreSQL; a request ends its transaction before it calls a connector or an agent and before it sends its answer, so a slow source holds a thread and a connector slot, never a connection. A synchronous request runs in several steps on the thread pool (each dependency, the endpoint, the answer's validation) and waits for a thread between them: each dependency and each endpoint that only read ends its transaction in its own thread before it returns (`ends_read_transaction` and `ReleasingRoute`, `app/db.py` and `app/api/routing.py`), and one that raises is rolled back there, so no connection is held by a request waiting for a thread, and with more requests in flight than threads (40) the extra ones queue for a thread instead of taking every connection and leaving the threads waiting for one (the 503s the load test's ramp showed from 70 users). A request that finds no connection free within 10 seconds gets 503 `database_busy` with `Retry-After: 5` (logged as `database.pool_exhausted`). With the defaults at most 32 source operations run at once, and the 33rd open gets its 503 instead of waiting for a slot; the reserved slots mean listings, opens and Tail polls always have one. One instance per data directory (a second one refuses to start), and the scheduler and agent connections live in that process.
<!-- /private -->

## Repeating the measurements

Figures come from repeatable load tests of a release tag with default limits, run from another machine against real SSH, SMB and push-agent sources, and are published with their release and hardware.

<!-- private -->
The load-test kit's [README](../loadtest/README.md) has the details; in short:

1. Install the tools at the versions the README pins (k6, Docker, Python, Go).
2. Start the instance to measure, and give the kit its URL and allowed host (`LOADTEST_BASE_URL`, `LOADTEST_ALLOWED_HOSTS`), an admin account, and the source servers (SSH, SMB, WinRM) it should use.
3. Run `python loadtest/run.py --profile small` (then `medium`, `large`), from a machine other than the instance's.
4. Measure a release tag, with PerchTail's default limits. Copy the "For docs/sizing.md" table and the breaking point from `loadtest/results/<date>-<profile>/summary.md` into this page, with the release and hardware they came from, and update the profiles table.
<!-- /private -->
