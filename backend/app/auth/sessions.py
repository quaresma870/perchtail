import hashlib
import secrets
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from app.auth.models import AuthSession, User
from app.logging_config import get_logger
from app.timeutils import utcnow

logger = get_logger(__name__)


# last_seen_at only needs minute-level accuracy for the Sessions page and the
# idle timeout, so it isn't rewritten (a SQLite write on every authenticated
# request) more often than this: a session ends between session_idle_minutes
# and one minute more after its last use.
_LAST_SEEN_RESOLUTION = timedelta(minutes=1)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_lifetime_hours(session: Session) -> int:
    """How long a new session lasts, in hours: the session_lifetime_hours
    setting (Settings -> Sign-in security) once stored, SESSION_TTL_HOURS
    until then."""
    from app import system_settings

    return system_settings.get_session_lifetime(session)[0]


def create_session(
    session: Session, user: User, *, user_agent: str | None = None
) -> tuple[AuthSession, str]:
    """Returns the AuthSession row and the raw token — the raw value is only
    ever handed to the caller (for the cookie), never persisted."""
    token = secrets.token_urlsafe(32)
    ttl = timedelta(hours=session_lifetime_hours(session))
    auth_session = AuthSession(
        token_hash=hash_token(token),
        user_id=user.id,
        expires_at=utcnow() + ttl,
        user_agent=user_agent,
    )
    session.add(auth_session)
    session.commit()
    session.refresh(auth_session)
    return auth_session, token


def replace_session(session: Session, user: User, old_token: str | None) -> str:
    """Swaps the caller's session for a new one with a new token, the same
    expiry and user agent, and returns the raw token -- after a password
    change, so a token seen before it stops working. The new session ends
    when the one it replaces would have: a password change doesn't lengthen
    a session. Without a session to replace, it lasts the session lifetime.
    Doesn't commit: the caller commits it with the change that called for
    it."""
    user_agent = None
    created_at = utcnow()
    expires_at = None
    if old_token is not None:
        old = session.exec(
            select(AuthSession).where(AuthSession.token_hash == hash_token(old_token))
        ).first()
        if old is not None:
            user_agent = old.user_agent
            # Its sign-in time too, so shortening the lifetime later
            # (shorten_sessions) counts from the sign-in, not the change.
            created_at = old.created_at
            expires_at = old.expires_at
            session.delete(old)
    if expires_at is None:
        expires_at = created_at + timedelta(hours=session_lifetime_hours(session))
    token = secrets.token_urlsafe(32)
    session.add(
        AuthSession(
            token_hash=hash_token(token),
            user_id=user.id,
            created_at=created_at,
            expires_at=expires_at,
            user_agent=user_agent,
        )
    )
    return token


def shorten_sessions(session: Session, hours: int) -> int:
    """After the session lifetime is shortened to `hours`: every running
    session that would last longer than that from its sign-in now ends at
    created_at + hours. Returns how many changed. Doesn't commit: the caller
    commits it with the setting."""
    now = utcnow()
    limit = timedelta(hours=hours)
    rows = session.exec(select(AuthSession).where(AuthSession.expires_at > now)).all()
    shortened = 0
    for row in rows:
        ends = row.created_at + limit
        if row.expires_at > ends:
            row.expires_at = ends
            session.add(row)
            shortened += 1
    return shortened


def make_room_for_session(session: Session, user: User) -> bool:
    """Called at a sign-in (local or SSO), once the browser's previous
    session has ended and before the new one is created: whether the user
    may have one more session under session_max_per_user (0 = no limit).

    Counts the user's sessions that haven't expired; one unused for longer
    than session_idle_minutes is deleted here instead of counted. At the
    limit, with session_limit_action `end_oldest`, the sessions used longest
    ago (last use, or creation if never used) are deleted until there is
    room, recorded as one session.revoke (reason `session_limit`); with
    `refuse`, nothing is deleted but the idle ones and False is returned.
    Doesn't commit: the caller commits it with the sign-in."""
    from app import system_settings
    from app.audit import record_audit_event

    maximum = system_settings.get_int(session, "session_max_per_user")
    if maximum <= 0:
        return True
    rows = session.exec(
        select(AuthSession).where(AuthSession.user_id == user.id, AuthSession.expires_at > utcnow())
    ).all()
    live: list[AuthSession] = []
    for row in rows:
        if _idle_too_long(session, row):
            session.delete(row)
        else:
            live.append(row)
    if len(live) < maximum:
        return True
    if system_settings.get_choice(session, "session_limit_action") == "refuse":
        return False
    live.sort(key=lambda row: (row.last_seen_at or row.created_at, row.id or 0))
    ended = live[: len(live) - maximum + 1]
    for row in ended:
        session.delete(row)
    record_audit_event(
        session,
        user_id=user.id,
        action="session.revoke",
        target_type="user",
        target_id=user.id,
        metadata={"count": len(ended), "reason": "session_limit"},
    )
    return True


def get_user_by_token(session: Session, token: str, *, count_as_use: bool = True) -> User | None:
    """The user of a valid session, or None. With count_as_use=False (a
    request the web interface made on its own, X-PerchTail-Background) the
    session is checked the same way but its last use isn't moved, so it
    still ends after session_idle_minutes without the user."""
    auth_session = _unexpired_session(session, hash_token(token))
    if auth_session is None:
        return None

    if _idle_too_long(session, auth_session):
        # Unused for longer than session_idle_minutes (Settings -> Sign-in
        # security): it ends here, whatever its expiry. Every authenticated
        # request counts as use, a Tail poll included, except the ones the
        # web interface makes on its own (count_as_use=False).
        session.delete(auth_session)
        session.commit()
        return None

    user = active_user(session, auth_session.user_id)
    if user is None:
        return None

    if not count_as_use:
        return user
    now = utcnow()
    last_seen = auth_session.last_seen_at
    if last_seen is None or now - last_seen >= _LAST_SEEN_RESOLUTION:
        auth_session.last_seen_at = now
        session.add(auth_session)
        session.commit()
    return user


