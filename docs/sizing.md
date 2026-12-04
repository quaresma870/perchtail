# Sizing guide

What to give one PerchTail instance for a number of people using it at the same time. PerchTail is one process ([high-availability.md](high-availability.md)), so sizing means one machine or one pod: CPU, memory, a scratch disk and a data disk. The recommendations come from load tests of the 1.0 code with SQLite, the default limits and a mix of SSH, SMB, local and push-agent sources (about five sources per person); WinRM wasn't part of them.

<!-- private -->
The load-test kit in [`loadtest/`](../loadtest/README.md) produced them, with the `small`, `medium` and `large` profiles (`loadtest/profiles/`) and WinRM left out. Re-run it to check another release, other hardware or a different mix.
<!-- /private -->

## Recommended configuration

| People using it at once | CPU | Memory | Scratch disk (`SCRATCH_MAX_GB`) | Data disk |
|---|---|---|---|---|
| Up to 10 | 2 cores | 1 GiB | 10 GB (`5`, the default) | 5 GB |
| Up to 50 | 4 cores | 2 GiB | 20 GB (`10`) | 10 GB |
| Up to about 60 | 4 cores | 4 GiB | 32 GB (`16`) | 20 GB |

Above that, split people and sources over several instances, each sized as above: more CPU or memory doesn't make one instance serve many more people at once, because a single process does all the work.

How to read the table:

