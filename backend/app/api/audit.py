import csv
import io
import json
import threading
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, field_serializer
from sqlalchemy import and_, false, or_
from sqlmodel import Session, func, select
from starlette.concurrency import run_in_threadpool

from app.api.auth import get_current_active_user, require_super_admin
from app.api.routing import ReleasingRoute
from app.audit import record_audit_event
from app.audit_documents import (
    ENTRIES_DIGEST_START,
    ENTRY_FIELDS,
    ENTRY_RECORD,
    EntryNames,
    entry_document,
    known_breaks_between,
    next_entries_digest,
    summary_document,
)
from app.audit_integrity import (
    NoRaceBreaksError,
    _recorded_known_breaks,
    record_known_breaks,
    verify_and_report,
)
from app.audit_labels import NAMED_TARGET_TYPES, describe_target, prefetch_targets
from app.auth.models import AuditChainState, AuditLog, GlobalCapability, User
from app.auth.rbac import concealed, require_global_capability
from app.crypto import audit_chain_key
from app.csv_safety import safe_cell
from app.db import end_transaction, ends_read_transaction, get_session
from app.logging_config import get_logger
from app.system_settings import get_bool
from app.timeutils import utc_iso, utcnow

logger = get_logger(__name__)

router = APIRouter(prefix="/audit", tags=["audit"], route_class=ReleasingRoute)

_require_view_capability = require_global_capability(
    GlobalCapability.view_audit_log, get_current_active_user
)


@ends_read_transaction
def require_view(
    user: User = Depends(get_current_active_user), session: Session = Depends(get_session)
) -> User:
    """view_audit_log, while the audit log page is on (audit_view_enabled).
    Turned off, the audit log answers 404 to everyone but a super admin,
    the auditor of last resort; events are still recorded."""
    if not user.role.is_super_admin and not get_bool(session, "audit_view_enabled"):
        raise concealed("Not Found", reason="audit_view_disabled", user=user)
    return _require_view_capability(user)


# A safety valve for load (an unbounded page could pull the whole table into
# memory), not a design goal -- same spirit as the scratch store's size guard
# and the search indexer's max-file-size cap.
MAX_LIMIT = 200


class AuditLogEntryPublic(BaseModel):
    id: int
    user_id: int | None
    username: str | None
    action: str
    target_type: str | None
    target_id: int | None
    # UTC, with its zone (ends in Z): stored without one, so it would
    # otherwise read as local time.
    timestamp: datetime
    metadata: dict | None
    # Where it came from (app/request_context.py); null for entries written
    # by background jobs or before 0.7.0.
    client_ip: str | None = None
    user_agent: str | None = None
    session_id: str | None = None
    # What the entry is about, by name: as recorded when it was
    # written, or, for entries older than 0.5.3, the object's current name
    # (target_name_is_current), since those can't be backfilled.
    target_name: str | None = None
    target_context: str | None = None
    target_name_is_current: bool = False
    # Whether the object still exists, so the page can link to it.
    target_exists: bool = False

    @field_serializer("timestamp")
    def _utc(self, value: datetime) -> str:
        return utc_iso(value)


class AuditLogPage(BaseModel):
    items: list[AuditLogEntryPublic]
    total: int


class AuditTargetOption(BaseModel):
    id: int
    name: str


class AuditLogFilterOptions(BaseModel):
    """Distinct actions/target_types actually present in AuditLog right now,
    not a hardcoded list -- new action namespaces slot in automatically as
    they're written, the same "always accurate, not a guess that goes
    stale" reasoning already used for Search's source-name matching."""

    actions: list[str]
    target_types: list[str]
    # Per named target type, the targets that appear in the log, newest
    # first: their current name, or the name recorded when they were
    # last touched if they're gone since.
    targets: dict[str, list[AuditTargetOption]] = {}


# Targets listed per type in the filter; older ones can still be reached
# by filtering on the whole type.
MAX_TARGET_OPTIONS = 500


def _action_condition(action: str):
    """A trailing ".*" (e.g. "source.*") matches every action under that
    namespace via a prefix match; anything else matches exactly -- lets the
    frontend offer both a coarse "Sources" filter and a specific
    "source.delete" one from the same distinct-actions list."""
    if action.endswith(".*"):
        # autoescape=True: the prefix can itself contain a literal "_" (e.g.
        # "role_grant.*"), which SQL LIKE otherwise treats as a single-char
        # wildcard, not a literal underscore -- autoescape backslash-escapes
        # it (and any literal "%") before building the LIKE pattern.
        return AuditLog.action.startswith(action[:-1], autoescape=True)
    return AuditLog.action == action


