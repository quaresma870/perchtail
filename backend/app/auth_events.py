"""Failed logins, lockouts and attempts while locked out, in the audit log
and the structured app log. Successful logins were already audited
(`user.login`); failures left no trace, which is the opposite of what an
incident responder needs to spot brute force, password spraying or a
deliberate lockout.

Never records the password or MFA code. Repeated identical failures (same
action, username, client address and reason) within AGGREGATE_SECONDS are
counted instead of written one row each, so a spray can't flood the audit
log and its hash chain; the next row written for that key carries how many
were folded into it. A client address is the one the limits count
(app.login_throttle.address_key: IPv6 by /64); the row keeps the full
address of the attempt that wrote it.

What a limit per client address refuses is counted per address whatever the
username or identifier sent: one row per AGGREGATE_SECONDS, naming the
attempt that wrote it.

The SSO callback answers anyone, so its failures also have a ceiling over
every address: at most SSO_CALLBACK_ROWS rows in AGGREGATE_SECONDS. Above
it an attempt only has its log line, and the next row written under the same
ceiling says how many (`failures_over_limit`). The failures that come after
the state was used have a ceiling of their own, so those anyone can cause
with one request never use it up. What /sso/login records has none."""

import threading
import time
from collections import deque
from dataclasses import dataclass, field

from sqlmodel import Session, select

from app.audit import ecs_audit_marker, record_audit_event
from app.auth.models import User
from app.logging_config import get_logger
from app.login_throttle import address_key

logger = get_logger(__name__)

AGGREGATE_SECONDS = 60.0

_lock = threading.Lock()
# key -> (monotonic time of the last row written, failures folded since)
_recent: dict[tuple, tuple[float, int]] = {}
# Stands where a key has the username, for what is folded per address: no
# username sent can equal it.
_BY_ADDRESS = object()

SSO_CALLBACK_ROWS = 20


@dataclass
class _Ceiling:
    # When each row under it was written, and what was over it since.
    rows: deque[float] = field(default_factory=deque)
    over: int = 0


# The SSO callback's ceilings: before the state is used, and after.
SSO_BEFORE_STATE = "before_state"
SSO_AFTER_STATE = "after_state"
_ceilings = {SSO_BEFORE_STATE: _Ceiling(), SSO_AFTER_STATE: _Ceiling()}


def _take_over(ceiling: _Ceiling) -> int:
    with _lock:
        over, ceiling.over = ceiling.over, 0
    return over


def _user_id(session: Session, username: str | None) -> int | None:
    if username is None:
        return None
    user = session.exec(select(User).where(User.username == username)).first()
    return user.id if user is not None else None


def _fold(key: tuple, *, ceiling: _Ceiling | None = None) -> int | None:
    """None when an identical event was written within AGGREGATE_SECONDS
    (this one is folded into the next row); otherwise how many were folded
    since the last row for this key, which the caller writes now. With
    `ceiling`, also None when the ceiling has no room for another row."""
    now = time.monotonic()
    with _lock:
        last = _recent.get(key)
        if last is not None and now - last[0] < AGGREGATE_SECONDS:
            _recent[key] = (last[0], last[1] + 1)
            return None
        if ceiling is not None:
            while ceiling.rows and now - ceiling.rows[0] >= AGGREGATE_SECONDS:
                ceiling.rows.popleft()
            if len(ceiling.rows) >= SSO_CALLBACK_ROWS:
                # The key isn't registered: its count stays for its next row.
                ceiling.over += 1
                return None
            ceiling.rows.append(now)
        folded = last[1] if last is not None else 0
        _recent[key] = (now, 0)
        if len(_recent) > 10_000:
            # Bounded: drop entries whose window has passed.
            for stale in [k for k, (t, _) in _recent.items() if now - t >= AGGREGATE_SECONDS]:
                del _recent[stale]
    return folded


def _record(
    session: Session,
    action: str,
    *,
    username: str | None,
    client_ip: str | None,
    reason: str,
    extra: dict | None = None,
    by_address: bool = False,
    ceiling: _Ceiling | None = None,
) -> None:
    """`by_address`: refused by a limit per address, so folded per address.
    `ceiling`: the one it counts against (see the module docstring)."""
    # An account lockout and an address lockout from the same failure are
    # two events, not one repeated.
    scope = (extra or {}).get("scope")
    address = address_key(client_ip)
    key: tuple = (action, username, address, f"{reason}:{scope}" if scope else reason)
    if by_address:
        key = (action, _BY_ADDRESS, address, reason)
    folded = _fold(key, ceiling=ceiling)
    if folded is None:
        logger.warning(
            action,
            username=username,
            client_ip=client_ip,
            reason=reason,
            aggregated=True,
            _audit=ecs_audit_marker(action, {"reason": reason}),
        )
        return

    metadata = {"client_ip": client_ip, "reason": reason, **(extra or {})}
    if username is not None:
        metadata = {"username": username, **metadata}
    if folded:
        metadata["similar_events_folded"] = folded
    if ceiling is not None and (over := _take_over(ceiling)):
        metadata["failures_over_limit"] = over
    record_audit_event(
        session,
        user_id=_user_id(session, username),
        action=action,
        target_type="user",
        metadata=metadata,
    )
    session.commit()


