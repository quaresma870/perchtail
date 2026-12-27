from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlmodel import Session

from app import request_context
from app.audit_hash_chain import chain_new_entry
from app.audit_labels import audit_labels
from app.auth.models import AuditLog, User
from app.crypto import audit_chain_key
from app.logging_config import get_logger

logger = get_logger(__name__)


def record_audit_event(
    session: Session,
    *,
    user_id: int | None,
    action: str,
    target_type: str | None = None,
    target_id: int | None = None,
    metadata: dict | None = None,
) -> AuditLog:
    """Every AuditLog write also emits a structured INFO log line, so ops can
    grep for an action without querying SQLite. Does not commit — callers include this in their own
    transaction alongside whatever triggered it. Also chained into the
    tamper-evidence hash chain (app/audit_hash_chain.py) before being
    added, same as every other AuditLog row.

    The target's name, and the names next to related ids, are added to the
    metadata as the event is written (see app/audit_labels.py), so
    the entry still says what it was about after a rename or a delete.
    Keys the caller sets win."""
    # Before chain_new_entry: the name lookups must run before it takes
    # SQLite's write lock, so they never lengthen the time it's held.
    labels = audit_labels(session, target_type, target_id, metadata)
    if labels:
        metadata = {**labels, **(metadata or {})}
    username = _username(session, user_id)
    # Where it came from (app/request_context.py): empty outside a request.
    context = request_context.current()
    entry = AuditLog(
        user_id=user_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        event_metadata=metadata,
        client_ip=context.client_ip if context else None,
        user_agent=context.user_agent if context else None,
        session_id=context.session_id if context else None,
    )
    chain_new_entry(audit_chain_key(), session, entry)
    session.add(entry)
    details = metadata or {}
    logger.info(
        action,
        user_id=user_id,
        username=username,
        target_type=target_type,
        target_id=target_id,
        client_ip=entry.client_ip,
        session_id=entry.session_id,
        _audit=ecs_audit_marker(action, details, user_agent=entry.user_agent),
    )
    return entry


def ecs_audit_marker(action: str, details: dict, *, user_agent: str | None = None) -> dict:
    """The `_audit` field of a log line that LOG_FORMAT=ecs makes an ECS
    event (app/ecs.py, which leaves the rest of the metadata out of the
    line); the json format drops it. Also given by app/auth_events.py to the
    lines of the failures it folds."""
    marker = {
        "action": action,
        "reason": _text(details.get("reason")),
        "result": _text(details.get("result")),
        "target_name": _text(details.get("target_name")),
        "user_agent": user_agent,
    }
    folded = details.get("similar_events_folded")
    if isinstance(folded, int) and not isinstance(folded, bool):
        marker["similar_events_folded"] = folded
    over = details.get("failures_over_limit")
    if isinstance(over, int) and not isinstance(over, bool):
        marker["failures_over_limit"] = over
    return marker


def _text(value) -> str | None:
    return value if isinstance(value, str) else None


def _username(session: Session, user_id: int | None) -> str | None:
    """The username of `user_id` for the log line: from the session's
    identity map when the User is already loaded, otherwise one primary-key
    query. Like the target's name (app/audit_labels.py), it runs without
    autoflush and never stops the audit write, except when no database
    connection came free."""
    if user_id is None:
        return None
    try:
        with session.no_autoflush:
            user = session.get(User, user_id)
            return user.username if user is not None else None
    except PoolTimeoutError:
        raise
    except Exception:  # noqa: BLE001 - see docstring
        logger.warning("audit.username_lookup_failed", user_id=user_id)
        return None