def get_user_of_running_session(session: Session, token_hash: str) -> User | None:
    """The user of the session a request still being answered came with, or
    None once that session is gone or past its expiry, or the user is no
    longer active. Only reads: the idle timeout isn't applied (an answer
    still being sent isn't an idle session) and the session's last use isn't
    moved. For a request that goes on after its own check
    (get_user_by_token), never for signing one in."""
    auth_session = _unexpired_session(session, token_hash)
    return None if auth_session is None else active_user(session, auth_session.user_id)


def use_running_session(session: Session, token_hash: str) -> bool:
    """Counts a request still being answered as use of its session, to the
    same resolution as get_user_by_token. False when the session is gone or
    past its expiry, also when it ends between being read and written. One
    already unused for longer than session_idle_minutes is left as it is:
    this never brings it back. Counting the use is secondary to the check the
    caller has made: a database that can't take the write now (busy) is
    logged and True is returned, leaving it for the next time. Commits, or
    rolls back. Call once get_user_of_running_session and the request's own
    checks have passed."""
    auth_session = _unexpired_session(session, token_hash)
    if auth_session is None:
        return False
    if _idle_too_long(session, auth_session):
        return True
    now = utcnow()
    last_seen = auth_session.last_seen_at
    if last_seen is not None and now - last_seen < _LAST_SEEN_RESOLUTION:
        return True
    # A plain UPDATE of the session as it is now: one another request has just
    # deleted or expired matches no row, which is an answer, not an error.
    try:
        written = session.exec(
            update(AuthSession)
            .where(AuthSession.token_hash == token_hash, AuthSession.expires_at >= now)
            .values(last_seen_at=now)
        )
        session.commit()
    except OperationalError as exc:
        session.rollback()
        logger.warning("session.use_not_recorded", error_type=type(exc.orig).__name__)
        return True
    return written.rowcount == 1


def active_user(session: Session, user_id: int) -> User | None:
    user = session.get(User, user_id)
    return user if user is not None and user.active else None


def _unexpired_session(session: Session, token_hash: str) -> AuthSession | None:
    auth_session = session.exec(
        select(AuthSession).where(AuthSession.token_hash == token_hash)
    ).first()
    if auth_session is None or auth_session.expires_at < utcnow():
        return None
    return auth_session


def _idle_too_long(session: Session, auth_session: AuthSession) -> bool:
    from app import system_settings

    minutes = system_settings.get_int(session, "session_idle_minutes")
    if minutes <= 0:
        return False
    last_use = auth_session.last_seen_at or auth_session.created_at
    return last_use is not None and utcnow() - last_use > timedelta(minutes=minutes)


def delete_session(session: Session, token: str) -> None:
    auth_session = session.exec(
        select(AuthSession).where(AuthSession.token_hash == hash_token(token))
    ).first()
    if auth_session is not None:
        session.delete(auth_session)
        session.commit()


def list_sessions_for_user(session: Session, user_id: int) -> list[AuthSession]:
    """Only ever the caller's own sessions -- see api/auth.py's
    GET /auth/sessions, which is self-service (no admin capability lets one
    user see or revoke another's), same scope as change-password."""
    return list(
        session.exec(
            select(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.expires_at > utcnow())
            .order_by(AuthSession.last_seen_at.desc().nulls_last(), AuthSession.created_at.desc())
        ).all()
    )


def revoke_session(session: Session, *, user_id: int, session_id: int) -> bool:
    """True if a session owned by user_id with this id was found and
    deleted; False if not (either it doesn't exist, already expired, or
    belongs to someone else -- the caller shouldn't be able to tell which,
    same 404-for-both reasoning as every other ownership-scoped lookup in
    this codebase, e.g. api/alerts.py's _get_owned_alert)."""
    auth_session = session.get(AuthSession, session_id)
    if auth_session is None or auth_session.user_id != user_id:
        return False
    session.delete(auth_session)
    session.commit()
    return True


def revoke_all_sessions(session: Session, user_id: int, *, except_token: str | None = None) -> int:
    """Signs a user out everywhere (optionally except the caller's own
    session) -- after a password change or an admin reset, a session opened
    with the old password must not stay valid. Doesn't commit."""
    keep = hash_token(except_token) if except_token else None
    rows = session.exec(select(AuthSession).where(AuthSession.user_id == user_id)).all()
    revoked = 0
    for row in rows:
        if row.token_hash != keep:
            session.delete(row)
            revoked += 1
    return revoked


def purge_expired_sessions(session: Session) -> int:
    """Deletes expired session rows -- get_user_by_token already refuses
    them, but nothing ever removed them, so the table only grew."""
    rows = session.exec(select(AuthSession).where(AuthSession.expires_at < utcnow())).all()
    for row in rows:
        session.delete(row)
    session.commit()
    return len(rows)


def run_session_purge_sweep() -> None:
    # Deferred: same reason as the other sweeps; password_reset imports this
    # module.
    from app.auth.password_reset import purge_expired_tokens
    from app.db import engine

    with Session(engine) as session:
        purged = purge_expired_sessions(session)
        # Password-reset links past their expiry go with the sessions.
        purged_links = purge_expired_tokens(session)
    if purged:
        logger.info("sessions.expired_purged", count=purged)
    if purged_links:
        logger.info("password_reset.expired_purged", count=purged_links)