- **People at once** means people browsing, opening, following and downloading at the same moment, not accounts. Those signed in but idle cost little.
- **CPU**: one process uses a little over one core most of the time; the other cores take the bursts (many sign-ins at once, decompressing, encryption towards sources).
- **Memory** is what to allow, page cache included. On Kubernetes, use it as the memory limit and half of it as the request (see [kubernetes.md](kubernetes.md)); `/tmp` is in memory there and counts against the limit.
- **Scratch disk** holds copies of the files being opened and downloaded. Give the volume about twice `SCRATCH_MAX_GB`, because copies that start together can pass it (see [Scratch disk](#scratch-disk)).
- **Data disk** holds the database, the encrypted backups (`BACKUP_KEEP`, 7 by default) and the app's logs (`LOG_MAX_TOTAL_MB`, 2 GB by default). The database itself stays small; the file-name index and the audit log are what grow it.
- **WinRM sources** (deprecated in 1.0) cost far more per read than the other protocols: allow more headroom, or [move those sources](source-setup.md#moving-a-winrm-source).

## What drives each resource

### CPU

Talking to sources (SSH and SFTP, SMB signing, WinRM's XML), decompressing `.gz` files and members, building folder ZIPs, signing people in (each password check is deliberately slow), and serving browsers and the database. Source checks and the file-name index add a base cost per source with nobody signed in.

### Memory

Fetched files stream to scratch, not memory. Memory grows with the number of requests in progress and connected push agents (each holds a WebSocket). Reading scratch files back also fills the page cache, which the kernel gives back when memory is needed.

### Scratch disk

Every download from a remote source (SSH, SMB, WinRM, push agent), and every open of a file up to **Open from the end above** (50 MB by default), is fetched whole into scratch; a larger file opens at its end without scratch unless the user loads it whole. Local sources serve plain files in place. Decompressed `.gz` files and members count at their decompressed size; Follow uses no scratch. A copy stays until its tab closes or for `SCRATCH_IDLE_SECONDS` (5 minutes); a download's only for the transfer. Ten people downloading a 500 MB log at once need 5 GB.

Limits: `SCRATCH_MAX_GB` (oldest unused copies evicted first; once that isn't enough, new fetches are refused with HTTP 507), `SCRATCH_MIN_FREE_GB`/`SCRATCH_MIN_FREE_PERCENT` (the same refusal when the disk itself runs low), and per file `MAX_FETCH_MB` and `MAX_DECOMPRESSED_MB`. `SCRATCH_MAX_GB` is checked as each copy starts, so copies running at the same time can pass it; with large files opened by several people at once, a scratch volume of twice `SCRATCH_MAX_GB` is a sensible floor. Put scratch on its own volume (see `docker-compose.yml`), so a burst of large opens can't fill the database's disk.

<!-- private -->
The worst case of copies passing `SCRATCH_MAX_GB` is `concurrency_global × MAX_FETCH_MB` (64 GiB with the defaults; a decompressed file counts up to `MAX_DECOMPRESSED_MB`). A folder ZIP needs room for its largest file (twice when downloads are redacted). A file that grows while it is copied is copied up to where it ends when the copy reaches it, so a fast-growing file takes longer to open over SSH.
<!-- /private -->

### Database disk and writes

The file-name index (a row per file) and the audit log grow the database; writes matter more than size, as SQLite takes one writer at a time. Writes include every sign-in, open, download, Follow start, audited folder listing and file-name search, session last-seen times, source check results and index passes.

### Network and source latency

Nothing is cached: every expanded folder is a live listing and every open a full fetch, so a source's latency adds to what people wait and holds a connector slot. Request rates:

- Follow: `followed tabs ÷ tail_interval_seconds` ranged reads a second. The viewer reads at most about 4 MB/s per followed file with the default 2 s interval; a log written faster than that falls behind.
- Auto-refresh: `people × expanded folders ÷ explorer_refresh_seconds` listings a second, plus one source list per person per interval.
- Background: `sources ÷ (source_check_minutes × 60)` listings and `sources ÷ (name_index_minutes × 60)` recursive listings a second.

### Push agents

Each connected agent holds one WebSocket; requests cost the round trip and the agent host's disk. A configured agent that is down costs only a failing status.

## Settings that trade load for freshness

In **Settings → Explorer and limits** (follow, refresh, limits, listing cap), **Settings → Source defaults** (checks, file-name index) and **Settings → Alerts**.

| Setting | Default | Raising it |
|---|---|---|
| **Tail interval** (`tail_interval_seconds`) | 2 s | Fewer Follow polls; new lines appear later. |
| **Refresh open folders** (`explorer_refresh_seconds`) | 30 s | Fewer re-listings; new files show later. 0 = off. |
| **Check sources in the background** (`source_check_minutes`) | 10 min | Less base load; a broken source is noticed later. 0 = off. |
| **Index file names**, **List each source's files every** (`name_index_enabled`, `name_index_minutes`) | on, 30 min (at least 15) | Fewer recursive listings and database writes; staler search. Off per source too. |
| **Check alerts every** (`alerts_interval_seconds`) | 60 s | Less reading of watched files; alerts fire later. |
| **Listings and downloads at once**, **At once on one source**, **Downloads per user** (`concurrency_global`, `concurrency_per_source`, `concurrency_user_transfers`) | 32, 8, 2 | More parallel work and load; past the limit, HTTP 503 with `Retry-After`. Raising them doesn't let one instance serve more people at once, so they don't go above 32, 16 and 8: one process saturates before more could help. |
| **Entries per listing** (`listing_max_entries`) | 5000 | Bigger, slower listings of huge folders. |

With many people at once, a longer file-name index interval is the first setting to try: the index's recursive listings compete with people's requests.

## Limits of a single process

Ceilings that more hardware doesn't lift:

- **One writer at a time** on SQLite: writes queue, and fail after 30 s waiting for the lock.
- **Bounded thread and connection pools**: a slow source call holds a server thread, but never a database connection. More requests than threads queue for a thread instead of failing; a request that finds no database connection free after 10 seconds gets 503 `database_busy` with `Retry-After`.
- **Connector limits** are deliberate back-pressure: the 33rd concurrent source operation gets 503 with `Retry-After`; downloads and ZIPs take at most 31 of the 32, and 7 of a source's 8.
- **No horizontal scaling**: one instance per data directory and per database. Past the last row of the table, split people and sources over separate instances.

<!-- private -->
SQLite in WAL mode lets reads run during a write. A request ends its transaction before it calls a connector or an agent and before it sends its answer, so a slow source holds a thread and a connector slot, never a connection (`ends_read_transaction` and `ReleasingRoute`, `app/db.py` and `app/api/routing.py`). The pool is `DATABASE_POOL_SIZE` (10) plus `DATABASE_MAX_OVERFLOW` (20), on SQLite as on PostgreSQL; the server's thread pool has 40 threads.
<!-- /private -->