def _filter_conditions(
    *,
    action: list[str] | None,
    target_type: list[str] | None,
    target: list[str] | None,
    user_id: int | None,
    since: datetime | None,
    until: datetime | None,
) -> list:
    """The WHERE conditions of the audit log's filters, shared by the page
    (GET /audit) and the export (GET /audit/export), so both select the
    same entries. 422 on a target that isn't type:id."""
    conditions = []
    if action:
        conditions.append(or_(*(_action_condition(a) for a in action)))
    # Whole types and single targets ("source:5") both narrow the target;
    # an entry matching any of them is shown.
    target_conditions = []
    if target_type:
        target_conditions.append(AuditLog.target_type.in_(target_type))
    for item in target or []:
        kind, _, raw_id = item.partition(":")
        if not raw_id.isdigit():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"target must be type:id, got {item!r}",
            )
        target_conditions.append(
            and_(AuditLog.target_type == kind, AuditLog.target_id == int(raw_id))
        )
    if target_conditions:
        conditions.append(or_(*target_conditions))
    if user_id is not None:
        conditions.append(AuditLog.user_id == user_id)
    if since is not None:
        conditions.append(AuditLog.timestamp >= since)
    if until is not None:
        conditions.append(AuditLog.timestamp <= until)
    return conditions


def entry_names(session: Session, rows: list[AuditLog]) -> list[EntryNames]:
    """For each row, in order: its user's current username, and what it is
    about by name, as recorded when it was written or, for an entry older
    than 0.5.3 that recorded none, as the object is named now
    (target_name_is_current). In a few queries for all the rows."""
    user_ids = {row.user_id for row in rows if row.user_id is not None}
    usernames: dict[int, str] = {}
    if user_ids:
        usernames = {
            u.id: u.username for u in session.exec(select(User).where(User.id.in_(user_ids))).all()
        }

    # Rows for every target, in a few queries (see prefetch_targets); kept
    # referenced so describe_target finds them in the session.
    _loaded = prefetch_targets(session, [(row.target_type, row.target_id) for row in rows])
    current: dict[tuple, dict] = {}
    out = []
    for row in rows:
        key = (row.target_type, row.target_id)
        if row.target_id is not None and key not in current:
            current[key] = describe_target(session, row.target_type, row.target_id)
        now = current.get(key, {})
        recorded = row.event_metadata if isinstance(row.event_metadata, dict) else {}
        use_current = "target_name" not in recorded and "target_name" in now
        names = now if use_current else recorded
        out.append(
            EntryNames(
                username=usernames.get(row.user_id) if row.user_id is not None else None,
                target_name=_as_text(names.get("target_name")),
                target_context=_as_text(names.get("target_context")),
                target_name_is_current=use_current,
                target_exists="target_name" in now,
            )
        )
    return out