def login_failed(session: Session, *, username: str, client_ip: str | None, reason: str) -> None:
    _record(session, "user.login_failed", username=username, client_ip=client_ip, reason=reason)


def locked_out(
    session: Session,
    *,
    username: str,
    client_ip: str | None,
    lock_seconds: float,
    scope: str = "account",
) -> None:
    """`scope` says what was locked (app/login_throttle.py): `account` (the
    username, from every address), `account_and_address` (an emergency
    account, from this address only) or `address` (every username from this
    address)."""
    _record(
        session,
        "user.locked_out",
        username=username,
        client_ip=client_ip,
        reason="too_many_failures",
        extra={"lock_seconds": round(lock_seconds), "scope": scope},
    )


def login_throttled(
    session: Session, *, username: str, client_ip: str | None, by_address: bool
) -> None:
    """An attempt while locked out. `by_address`: the address is locked
    (whether or not the username is too), so every attempt from it counts
    into one row, with `scope` `address`."""
    _record(
        session,
        "user.login_throttled",
        username=username,
        client_ip=client_ip,
        reason="locked",
        extra={"scope": "address"} if by_address else None,
        by_address=by_address,
    )


def sso_login_failed(
    session: Session,
    *,
    client_ip: str | None,
    reason: str,
    error: str | None = None,
    ceiling: str | None = None,
) -> None:
    """A sign-in through the identity provider that didn't end in a session.
    The callback is reachable without signing in, so it's folded like the
    failures above. `error` is the provider's own error code or the kind of
    failure, never a token or a claim. `ceiling`: SSO_BEFORE_STATE or
    SSO_AFTER_STATE for the callback's failures."""
    extra = {"error": error[:100]} if error else None
    _record(
        session,
        "user.sso_login_failed",
        username=None,
        client_ip=client_ip,
        reason=reason,
        extra=extra,
        ceiling=None if ceiling is None else _ceilings[ceiling],
    )


def _record_password_reset(
    session: Session,
    action: str,
    *,
    user_id: int | None,
    client_ip: str | None,
    fields: dict,
    aggregate: bool,
    by_address: bool = False,
) -> None:
    """Password recovery (app/auth/password_reset.py): reachable
    without signing in, so everything but a link actually sent or used is
    folded like failed logins. `fields` never holds a token, a link or a
    password. `by_address`: refused by a limit per address, so folded per
    address, whatever the identifier."""
    folded = 0
    if aggregate:
        address = address_key(client_ip)
        key: tuple = (action, user_id, address, *sorted((k, str(v)) for k, v in fields.items()))
        if by_address:
            key = (action, _BY_ADDRESS, address)
        folded = _fold(key)
        if folded is None:
            logger.warning(
                action,
                user_id=user_id,
                client_ip=client_ip,
                aggregated=True,
                _audit=ecs_audit_marker(action, fields),
                **fields,
            )
            return
    metadata = {"client_ip": client_ip, **fields}
    if folded:
        metadata["similar_events_folded"] = folded
    record_audit_event(
        session,
        user_id=user_id,
        action=action,
        target_type="user",
        target_id=user_id,
        metadata=metadata,
    )
    session.commit()


def password_reset_requested(
    session: Session,
    *,
    client_ip: str | None,
    result: str,
    user: User | None = None,
    identifier: str | None = None,
    reason: str | None = None,
    by_address: bool = False,
) -> None:
    """A request for a reset link: `result` is `sent`, `no_match`,
    `not_eligible` (with the `reason`), `rate_limited` or `send_failed`.
    With no matching account, the submitted `identifier` is recorded, as a
    failed login records the submitted username. `by_address`: refused by
    the limit per address, recorded with `scope` `address`."""
    fields: dict = {"result": result}
    if by_address:
        fields["scope"] = "address"
    if user is not None:
        fields["username"] = user.username
    elif identifier is not None:
        fields["identifier"] = identifier
    if reason is not None:
        fields["reason"] = reason
    _record_password_reset(
        session,
        "user.password_reset_requested",
        user_id=user.id if user is not None else None,
        client_ip=client_ip,
        fields=fields,
        aggregate=result != "sent",
        by_address=by_address,
    )


def password_reset_failed(
    session: Session,
    *,
    client_ip: str | None,
    reason: str,
    user: User | None = None,
) -> None:
    """A reset link that couldn't be used: `reason` is `invalid_token`,
    `expired`, `superseded`, `not_eligible`, `policy` or `rate_limited`."""
    fields: dict = {"reason": reason}
    if user is not None:
        fields["username"] = user.username
    _record_password_reset(
        session,
        "user.password_reset_failed",
        user_id=user.id if user is not None else None,
        client_ip=client_ip,
        fields=fields,
        aggregate=True,
    )


def reset_for_tests() -> None:
    with _lock:
        _recent.clear()
        for ceiling in _ceilings.values():
            ceiling.rows.clear()
            ceiling.over = 0
