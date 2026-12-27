"""Tamper-evidence for AuditLog: an HMAC-SHA256 hash chain over its rows
(see docs/security-model.md, "The audit log"). Each row's
row_hash covers its own content plus the previous row's hash, so altering
or deleting a row anywhere in the chain changes every hash after it --
detectable by app.audit_integrity.verify_chain(). Keyed (via
app.crypto.audit_chain_key(), not a bare hashlib.sha256) so the chain can't
be silently recomputed by anyone who only has the SQLite file itself (a
stolen backup, or limited SQL access) using this project's own public
source -- a keyless hash chain is fully reproducible from public data with
the same public algorithm, which would defeat the point against exactly
the "compromised admin account" threat this feature exists for. Writing
(chain_new_entry, called from app.audit.record_audit_event) and backfilling
rows written before this feature existed (backfill_chain_if_needed, called
at startup, once, before the chain starts) share
the same hashing function, so a fresh row and a backfilled historical one
are indistinguishable to verification.

Note on concurrency: two requests writing audit rows at once must not both
chain from the same tip, or verification reports a break that is no
tampering at all (e2e caught it once SQLite ran in WAL mode, where
readers no longer wait for writers). So chain_new_entry first takes
SQLite's write lock for the caller's transaction (a no-op UPDATE), or on
PostgreSQL a transaction-level advisory lock, then reads the tip: a second
writer blocks there until the first commits, and then sees its row. The
process-wide lock is taken only after
the database lock, so it can't deadlock against a transaction that already
holds the write lock and audits a second time.
"""

import hashlib
import hmac
import json
import os
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlmodel import Session, select

from app.auth.models import AuditChainState, AuditLog
from app.logging_config import get_logger

logger = get_logger(__name__)

_chain_write_lock = threading.Lock()

# The prev_hash of a row written while the stored signed tip's MAC doesn't
# verify (the tip was changed without the key): never a row's hash, so the
# row never links and the break stays in the chain, signed.
INVALID_TIP_PREV_HASH = "invalid-tip"

# The transaction-level advisory lock audit writers take on PostgreSQL
# (_take_write_lock): "PTAUDITC" in ASCII, apart from the instance lock's
# key (app/instance_lock.py, DATABASE_LOCK_KEY).
AUDIT_CHAIN_ADVISORY_LOCK = 0x50544155_44495443

# Held by a verification for its whole walk (app/audit_integrity.py) and by
# the audit purge for each chunk it deletes (app/audit_purge.py): the walk
# reads the log in blocks, so a chunk deleted between two blocks, with the
# anchor moved, would look like a break that isn't there. Reentrant, since
# recording known breaks verifies again.
chain_maintenance_lock = threading.RLock()


# The hash format new rows are written in. Format 1 (stored as null, every
# row written before 0.7.0) covers the row's original fields; format 2 also
# covers where the action came from (client_ip, user_agent, session_id) and
# the format number itself. Each row is verified by its own format, so rows
# written before an upgrade keep verifying unchanged.
CURRENT_HASH_FORMAT = 2