@router.get("", response_model=AuditLogPage)
def list_audit_log(
    limit: int = Query(50, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
    action: list[str] | None = Query(None),
    target_type: list[str] | None = Query(None),
    target: list[str] | None = Query(None),
    user_id: int | None = Query(None),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
    sort: Literal["time", "user", "action", "target"] = Query("time"),
    order: Literal["asc", "desc"] = Query("desc"),
    user: User = Depends(require_view),
    session: Session = Depends(get_session),
):
    """A page of the audit log, filtered and sorted. Sorting is done here,
    not in the browser, so it covers every matching entry and not only the
    page on screen. Ties keep the newest first."""
    conditions = _filter_conditions(
        action=action,
        target_type=target_type,
        target=target,
        user_id=user_id,
        since=since,
        until=until,
    )

    count_query = select(func.count()).select_from(AuditLog)
    direction = (lambda column: column.asc()) if order == "asc" else (lambda column: column.desc())
    rows_query = select(AuditLog)
    if sort == "user":
        # By username; entries without a user (failed sign-ins of unknown
        # names, system events) sort as an empty name.
        rows_query = rows_query.outerjoin(User, User.id == AuditLog.user_id)
        keys = [direction(func.coalesce(User.username, ""))]
    elif sort == "action":
        keys = [direction(AuditLog.action)]
    elif sort == "target":
        keys = [direction(AuditLog.target_type), direction(AuditLog.target_id)]
    else:
        keys = [direction(AuditLog.timestamp)]
    rows_query = rows_query.order_by(*keys, AuditLog.timestamp.desc(), AuditLog.id.desc())
    for condition in conditions:
        count_query = count_query.where(condition)
        rows_query = rows_query.where(condition)

    total = session.exec(count_query).one()
    rows = session.exec(rows_query.offset(offset).limit(limit)).all()

    items = [
        AuditLogEntryPublic(
            id=row.id,
            user_id=row.user_id,
            username=names.username,
            action=row.action,
            target_type=row.target_type,
            target_id=row.target_id,
            timestamp=row.timestamp,
            metadata=row.event_metadata,
            target_name=names.target_name,
            target_context=names.target_context,
            target_name_is_current=names.target_name_is_current,
            target_exists=names.target_exists,
            client_ip=row.client_ip,
            user_agent=row.user_agent,
            session_id=row.session_id,
        )
        for row, names in zip(rows, entry_names(session, rows), strict=True)
    ]
    # Reading the audit log is itself audited: who looked, at what. Written
    # after the page is read, so it isn't on the page it records.
    record_audit_event(
        session,
        user_id=user.id,
        action="audit.view",
        target_type="audit_log",
        metadata=_view_filters(
            action=action,
            target_type=target_type,
            target=target,
            user_id=user_id,
            since=since,
            until=until,
            sort=sort,
            order=order,
            offset=offset,
        ),
    )
    session.commit()
    return AuditLogPage(items=items, total=total)


def _view_filters(**filters) -> dict:
    """The filters an audit.view entry records: only the ones that were set,
    times as UTC strings."""
    out: dict = {}
    for key, value in filters.items():
        if value is None or value == [] or (key == "offset" and value == 0):
            continue
        out[key] = utc_iso(value) if isinstance(value, datetime) else value
    return out


def _as_text(value) -> str | None:
    return value if isinstance(value, str) else None


# --- Export ------------------------------------------------------------------

# Rows read per block: each block in a short session of its own, so no
# transaction stays open while the answer is sent.
EXPORT_BLOCK_ROWS = 1000
EXPORT_RETRY_AFTER_SECONDS = 5

# Who has an export running: at most one per user at a time.
_exports_lock = threading.Lock()
_exporting: set[int] = set()

# The page's sorting and paging, which an export doesn't take.
_EXPORT_REFUSED_PARAMS = frozenset({"sort", "order", "offset", "limit"})


def _take_export_slot(user_id: int) -> None:
    with _exports_lock:
        if user_id in _exporting:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "message": "An export of the audit log you started is still running. "
                    "Wait for it to finish, then try again.",
                    "error_code": "busy",
                    "scope": "user",
                },
                headers={"Retry-After": str(EXPORT_RETRY_AFTER_SECONDS)},
            )
        _exporting.add(user_id)


def _release_export_slot(user_id: int) -> None:
    with _exports_lock:
        _exporting.discard(user_id)


