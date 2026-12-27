"""PerchTail's own events, told to the super admins' system channels.

Six events (EVENTS), each followed per subject (`global`, or `source:<id>`)
in NotificationEventState: it opens, is announced once, reminded at its
interval while it lasts (REMINDERS), and announced as resolved when it
closes, unless it closes silently (a deleted or disabled source, a version
reached, scheduled backups turned off) or was never announced.

- `source.unreachable`, `agent.disconnected` and `update.available` are
  conditions the `notification_events` job (every minute) looks at.
- `backup.failed` and `audit.chain_broken` are raised and resolved where they
  happen (app/backup.py, app/audit_integrity.py) through raise_event and
  resolve_event, which never raise: a notification that fails never changes
  what their caller does.
- `security.weak_key` is decided once at startup (`at_startup`) and opened or
  closed by the job.

The state is followed whatever `system_notifications_enabled` says; messages
are queued (app/notifications/queue.py) only while it is on, one delivery per
enabled system channel subscribed to the event (per address for an email).
An opening counts as announced only once something was queued, so a channel
subscribed later gets it at the next pass. Turning it on clears
`last_notified_at` of what is open, so the next pass announces it. Logs
carry ids only: never a source name, an address, a URL or a reason that
could hold a path."""

import hashlib
import hmac
from datetime import datetime, timedelta

from sqlmodel import Session, select

from app import system_settings
from app.logging_config import get_logger
from app.models import NotificationEventState, Protocol, Source, UpdateCheckState
from app.notifications import queue
from app.notifications.render import event_link, event_text
from app.timeutils import utcnow

logger = get_logger(__name__)

SOURCE_UNREACHABLE = "source.unreachable"
AGENT_DISCONNECTED = "agent.disconnected"
BACKUP_FAILED = "backup.failed"
AUDIT_CHAIN_BROKEN = "audit.chain_broken"
UPDATE_AVAILABLE = "update.available"
WEAK_KEY = "security.weak_key"

EVENTS = (
    SOURCE_UNREACHABLE,
    AGENT_DISCONNECTED,
    BACKUP_FAILED,
    AUDIT_CHAIN_BROKEN,
    UPDATE_AVAILABLE,
    WEAK_KEY,
)
GLOBAL = "global"

# How long an open event waits before it is announced again; None: never.
REMINDERS: dict[str, timedelta | None] = {
    SOURCE_UNREACHABLE: timedelta(hours=24),
    AGENT_DISCONNECTED: timedelta(hours=24),
    BACKUP_FAILED: timedelta(hours=24),
    AUDIT_CHAIN_BROKEN: timedelta(days=7),
    UPDATE_AVAILABLE: None,
    WEAK_KEY: timedelta(days=30),
}
# Closed without a message, always.
SILENT_CLOSE = frozenset({UPDATE_AVAILABLE})

# An agent counts as disconnected once it has been for this long, from the
# latest of: when this process saw it go, this process's start, and when it
# was last seen.
AGENT_GRACE = timedelta(minutes=10)

_WEAK_KEY_CONSTANT = b"perchtail-weak-key-event"

# Decided at startup (at_startup); None until then.
_weak_key: bool | None = None
_started_at: datetime = utcnow()


def at_startup(weak_key: bool) -> None:
    """Called once by the lifespan: whether CREDENTIAL_ENCRYPTION_KEY is weak
    (app/key_strength.py), and when this process started."""
    global _weak_key, _started_at
    _weak_key = weak_key
    _started_at = utcnow()


def subject_for_source(source_id: int) -> str:
    return f"source:{source_id}"