def compute_row_hash(
    key: bytes,
    prev_hash: str | None,
    *,
    user_id: int | None,
    action: str,
    target_type: str | None,
    target_id: int | None,
    timestamp: datetime,
    metadata: dict | None,
    hash_format: int | None = None,
    client_ip: str | None = None,
    user_agent: str | None = None,
    session_id: str | None = None,
) -> str:
    """Sorted keys and fixed separators so the same row always hashes the
    same way regardless of dict ordering; the timestamp is normalized to
    its own isoformat() string rather than relying on datetime's default
    str() conversion via json.dumps's `default`. `hash_format` picks the
    fields covered (see CURRENT_HASH_FORMAT); an unknown format hashes as
    format 2 with its own number, so it can never verify by accident."""
    fields = {
        "prev_hash": prev_hash,
        "user_id": user_id,
        "action": action,
        "target_type": target_type,
        "target_id": target_id,
        "timestamp": timestamp.isoformat(),
        "metadata": metadata,
    }
    if hash_format is not None and hash_format != 1:
        fields.update(
            {
                "hash_format": hash_format,
                "client_ip": client_ip,
                "user_agent": user_agent,
                "session_id": session_id,
            }
        )
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return hmac.new(key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def row_hash_for(key: bytes, prev_hash: str | None, row) -> str:
    """compute_row_hash over an AuditLog row, or any object with its
    columns (a row read with select()), by the row's own hash format."""
    return compute_row_hash(
        key,
        prev_hash,
        user_id=row.user_id,
        action=row.action,
        target_type=row.target_type,
        target_id=row.target_id,
        timestamp=row.timestamp,
        metadata=row.event_metadata,
        hash_format=row.hash_format,
        client_ip=row.client_ip,
        user_agent=row.user_agent,
        session_id=row.session_id,
    )


def current_chain_tip(session: Session) -> str | None:
    """The hash the next AuditLog row should chain from: the most recently
    written row's own hash if any row exists, else the purge anchor's hash
    if everything before it was already purged under retention (see
    app.audit_purge.run_audit_purge_sweep), else None for a chain that
    hasn't started yet (a brand-new install, or before the first backfill).
    Rows without a hash are skipped: a row written outside the app is never
    part of the chain (verification reports it), so the next entry chains
    from the last signed one.
    Doesn't need the HMAC key itself -- it only reads an already-computed
    hash, never recomputes one."""
    last_hash = session.exec(
        select(AuditLog.row_hash)
        .where(AuditLog.row_hash.is_not(None))
        .order_by(AuditLog.id.desc())
        .limit(1)
    ).first()
    if last_hash is not None:
        return last_hash
    state = session.exec(select(AuditChainState)).first()
    return state.anchor_hash if state else None


def compute_tip_mac(key: bytes, tip_hash: str | None) -> str:
    """HMAC-SHA256 under the chain key over the signed tip -- the row_hash of
    the chain's newest signed row (AuditChainState.tip_hash). Keyed the same
    way row hashes are (app.crypto.audit_chain_key), so no one without the
    key can forge a tip or repoint the stored one. row_hash already fixes a
    row's whole content and its place in the chain, so the hash alone is
    enough to catch deletion of the most recent rows; no id is stored, which
    lets the tip move with each write without flushing the new row early."""
    canonical = json.dumps({"tip_hash": tip_hash}, sort_keys=True, separators=(",", ":"))
    return hmac.new(key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def _pending_chain_state(session: Session) -> AuditChainState | None:
    """The AuditChainState this session added or changed and hasn't flushed
    yet, if any: what a query wouldn't see with autoflush off."""
    for obj in session.new:
        if isinstance(obj, AuditChainState):
            return obj
    for obj in session.dirty:
        if isinstance(obj, AuditChainState):
            return obj
    return None


def get_or_create_chain_state(session: Session) -> AuditChainState:
    """The singleton AuditChainState row, created (added, not committed) if
    it isn't there yet."""
    state = _pending_chain_state(session)
    if state is not None:
        return state
    state = session.exec(select(AuditChainState)).first()
    if state is None:
        state = AuditChainState()
        session.add(state)
    return state


def expected_chain_tip(session: Session) -> tuple[int | None, str] | None:
    """(row_id, row_hash) the stored tip should cover right now: the newest
    signed AuditLog row, else the purge anchor if everything was purged,
    else None for a chain with nothing signed. The id is only for reporting;
    the tip is compared by hash."""
    row = session.exec(
        select(AuditLog.id, AuditLog.row_hash)
        .where(AuditLog.row_hash.is_not(None))
        .order_by(AuditLog.id.desc())
        .limit(1)
    ).first()
    if row is not None:
        return (row[0], row[1])
    state = session.exec(select(AuditChainState)).first()
    if state is not None and state.anchor_hash is not None:
        return (state.anchor_row_id, state.anchor_hash)
    return None


def _set_chain_tip(session: Session, key: bytes, tip_hash: str | None) -> None:
    """Store `tip_hash` as the signed chain tip, or clear it when None."""
    state = get_or_create_chain_state(session)
    state.tip_hash = tip_hash
    state.tip_mac = compute_tip_mac(key, tip_hash) if tip_hash is not None else None


def _stored_tip(session: Session) -> tuple[str | None, str | None]:
    """(tip_hash, tip_mac) as this transaction sees them: a tip an earlier
    write of the same transaction set and hasn't flushed yet (so two writes
    in one transaction chain to each other whether or not the session
    autoflushes), else the columns read from the database. Read as columns,
    never from an AuditChainState the session may still hold from an earlier
    transaction, whose values another writer may have moved since."""
    pending = _pending_chain_state(session)
    if pending is not None:
        attrs = sa_inspect(pending).attrs
        if (
            pending in session.new
            or attrs.tip_hash.history.has_changes()
            or attrs.tip_mac.history.has_changes()
        ):
            return pending.tip_hash, pending.tip_mac
    row = session.exec(select(AuditChainState.tip_hash, AuditChainState.tip_mac)).first()
    if row is None:
        return None, None
    return row[0], row[1]


def chain_prev_hash(key: bytes, session: Session) -> str | None:
    """The prev_hash of the next row: the signed tip when one is stored, so
    a row written after the most recent entries were deleted doesn't link to
    the row before it and verification reports it as a break, permanently;
    INVALID_TIP_PREV_HASH when the stored tip's MAC doesn't verify (changed
    without the key), or when no tip is stored although the chain marker
    says one was established (taken away), so those breaks are permanent
    too; the newest signed row (current_chain_tip) only while no tip has
    been established yet (a new install, or an upgraded one before startup
    establishes it). Call under the write lock."""
    tip_hash, tip_mac = _stored_tip(session)
    if tip_mac is None:
        if marker_says_tip_established():
            logger.warning("audit_hash_chain.invalid_tip", reason="missing")
            return INVALID_TIP_PREV_HASH
        return current_chain_tip(session)
    if not hmac.compare_digest(tip_mac, compute_tip_mac(key, tip_hash)):
        logger.warning("audit_hash_chain.invalid_tip", reason="forged")
        return INVALID_TIP_PREV_HASH
    return tip_hash


def establish_chain_tip_if_missing(
    key: bytes, session: Session, data_dir: str | Path | None = None
) -> bool:
    """Run at startup (app/main.py): stores the signed tip from the newest
    signed row (update_chain_tip) only when no tip is stored and the chain
    marker doesn't say one was established (ChainMarker.tip_established), as
    on the first start of an install upgraded from a version without it. A
    stored tip is never touched, even when it no longer matches the newest
    row: that mismatch is the evidence that the most recent entries were
    deleted; nor is a tip taken away after it was established, which
    verification reports. Doesn't commit. Returns whether it ran."""
    _tip_hash, tip_mac = _stored_tip(session)
    if tip_mac is not None:
        return False
    marker = read_chain_marker(data_dir)
    if marker is not None and marker.tip_established:
        return False
    update_chain_tip(key, session)
    return True


def has_stored_tip(session: Session) -> bool:
    """Whether a signed tip is stored (its MAC is not checked here)."""
    return _stored_tip(session)[1] is not None


def mark_tip_established(session: Session, data_dir: str | Path | None = None) -> bool:
    """Run at startup (app/main.py) once a stored tip is committed: records
    in the chain marker that the tip was established, so a tip taken away
    from the database later is told apart from one never established (see
    chain_prev_hash). Leaves a missing marker to ensure_chain_marker, and
    never sets the field back to false. Returns whether it wrote the file."""
    marker = read_chain_marker(data_dir)
    if marker is None or marker.tip_established or not has_stored_tip(session):
        return False
    write_chain_marker(marker.path, marker.first_row_id, marker.started_at, tip_established=True)
    return True


def update_chain_tip(key: bytes, session: Session) -> None:
    """Recompute and store the signed chain tip (AuditChainState.tip_hash/
    tip_mac) from the current newest signed row (or the purge anchor). Used
    only where no tip is stored yet (establish_chain_tip_if_missing, at the
    startup of an install upgraded from a version without it), so an
    existing install doesn't look truncated before the tip is established;
    a stored tip is never recomputed from the rows, which would erase the
    evidence of a deleted tail. A chain with nothing signed clears the tip.
    Doesn't commit -- same caller's-transaction convention as the rest of
    the chain."""
    tip = expected_chain_tip(session)
    _set_chain_tip(session, key, tip[1] if tip is not None else None)


def _take_write_lock(session: Session) -> None:
    """Starts (or joins) the caller's write transaction before the tip is
    read, so the tip can't change under it before it commits. On SQLite an
    UPDATE matching no rows still takes the write lock, which is then held
    until the caller's commit or rollback. On PostgreSQL a transaction-level
    advisory lock does the same: a second writer, in this process or in
    another one on the same database, waits for it until the first commits,
    and under READ COMMITTED its next statement then sees the first one's
    row. The new row's id is drawn when it is flushed, still under the lock,
    so ids follow the chain's order."""
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        session.execute(text("UPDATE audit_chain_state SET id = id WHERE 0"))
    elif dialect == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": AUDIT_CHAIN_ADVISORY_LOCK}
        )


def chain_new_entry(key: bytes, session: Session, entry: AuditLog) -> None:
    """Sets prev_hash/row_hash on a not-yet-added AuditLog entry, in place,
    and moves the signed chain tip (AuditChainState.tip_hash/tip_mac) onto
    this row's hash, under the write lock and in the caller's transaction,
    so the newest row and the tip that vouches for it commit together. The
    entry itself is not added or flushed here (the caller adds it right
    after), so a pending row is never flushed early. The row chains from the
    signed tip, not from the newest row left (chain_prev_hash): a row
    written after the most recent entries were deleted keeps that deletion
    visible in the chain. A second write in the same transaction reads the
    tip the first one just set (_stored_tip), so the two chain to each other
    whether or not the session autoflushes. Also holds a process-wide lock
    across the read-tip-then-set step -- see this module's own docstring for
    what that does and doesn't protect against across separate
    transactions."""
    _take_write_lock(session)
    with _chain_write_lock:
        prev_hash = chain_prev_hash(key, session)
        entry.prev_hash = prev_hash
        entry.hash_format = CURRENT_HASH_FORMAT
        entry.row_hash = row_hash_for(key, prev_hash, entry)
        # Move the signed tip (AuditChainState) to this row, in the caller's
        # transaction and under the write lock: the newest row and the tip
        # that vouches for it commit together. The entry isn't added here
        # (the caller does, right after), so this stays a hash-only update
        # with no early flush of the pending row.
        _set_chain_tip(session, key, entry.row_hash)


def _has_anchor(state: AuditChainState | None) -> bool:
    return state is not None and (state.anchor_hash is not None or state.anchor_row_id is not None)


def first_signed_row_id(session: Session) -> int | None:
    """The lowest id among the rows that have a hash, or None."""
    return session.exec(
        select(AuditLog.id)
        .where(AuditLog.row_hash.is_not(None))
        .order_by(AuditLog.id.asc())
        .limit(1)
    ).first()


def chain_started_in_database(session: Session, state: AuditChainState | None) -> bool:
    """Whether the database says a row was ever signed: a signed row is
    there, or a purge left an anchor (only a signed chain is ever purged).
    Whoever can write to the database controls both, so this alone never
    decides that the chain hasn't started: see ChainMarker."""
    return _has_anchor(state) or first_signed_row_id(session) is not None


# The chain marker: a file in DATA_DIR, outside the database, written when
# the chain starts (the first start of a version that has it, once the
# startup backfill and seeding have run) and never removed by the app.
# With it present, a database without hashes nor anchor isn't a chain that
# hasn't started yet but one whose hashes were taken away: nothing is
# signed late, and verification reports it (reason "chain_reset",
# app.audit_integrity). A restore (app/backup.py) writes it again when the
# restored database has a chain.
CHAIN_MARKER_NAME = ".audit-chain-started"


@dataclass(frozen=True)
class ChainMarker:
    path: Path
    started_at: str | None
    # The lowest signed row when the marker was written; None when the
    # audit log was still empty then.
    first_row_id: int | None
    # Whether the signed chain tip (AuditChainState.tip_*) was established
    # in the database: from then on a missing tip was taken away, never one
    # still to establish. False when the field is absent (markers written
    # before it existed).
    tip_established: bool = False


def chain_marker_path(data_dir: str | Path | None = None) -> Path:
    if data_dir is None:
        from app.config import get_settings  # deferred: tests rebuild Settings

        data_dir = get_settings().data_dir
    return Path(data_dir) / CHAIN_MARKER_NAME


def read_chain_marker(data_dir: str | Path | None = None) -> ChainMarker | None:
    """The marker in DATA_DIR, or None when there is none. A marker that
    can't be read or parsed still counts as present (fail closed): what
    matters is that the chain was started here; it also counts as saying
    the tip was established."""
    path = chain_marker_path(data_dir)
    if not path.exists():
        return None
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        content = None
    if not isinstance(content, dict):
        return ChainMarker(path=path, started_at=None, first_row_id=None, tip_established=True)
    first = content.get("first_row_id")
    started_at = content.get("started_at")
    return ChainMarker(
        path=path,
        started_at=started_at if isinstance(started_at, str) else None,
        first_row_id=first if isinstance(first, int) and not isinstance(first, bool) else None,
        tip_established=content.get("tip_established") is True,
    )


# What marker_says_tip_established last read, by the marker file's path and
# its stat signature, so an audit write doesn't read the file each time.
_tip_established_cache: dict[Path, tuple[tuple[int, int, int], bool]] = {}
_tip_established_lock = threading.Lock()


def marker_says_tip_established() -> bool:
    """Whether the chain marker in DATA_DIR says the signed tip was
    established. Asked only when no tip is stored (chain_prev_hash); the
    file is read again only when its stat signature changes. A marker
    that can't be examined counts as saying so (fail closed)."""
    path = chain_marker_path()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    signature = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    with _tip_established_lock:
        cached = _tip_established_cache.get(path)
        if cached is not None and cached[0] == signature:
            return cached[1]
    marker = read_chain_marker(path.parent)
    established = marker is not None and marker.tip_established
    with _tip_established_lock:
        _tip_established_cache[path] = (signature, established)
    return established


def write_chain_marker(
    path: Path,
    first_row_id: int | None,
    started_at: str | None = None,
    *,
    tip_established: bool = False,
) -> None:
    """Writes the marker at path (0600), through a temporary file renamed
    into place."""
    content = {
        "started_at": started_at or datetime.now(UTC).isoformat(timespec="seconds"),
        "first_row_id": first_row_id,
        "tip_established": tip_established,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(content))
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def ensure_chain_marker(session: Session, data_dir: str | Path | None = None) -> bool:
    """Run at startup (app/main.py), once the backfill and seeding have
    run and committed: writes the marker when there is none, with the
    lowest signed row, and fills that row in on a marker written while the
    audit log was still empty (unless a row without a hash is there, which
    verification reports). Records that the tip was established once one is
    stored (ChainMarker.tip_established), and keeps that value on every
    rewrite. Never removes it. Returns whether it wrote the file."""
    marker = read_chain_marker(data_dir)
    first = first_signed_row_id(session)
    has_tip = has_stored_tip(session)
    if marker is None:
        write_chain_marker(chain_marker_path(data_dir), first, tip_established=has_tip)
        return True
    first_row_id = marker.first_row_id
    if first_row_id is None and first is not None and not unsigned_row_ids(session, 1):
        first_row_id = first
    established = marker.tip_established or has_tip
    if first_row_id != marker.first_row_id or established != marker.tip_established:
        write_chain_marker(
            marker.path, first_row_id, marker.started_at, tip_established=established
        )
        return True
    return False


def chain_reset_row_id(
    session: Session, state: AuditChainState | None, marker: ChainMarker | None
) -> int | None:
    """With the marker present, the row to report when the database no
    longer holds the chain the marker says was started: no purge anchor
    and no signed row at or before the marker's first one (the hashes were
    taken away, or everything was deleted). The first row left, or the
    marker's first row when none is. None when there's no such reset.
    A purge anchor is checked elsewhere (app.audit_integrity)."""
    if marker is None or _has_anchor(state):
        return None
    first_signed = first_signed_row_id(session)
    first_row = session.exec(select(AuditLog.id).order_by(AuditLog.id.asc()).limit(1)).first()
    if marker.first_row_id is None:
        return first_row if first_signed is None else None
    if first_signed is not None and first_signed <= marker.first_row_id:
        return None
    return first_row if first_row is not None else marker.first_row_id


def backfill_chain_if_needed(
    key: bytes, session: Session, *, marker: ChainMarker | None = None
) -> int:
    """Signs the AuditLog rows written before this feature existed, in id
    order, once: only while the chain hasn't started yet (no row signed, no
    purge anchor, and no chain marker in DATA_DIR, `marker`, see
    ChainMarker), i.e. the first start after upgrading to the version that
    brought it.

    That is the only time a row is ever signed after it was written. Any
    other row without a hash is left as it is: nothing the app writes lacks
    one, so verification reports it as tampering (unsigned_row_ids and
    chain_reset_row_id, app.audit_integrity). An event a migration has to
    record goes through the audit outbox instead (app/audit_outbox.py).
    Idempotent. Must run before anything else in this process can call
    chain_new_entry/record_audit_event -- app.main's lifespan calls this
    first in its startup session, before any of the seed_* calls. Doesn't
    commit. Returns the number of rows signed, for the caller to log."""
    if marker is not None:
        # The marker says the chain was started: rows without a hash now
        # had theirs taken away (or were never the app's), and are never
        # signed.
        return 0
    state = session.exec(select(AuditChainState)).first()
    if chain_started_in_database(session, state):
        return 0
    rows = session.exec(
        select(AuditLog).where(AuditLog.row_hash.is_(None)).order_by(AuditLog.id.asc())
    ).all()
    if not rows:
        return 0

    prev_hash = current_chain_tip(session)
    for row in rows:
        # Their hash covers their own (original) fields, whatever format
        # they were stored with.
        row.prev_hash = prev_hash
        row.row_hash = row_hash_for(key, prev_hash, row)
        session.add(row)
        prev_hash = row.row_hash
    # Establish the signed tip over the newest row just signed, so an
    # install upgraded to this version doesn't look truncated on the first
    # verify (the migration couldn't, having no key).
    _set_chain_tip(session, key, prev_hash)
    return len(rows)


def unsigned_row_ids(session: Session, limit: int | None = None) -> list[int]:
    """AuditLog rows with no hash, in id order. After the startup backfill
    there should be none: each one was written outside the app."""
    query = select(AuditLog.id).where(AuditLog.row_hash.is_(None)).order_by(AuditLog.id.asc())
    if limit is not None:
        query = query.limit(limit)
    return list(session.exec(query).all())


def resign_chain(key: bytes, session: Session) -> int:
    """Recomputes every row's hash under `key`, in id order from the purge
    anchor (whose stored hash is kept as it is): the credential key the
    chain is keyed from was rotated (app/rotate_credential_key.py). The
    caller verifies the chain under the old key first -- re-signing a
    tampered chain would vouch for the tampering. Doesn't commit. Returns
    the number of rows re-signed. Also signs the chain tip again under
    `key`, over the newest re-signed row (or the anchor), so the next entry
    chains from it (chain_prev_hash)."""
    state = session.exec(select(AuditChainState)).first()
    prev_hash = state.anchor_hash if state else None
    from app.audit_integrity import KNOWN_BREAKS_ACTION  # deferred: it imports this module

    count = 0
    last_id = 0
    # Row id -> its new hash, for the known-break entries below.
    new_hashes: dict[int, str] = {}
    while True:
        # In blocks, not one cursor held open while rows are updated.
        rows = session.exec(
            select(AuditLog).where(AuditLog.id > last_id).order_by(AuditLog.id.asc()).limit(1000)
        ).all()
        if not rows:
            _set_chain_tip(session, key, prev_hash)
            return count
        for row in rows:
            if row.action == KNOWN_BREAKS_ACTION and isinstance(row.event_metadata, dict):
                # A recorded known break names rows by their hash; those
                # rows were all re-signed above it, so it names the new
                # hashes (a new dict, so the JSON column is saved).
                row.event_metadata = _with_new_hashes(row.event_metadata, new_hashes)
            row.prev_hash = prev_hash
            row.row_hash = row_hash_for(key, prev_hash, row)
            session.add(row)
            prev_hash = row.row_hash
            new_hashes[row.id] = row.row_hash
            count += 1
        last_id = rows[-1].id


def _with_new_hashes(metadata: dict, new_hashes: dict[int, str]) -> dict:
    updated = dict(metadata)
    for key in ("breaks", "leaves"):
        items = metadata.get(key)
        if isinstance(items, list):
            updated[key] = [
                (
                    {**item, "row_hash": new_hashes.get(item.get("id"), item.get("row_hash"))}
                    if isinstance(item, dict)
                    else item
                )
                for item in items
            ]
    return updated