def _csv_cell(value) -> str:
    """A value as a CSV cell: empty for null, metadata as compact JSON, and
    a quote in front of anything a spreadsheet would run as a formula
    (app/csv_safety.py)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    else:
        text = str(value)
    return safe_cell(text)


def _csv_lines(rows: list[list]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _jsonl_line(document: dict) -> bytes:
    return (json.dumps(document, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _export_blocks(bind, conditions: list, max_id: int):
    """The matching entries up to max_id, in id order, as documents, a
    block at a time: each block read by keyset in a session of its own,
    closed before the block is yielded."""
    last_id = 0
    while True:
        with Session(bind) as block_session:
            rows = block_session.exec(
                select(AuditLog)
                .where(AuditLog.id > last_id, AuditLog.id <= max_id, *conditions)
                .order_by(AuditLog.id.asc())
                .limit(EXPORT_BLOCK_ROWS)
            ).all()
            if not rows:
                return
            documents = [
                entry_document(row, names)
                for row, names in zip(rows, entry_names(block_session, rows), strict=True)
            ]
        yield documents
        last_id = documents[-1]["id"]


def _export_stream(
    *,
    user_id: int,
    export_format: str,
    bind,
    conditions: list,
    max_id: int,
    summary: dict,
    recorded_breaks: tuple[dict[int, dict], dict[int, str]] = ({}, {}),
):
    """The body of an export. Its first step yields nothing, so the caller
    starts it before answering and the export slot is released however it
    ends (sent, failed, or abandoned by the client). A failure part way
    ends the answer without the JSON Lines summary, which is signed with the
    audit chain key and lists the `recorded_breaks` (race breaks and fork
    leaves, app/audit_integrity.py) among the entries written."""
    try:
        yield b""
        if export_format == "csv":
            yield _csv_lines([list(ENTRY_FIELDS)])
        rows = 0
        first_id = last_id = None
        digest = ENTRIES_DIGEST_START
        for documents in _export_blocks(bind, conditions, max_id):
            if first_id is None:
                first_id = documents[0]["id"]
            last_id = documents[-1]["id"]
            rows += len(documents)
            if export_format == "csv":
                yield _csv_lines(
                    [[_csv_cell(doc[field]) for field in ENTRY_FIELDS] for doc in documents]
                )
            else:
                for doc in documents:
                    digest = next_entries_digest(digest, doc["row_hash"])
                yield b"".join(
                    _jsonl_line({"record_type": ENTRY_RECORD, **doc}) for doc in documents
                )
        if export_format == "jsonl":
            yield _jsonl_line(
                summary_document(
                    **summary,
                    key=audit_chain_key(),
                    rows=rows,
                    first_id=first_id,
                    last_id=last_id,
                    entries_digest=digest,
                    known_breaks=known_breaks_between(*recorded_breaks, first_id, last_id),
                )
            )
    except Exception as exc:
        logger.error("audit.export_failed", user_id=user_id, error=type(exc).__name__)
        raise
    finally:
        _release_export_slot(user_id)


_STREAM_END = object()


async def _until_disconnected(request: Request, stream):
    """The export's chunks for the response, a block at a time off the
    event loop. Between chunks it asks whether the client has gone; if so,
    or if the response is cancelled, it closes `stream`, which releases the
    export slot at once instead of after the last block."""
    try:
        while True:
            chunk = await run_in_threadpool(next, stream, _STREAM_END)
            if chunk is _STREAM_END:
                return
            yield chunk
            if await request.is_disconnected():
                return
    finally:
        # Nothing is reading the stream here: a block read in a worker
        # thread has ended before a cancellation reaches this point.
        stream.close()


_PERIOD_FILTERS = frozenset({"since", "until"})


def _period_only(filters: dict) -> bool:
    """Whether the export is narrowed by a period and nothing else."""
    return bool(filters) and set(filters) <= _PERIOD_FILTERS


def _period_id_range(session: Session, conditions: list, max_id: int) -> list:
    """For an export narrowed by a period only: every entry from the first
    to the last one (by id, up to max_id) whose timestamp falls in it, so
    the chain it holds has no gap. A timestamp is set before the entry
    takes its place in the chain, so entries written at the same moment as
    either end, or after a clock step back, can sit between the two with a
    timestamp just outside the period; they are exported too. No entry in
    the period: nothing is."""
    low, high = session.exec(
        select(func.min(AuditLog.id), func.max(AuditLog.id)).where(
            AuditLog.id <= max_id, *conditions
        )
    ).one()
    if low is None:
        return [false()]
    return [AuditLog.id >= low, AuditLog.id <= high]


@router.get("/export")
def export_audit_log(
    request: Request,
    format: Literal["jsonl", "csv"] = Query(...),
    action: list[str] | None = Query(None),
    target_type: list[str] | None = Query(None),
    target: list[str] | None = Query(None),
    user_id: int | None = Query(None),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
    user: User = Depends(require_view),
    session: Session = Depends(get_session),
):
    """Every entry matching the page's filters, in id order (the chain's),
    with its place in the hash chain, as JSON Lines ending in a summary or
    as CSV. Only entries up to the last one when the export starts: its own
    audit.export entry, written and committed before the first byte, isn't
    in it. One export at a time per user. Sorting and paging are refused:
    an export is always the whole selection in the chain's order."""
    refused = sorted(_EXPORT_REFUSED_PARAMS.intersection(request.query_params.keys()))
    if refused:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"An export is every matching entry in id order; {', '.join(refused)} "
            "can't be used with it.",
        )
    conditions = _filter_conditions(
        action=action,
        target_type=target_type,
        target=target,
        user_id=user_id,
        since=since,
        until=until,
    )
    filters = _view_filters(
        action=action,
        target_type=target_type,
        target=target,
        user_id=user_id,
        since=since,
        until=until,
    )
    exporter_id = user.id
    exported_by = user.username
    _take_export_slot(exporter_id)
    try:
        exported_at = utcnow()
        max_id = session.exec(select(func.max(AuditLog.id))).one() or 0
        if _period_only(filters):
            conditions = _period_id_range(session, conditions, max_id)
        count_query = select(func.count()).select_from(AuditLog).where(AuditLog.id <= max_id)
        for condition in conditions:
            count_query = count_query.where(condition)
        rows = session.exec(count_query).one()
        head = session.exec(
            select(AuditLog.id, AuditLog.row_hash)
            .where(AuditLog.row_hash.is_not(None), AuditLog.id <= max_id)
            .order_by(AuditLog.id.desc())
            .limit(1)
        ).first()
        state = session.exec(select(AuditChainState)).first()
        anchor = (
            (state.anchor_row_id, state.anchor_hash)
            if state is not None
            and (state.anchor_row_id is not None or state.anchor_hash is not None)
            else None
        )
        # Small: only the rows a super admin recorded as pre-0.5.2 race
        # breaks; the summary lists those among the entries it holds.
        recorded_breaks = _recorded_known_breaks(session) if format == "jsonl" else ({}, {})
        record_audit_event(
            session,
            user_id=exporter_id,
            action="audit.export",
            target_type="audit_log",
            metadata={"format": format, "filters": filters, "rows": rows},
        )
        session.commit()
        stream = _export_stream(
            user_id=exporter_id,
            export_format=format,
            bind=session.get_bind(),
            conditions=conditions,
            max_id=max_id,
            summary={
                "exported_at": exported_at,
                "exported_by": exported_by,
                "filters": filters,
                "chain_head": (head[0], head[1]) if head is not None else None,
                "anchor": anchor,
            },
            recorded_breaks=recorded_breaks,
        )
        # Started here: from now on its own `finally` releases the slot.
        next(stream)
    except BaseException:
        _release_export_slot(exporter_id)
        raise
    end_transaction(session)
    name = f"perchtail-audit-{exported_at.strftime('%Y%m%dT%H%M%SZ')}.{format}"
    return StreamingResponse(
        _until_disconnected(request, stream),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/filters", response_model=AuditLogFilterOptions)
def get_audit_log_filters(
    user: User = Depends(require_view),
    session: Session = Depends(get_session),
):
    actions = session.exec(select(AuditLog.action).distinct().order_by(AuditLog.action)).all()
    target_types = session.exec(
        select(AuditLog.target_type)
        .where(AuditLog.target_type.is_not(None))
        .distinct()
        .order_by(AuditLog.target_type)
    ).all()
    return AuditLogFilterOptions(
        actions=actions,
        target_types=target_types,
        targets={
            kind: _target_options(session, kind)
            for kind in target_types
            if kind in NAMED_TARGET_TYPES
        },
    )


def _target_options(session: Session, kind: str) -> list[AuditTargetOption]:
    """The targets of one type in the log, newest first, named as they are
    now or, when gone, as they were last recorded."""
    latest = (
        select(AuditLog.target_id, func.max(AuditLog.id).label("last_id"))
        .where(AuditLog.target_type == kind, AuditLog.target_id.is_not(None))
        .group_by(AuditLog.target_id)
        .order_by(func.max(AuditLog.id).desc())
        .limit(MAX_TARGET_OPTIONS)
    )
    rows = session.exec(latest).all()
    if not rows:
        return []
    last_rows = {
        row.id: row
        for row in session.exec(
            select(AuditLog).where(AuditLog.id.in_([last_id for _target, last_id in rows]))
        ).all()
    }
    kept = prefetch_targets(session, [(kind, target_id) for target_id, _ in rows])  # noqa: F841
    options = []
    for target_id, last_id in rows:
        name = describe_target(session, kind, target_id).get("target_name")
        if name is None:
            recorded = (last_rows[last_id].event_metadata or {}).get("target_name")
            name = recorded if isinstance(recorded, str) else None
        options.append(AuditTargetOption(id=target_id, name=name or f"#{target_id}"))
    return options


class AuditIntegrityStatus(BaseModel):
    # "unknown" until the first check ever runs -- see AuditChainState's
    # docstring in app/auth/models.py.
    # "race_breaks": the only breaks match the pre-0.5.2 race and can be
    # recorded as known (see app/audit_integrity.py).
    status: str
    last_checked_at: datetime | None
    broken_row_id: int | None
    race_break_count: int = 0
    known_break_count: int = 0
    known_breaks_recorded_at: datetime | None = None

    @field_serializer("last_checked_at", "known_breaks_recorded_at")
    def _utc(self, value: datetime | None) -> str | None:
        return utc_iso(value) if value is not None else None


def _read_integrity_status(session: Session) -> AuditIntegrityStatus:
    state = session.exec(select(AuditChainState)).first()
    if state is None:
        return AuditIntegrityStatus(status="unknown", last_checked_at=None, broken_row_id=None)
    return AuditIntegrityStatus(
        status=state.status,
        last_checked_at=state.last_checked_at,
        broken_row_id=state.broken_row_id,
        race_break_count=state.race_break_count,
        known_break_count=state.known_break_count,
        known_breaks_recorded_at=state.known_breaks_recorded_at,
    )


@router.get("/integrity", response_model=AuditIntegrityStatus)
def get_audit_integrity_status(
    user: User = Depends(require_view),
    session: Session = Depends(get_session),
):
    """Read-only: the result of the most recent verify_chain() pass,
    whether that ran on its own schedule (app/audit_integrity.py,
    Settings.audit_integrity_check_interval_days) or via the manual
    POST below. Backs the Audit Log page's integrity banner."""
    return _read_integrity_status(session)


# A safety valve for load, not a design goal -- same spirit as MAX_LIMIT
# above: a full verify_chain() pass is an O(n) HMAC recompute over every
# surviving AuditLog row, and this endpoint's gate (view_audit_log) is a
# read-level capability, not a manage-level one, so a low-trust viewer
# role could otherwise script rapid repeated calls into real CPU cost on
# an install with a large, long-retained log. A trivial re-check within
# this window just returns the already-current status instead of
# recomputing it.
_MANUAL_VERIFY_COOLDOWN_SECONDS = 30

# Guards the check-then-act cooldown below across the whole process, not
# just within one request -- without it, two concurrent POSTs can both
# read the same stale last_checked_at, both pass the cooldown check, and
# both run a full verify_chain() pass at once, defeating the point of the
# cooldown for exactly the burst-of-requests case it exists for.
_manual_verify_lock = threading.Lock()


@router.post("/integrity/verify", response_model=AuditIntegrityStatus)
def run_audit_integrity_verification(
    user: User = Depends(require_view),
    session: Session = Depends(get_session),
):
    """Runs the same check the scheduled job does, on demand -- with a
    default check interval as long as a year (deliberately decoupled from
    retention, see Settings.audit_integrity_check_interval_days), an admin
    who wants to confirm the chain is intact right now shouldn't have to
    wait for the next scheduled pass. Gated by view_audit_log, not a
    manage-level capability: this only recomputes and stores a status,
    never alters AuditLog content itself."""
    with _manual_verify_lock:
        state = session.exec(select(AuditChainState)).first()
        if state is not None and state.last_checked_at is not None:
            since_last_check = utcnow() - state.last_checked_at
            if since_last_check < timedelta(seconds=_MANUAL_VERIFY_COOLDOWN_SECONDS):
                return _read_integrity_status(session)

        # As the scheduled check does: audited when it fails, and the
        # `audit.chain_broken` system event opened or closed.
        verify_and_report(audit_chain_key(), session, user_id=user.id, engine=session.get_bind())
        return _read_integrity_status(session)


@router.post("/integrity/known-breaks", response_model=AuditIntegrityStatus)
def record_audit_known_breaks(
    user: User = Depends(require_super_admin),
    session: Session = Depends(get_session),
):
    """Records the breaks that match the pre-0.5.2 race as known, so
    verification accepts exactly those rows from then on. Super admins
    only: unlike "Verify now", this changes what verification accepts.
    Only breaks that match the race signature can be recorded; anything
    else stays reported as tampering."""
    with _manual_verify_lock:
        try:
            record_known_breaks(audit_chain_key(), session, user.id)
        except NoRaceBreaksError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="No breaks match the pre-0.5.2 race, so there is nothing to record.",
            ) from None
        session.commit()
        return _read_integrity_status(session)