def _iso(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value is not None else None


def enabled(session: Session) -> bool:
    return system_settings.get_bool(session, "system_notifications_enabled")


def _state(session: Session, event: str, subject: str) -> NotificationEventState | None:
    return session.exec(
        select(NotificationEventState).where(
            NotificationEventState.event == event, NotificationEventState.subject == subject
        )
    ).first()


def payload(state: NotificationEventState, kind: str, now: datetime) -> dict:
    """What a webhook gets (the other channels render from it): the event,
    whether it `opened`, is a `reminder` or `resolved`, its subject, since
    when, the title and summary (with the source's name: a webhook always
    gets it), a link and the event's data. Times in ISO 8601 UTC."""
    data = dict(state.data or {})
    since = _iso(state.first_at)
    title, summary = event_text(state.event, kind, data, since, with_names=True)
    return {
        "type": "system_event",
        "event": state.event,
        "state": kind,
        "subject": state.subject,
        "since": since,
        "occurred_at": _iso(now),
        "title": title,
        "summary": summary,
        "url": event_link(state.event, data),
        "data": data,
    }


def _announce(session: Session, state: NotificationEventState, kind: str, now: datetime) -> None:
    count = queue.queue_for_event(session, state.event, payload(state, kind, now))
    # Announced only once something was queued: a channel subscribed later
    # still gets the opening at the next pass.
    if kind != "resolved" and count:
        state.last_notified_at = now
    session.add(state)
    if not count:
        # Nothing subscribed: the next pass tries again, without a log line
        # every minute.
        return
    logger.info(
        "notification_event.queued",
        system_event=state.event,
        subject=state.subject,
        state=kind,
        deliveries=count,
    )


def announce_due(session: Session, state: NotificationEventState, now: datetime) -> None:
    """Queues what an open state is due (the caller commits): its opening
    when not announced yet, or a reminder once its interval has passed.
    Nothing while system notifications are off."""
    if not state.active or not enabled(session):
        return
    if state.last_notified_at is None:
        _announce(session, state, "opened", now)
        return
    every = REMINDERS.get(state.event)
    if every is not None and now - state.last_notified_at >= every:
        _announce(session, state, "reminder", now)


def open_event(
    session: Session,
    event: str,
    subject: str = GLOBAL,
    *,
    fingerprint: str | None = None,
    data: dict | None = None,
    since: datetime | None = None,
    now: datetime | None = None,
) -> NotificationEventState:
    """Opens the event for `subject`, or keeps it open (the caller commits).
    A different `fingerprint` is a new opening, announced again; `data`
    replaces what was kept."""
    now = now or utcnow()
    state = _state(session, event, subject)
    if state is None:
        state = NotificationEventState(
            event=event, subject=subject, active=True, first_at=since or now, data={}
        )
    elif not state.active or (fingerprint is not None and state.fingerprint != fingerprint):
        state.active = True
        state.first_at = since or now
        state.last_notified_at = None
        state.resolved_at = None
    state.fingerprint = fingerprint
    if data is not None:
        state.data = data
    session.add(state)
    session.flush()
    announce_due(session, state, now)
    return state


def close_event(
    session: Session,
    event: str,
    subject: str = GLOBAL,
    *,
    silent: bool = False,
    now: datetime | None = None,
) -> bool:
    """Closes the event for `subject` (the caller commits), announcing it
    resolved unless `silent`, the event always closes silently, its opening
    was never announced, or system notifications are off. True when it was
    open."""
    now = now or utcnow()
    state = _state(session, event, subject)
    if state is None or not state.active:
        return False
    announced = state.last_notified_at is not None
    state.active = False
    state.resolved_at = now
    session.add(state)
    if not silent and event not in SILENT_CLOSE and announced and enabled(session):
        _announce(session, state, "resolved", now)
    return True


def raise_event(event: str, subject: str = GLOBAL, *, engine=None, **kwargs) -> None:
    """open_event in a session of its own, committed. Never raises: an
    error is logged and the caller goes on."""
    try:
        with Session(_engine(engine)) as session:
            open_event(session, event, subject, **kwargs)
            session.commit()
    except Exception as exc:  # noqa: BLE001 - a notification never fails its caller
        logger.error(
            "notification_event.raise_failed", system_event=event, error_type=type(exc).__name__
        )


def resolve_event(event: str, subject: str = GLOBAL, *, engine=None, **kwargs) -> None:
    """close_event in a session of its own, committed. Never raises."""
    try:
        with Session(_engine(engine)) as session:
            close_event(session, event, subject, **kwargs)
            session.commit()
    except Exception as exc:  # noqa: BLE001 - a notification never fails its caller
        logger.error(
            "notification_event.resolve_failed", system_event=event, error_type=type(exc).__name__
        )


def _engine(engine):
    if engine is not None:
        return engine
    from app.db import engine as default_engine

    return default_engine


def short_reason(exc: BaseException) -> str:
    """A failed backup's reason as messages carry it: the error's first line
    when short and without a path, else only its kind."""
    text = str(exc).strip().splitlines()[0].strip() if str(exc).strip() else ""
    if not text or "/" in text or "\\" in text or len(text) > 200:
        return type(exc).__name__
    return text


def weak_key_fingerprint() -> str:
    """Tells one weak key from another without keeping the key or a hash of
    it: an HMAC of a constant, keyed with the audit chain's key (itself
    derived from the encryption key and the install's salt)."""
    from app.crypto import audit_chain_key

    return hmac.new(audit_chain_key(), _WEAK_KEY_CONSTANT, hashlib.sha256).hexdigest()


# --- the job --------------------------------------------------------------------


def _open_states(session: Session, event: str) -> list[NotificationEventState]:
    return list(
        session.exec(
            select(NotificationEventState).where(
                NotificationEventState.event == event, NotificationEventState.active.is_(True)
            )
        ).all()
    )


def _source_id(subject: str) -> int | None:
    prefix, _, value = subject.partition(":")
    return int(value) if prefix == "source" and value.isdigit() else None


def _source_data(source: Source) -> dict:
    return {"source_id": source.id, "source_name": source.name}


def evaluate_sources(session: Session, now: datetime) -> None:
    from app.source_status import FAILURES_BEFORE_BACKOFF

    for state in _open_states(session, SOURCE_UNREACHABLE):
        source_id = _source_id(state.subject)
        source = session.get(Source, source_id) if source_id is not None else None
        if source is None or not source.enabled or source.is_system:
            close_event(session, SOURCE_UNREACHABLE, state.subject, silent=True, now=now)
        elif source.check_failures == 0:
            close_event(session, SOURCE_UNREACHABLE, state.subject, now=now)
    failing = session.exec(
        select(Source).where(
            Source.enabled.is_(True),
            Source.is_system.is_(False),
            Source.check_failures >= FAILURES_BEFORE_BACKOFF,
        )
    ).all()
    for source in failing:
        open_event(
            session,
            SOURCE_UNREACHABLE,
            subject_for_source(source.id),
            data=_source_data(source),
            now=now,
        )


def evaluate_agents(session: Session, now: datetime) -> None:
    from app.agent_registry import get_agent_registry

    registry = get_agent_registry()
    for state in _open_states(session, AGENT_DISCONNECTED):
        source_id = _source_id(state.subject)
        source = session.get(Source, source_id) if source_id is not None else None
        if source is None or not source.enabled or source.protocol != Protocol.agent:
            close_event(session, AGENT_DISCONNECTED, state.subject, silent=True, now=now)
        elif registry.is_connected(source.id):
            close_event(session, AGENT_DISCONNECTED, state.subject, now=now)
    agents = session.exec(
        select(Source).where(
            Source.enabled.is_(True),
            Source.protocol == Protocol.agent,
            Source.agent_last_seen_at.is_not(None),
        )
    ).all()
    for source in agents:
        if registry.is_connected(source.id):
            continue
        seen = [_started_at, source.agent_last_seen_at, registry.disconnected_at(source.id)]
        since = max(t for t in seen if t is not None)
        if now - since <= AGENT_GRACE:
            continue
        # `since` counts only for a new opening: one already open keeps its own.
        open_event(
            session,
            AGENT_DISCONNECTED,
            subject_for_source(source.id),
            data=_source_data(source),
            since=since,
            now=now,
        )


def current_version() -> str:
    from app.version import APP_VERSION

    return APP_VERSION


def evaluate_update(session: Session, now: datetime) -> None:
    from app.versions import is_newer

    check = session.exec(select(UpdateCheckState)).first()
    latest = check.latest_version if check is not None else None
    current = current_version()
    if latest and is_newer(latest, current):
        open_event(
            session,
            UPDATE_AVAILABLE,
            fingerprint=latest,
            data={
                "version": latest,
                "current_version": current,
                "release_url": check.latest_url,
            },
            now=now,
        )
    else:
        close_event(session, UPDATE_AVAILABLE, silent=True, now=now)


def evaluate_weak_key(session: Session, now: datetime) -> None:
    if _weak_key is None:
        return
    if _weak_key:
        open_event(session, WEAK_KEY, fingerprint=weak_key_fingerprint(), data={}, now=now)
    else:
        close_event(session, WEAK_KEY, now=now)


def run_notification_events(engine=None, now: datetime | None = None) -> None:
    """The `notification_events` job (every minute; paused with the
    scheduler): looks at the sources, the agents, the version and the key,
    queues the reminders that are due and the openings not announced yet,
    then sends what is due. Each part on its own: one failing never stops
    the others."""
    now = now or utcnow()
    with Session(_engine(engine)) as session:
        for part in (evaluate_sources, evaluate_agents, evaluate_update, evaluate_weak_key):
            try:
                part(session, now)
                session.commit()
            except Exception:  # noqa: BLE001 - one part never stops the others
                logger.exception("notification_event.evaluate_failed", part=part.__name__)
                session.rollback()
        try:
            for state in session.exec(
                select(NotificationEventState).where(NotificationEventState.active.is_(True))
            ).all():
                announce_due(session, state, now)
            queue.flush_held_events(session)
            session.commit()
        except Exception:  # noqa: BLE001
            logger.exception("notification_event.announce_failed")
            session.rollback()
        queue.deliver_due_events(session)


def reannounce_open(session: Session) -> None:
    """System notifications turned on: what is open is announced again by
    the next pass (the caller commits)."""
    for state in session.exec(
        select(NotificationEventState).where(NotificationEventState.active.is_(True))
    ).all():
        state.last_notified_at = None
        session.add(state)


def open_summary(session: Session) -> dict[str, tuple[int, datetime | None]]:
    """Per event, how many subjects are open and since when (the earliest)."""
    summary: dict[str, tuple[int, datetime | None]] = {event: (0, None) for event in EVENTS}
    for state in session.exec(
        select(NotificationEventState).where(NotificationEventState.active.is_(True))
    ).all():
        if state.event not in summary:
            continue
        count, since = summary[state.event]
        summary[state.event] = (
            count + 1,
            state.first_at if since is None else min(since, state.first_at),
        )
    return summary
