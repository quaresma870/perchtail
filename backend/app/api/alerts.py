import threading
import time

import re2
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator, model_validator
from sqlmodel import Session, func, select

from app import system_settings
from app.alerts import compile_query, folder_subtree, forget_alert, scope_source_ids
from app.api.auth import get_current_active_user
from app.api.routing import ReleasingRoute
from app.api.text_fields import SingleLineText
from app.audit import record_audit_event
from app.auth.models import Capability, GlobalCapability, User
from app.auth.rbac import concealed, not_found, require_global_capability, visible_source_ids
from app.db import get_session
from app.logging_config import get_logger
from app.models import (
    Alert,
    AlertChannel,
    ChannelKind,
    Customer,
    Folder,
    NotificationChannel,
    Source,
)
from app.notifications.channels import (
    MAX_CHANNELS_PER_ALERT,
    TOO_MANY_CHANNELS,
    alert_channels,
    channel_url,
    check_webhook_url,
    has_room_for_another_channel,
    masked_url,
    new_channel,
    recipient_ids,
    set_channel_url,
    url_host,
    url_is_insecure,
)
from app.notifications.send import SEND_FAILED, SKIPPED, send, take_test_call
from app.password_reset_limits import SlidingWindow
from app.timeutils import utcnow

logger = get_logger(__name__)

require_manage_alerts = require_global_capability(
    GlobalCapability.manage_alerts, get_current_active_user
)

router = APIRouter(prefix="/alerts", tags=["alerts"], route_class=ReleasingRoute)

_SCOPE_FIELDS = ("source_id", "folder_id", "customer_id")

# The most alerts one account can own: each one is evaluated on every pass,
# against every file of its scope.
MAX_ALERTS_PER_OWNER = 100


class AlertChannelPublic(BaseModel):
    id: int
    name: str
    kind: str
    enabled: bool
    # A webhook's URL is never returned: only its scheme, host and port.
    url_masked: str | None
    # A plain http:// URL saved before https:// was required: it still
    # works, and the list says it isn't encrypted.
    insecure: bool

    @classmethod
    def from_model(cls, channel: NotificationChannel) -> "AlertChannelPublic":
        url = (channel_url(channel) or None) if channel.kind != ChannelKind.email.value else None
        return cls(
            id=channel.id,
            name=channel.name,
            kind=channel.kind,
            enabled=channel.enabled,
            url_masked=masked_url(url) if url is not None else None,
            insecure=url_is_insecure(url) if url is not None else False,
        )


class AlertPublic(BaseModel):
    id: int
    name: str
    query: str
    regex: bool
    source_id: int | None
    folder_id: int | None
    customer_id: int | None
    file_glob: str
    # Where its matches go (app/notifications/).
    channels: list[AlertChannelPublic]
    enabled: bool
    last_checked_at: str | None
    last_fired_at: str | None
    failed_deliveries: int
    last_error: str | None

    @classmethod
    def from_model(cls, session: Session, alert: Alert) -> "AlertPublic":
        return cls(
            id=alert.id,
            name=alert.name,
            query=alert.query,
            regex=alert.regex,
            source_id=alert.source_id,
            folder_id=alert.folder_id,
            customer_id=alert.customer_id,
            file_glob=alert.file_glob,
            channels=[AlertChannelPublic.from_model(c) for c in alert_channels(session, alert.id)],
            enabled=alert.enabled,
            last_checked_at=alert.last_checked_at.isoformat() if alert.last_checked_at else None,
            last_fired_at=alert.last_fired_at.isoformat() if alert.last_fired_at else None,
            failed_deliveries=alert.failed_deliveries,
            last_error=alert.last_error,
        )


def _check_webhook_url(v: str) -> str:
    return check_webhook_url(v)


def _check_channel_ids(v: list[int] | None) -> list[int] | None:
    if v is None:
        return v
    if len(set(v)) != len(v):
        raise ValueError("channel_ids must not repeat a channel")
    if not 1 <= len(v) <= MAX_CHANNELS_PER_ALERT:
        raise ValueError(f"an alert notifies 1 to {MAX_CHANNELS_PER_ALERT} channels")
    return v


def _check_scope(values: dict) -> None:
    if sum(1 for key in _SCOPE_FIELDS if values.get(key) is not None) > 1:
        raise ValueError("an alert is scoped to one source, folder or customer at most")


class AlertCreate(BaseModel):
    name: SingleLineText
    query: str
    regex: bool = False
    source_id: int | None = None
    folder_id: int | None = None
    customer_id: int | None = None
    file_glob: str = "**/*.log"
    # The channels to notify, the owner's own; or `webhook_url`, which
    # makes a new webhook channel for this alert.
    channel_ids: list[int] | None = None
    webhook_url: str | None = None
    enabled: bool = True

    @field_validator("webhook_url")
    @classmethod
    def _webhook_url_is_http(cls, v: str | None) -> str | None:
        return v if v is None else _check_webhook_url(v)

    @field_validator("channel_ids")
    @classmethod
    def _channels(cls, v: list[int] | None) -> list[int] | None:
        return _check_channel_ids(v)

    @model_validator(mode="after")
    def _one_scope(self) -> "AlertCreate":
        _check_scope(self.model_dump())
        if (self.channel_ids is None) == (self.webhook_url is None):
            raise ValueError("give either channel_ids or webhook_url")
        if not self.query.strip():
            raise ValueError("query must not be empty")
        if not self.file_glob.strip():
            raise ValueError("file_glob must not be empty")
        return self


class AlertUpdate(BaseModel):
    name: SingleLineText | None = None
    query: str | None = None
    regex: bool | None = None
    source_id: int | None = None
    folder_id: int | None = None
    customer_id: int | None = None
    file_glob: str | None = None
    channel_ids: list[int] | None = None
    # Replaces the URL of the alert's channel, when it has one webhook
    # channel and no other.
    webhook_url: str | None = None
    enabled: bool | None = None

    @field_validator("webhook_url")
    @classmethod
    def _webhook_url_is_http(cls, v: str | None) -> str | None:
        return v if v is None else _check_webhook_url(v)

    @field_validator("channel_ids")
    @classmethod
    def _channels(cls, v: list[int] | None) -> list[int] | None:
        return _check_channel_ids(v)

    @model_validator(mode="after")
    def _one_scope(self) -> "AlertUpdate":
        _check_scope(self.model_dump())
        return self


def _require_valid_query(query: str, regex: bool) -> None:
    try:
        compile_query(query, regex)
    except re2.error as exc:
        reason = exc.args[0] if exc.args else exc
        if isinstance(reason, bytes):
            reason = reason.decode("utf-8", errors="replace")
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid regex (alerts use RE2: no backreferences or lookaround): {reason}",
        ) from exc


def _require_scope_allowed(session: Session, user: User, alert: Alert) -> None:
    """An alert can only point at a source, folder or customer that exists
    and that the owner can reach -- checked again at every pass (see
    app.alerts), and up front here so nobody sets one up on something they
    have no business watching. One the owner can't watch is answered
    exactly like one that doesn't exist (and the refusal is audited), so
    the answer can't tell which ids exist."""
    visible = visible_source_ids(session, user, Capability.view)
    if alert.source_id is not None:
        source = session.get(Source, alert.source_id)
        if source is None:
            raise not_found("Source not found", user=user)
        if visible is not None and alert.source_id not in visible:
            raise concealed(
                "Source not found", reason=f"missing_capability:{Capability.view}", user=user
            )
        if source.is_system:
            # Passes never read PerchTail's own logs (see app.alerts). Only
            # a super admin gets here.
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Alerts can't watch PerchTail's own logs",
            )
    for key, model, label in (
        ("folder_id", Folder, "Folder"),
        ("customer_id", Customer, "Customer"),
    ):
        scope_id = getattr(alert, key)
        if scope_id is None:
            continue
        if session.get(model, scope_id) is None:
            raise not_found(f"{label} not found", user=user)
        if visible is not None:
            # A folder covers its subfolders too, like the scope at each pass.
            in_scope = (
                Source.folder_id.in_(folder_subtree(session, scope_id))
                if key == "folder_id"
                else Source.customer_id == scope_id
            )
            reachable = session.exec(
                select(Source.id).where(in_scope, Source.id.in_(visible))
            ).first()
            if reachable is None:
                raise concealed(
                    f"{label} not found",
                    reason=f"missing_capability:{Capability.view}",
                    user=user,
                )


@router.get("", response_model=list[AlertPublic])
def list_alerts(
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    alerts = session.exec(select(Alert).where(Alert.user_id == user.id)).all()
    return [AlertPublic.from_model(session, a) for a in alerts]


def _require_room_for_another_alert(session: Session, user: User) -> None:
    """422 when the user already owns MAX_ALERTS_PER_OWNER alerts."""
    owned = session.exec(
        select(func.count()).select_from(Alert).where(Alert.user_id == user.id)
    ).one()
    if owned >= MAX_ALERTS_PER_OWNER:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"You already have {MAX_ALERTS_PER_OWNER} alerts, the most an account can "
                "have. Delete one before adding another."
            ),
        )


CHANNEL_NOT_FOUND = "Channel not found"


def _owned_channels(
    session: Session, user: User, channel_ids: list[int]
) -> list[NotificationChannel]:
    """The channels an alert of `user` may notify: theirs only. Someone
    else's answers like one that doesn't exist, and the attempt is
    audited."""
    channels = []
    for channel_id in channel_ids:
        channel = session.get(NotificationChannel, channel_id)
        if channel is None:
            raise not_found(CHANNEL_NOT_FOUND, user=user)
        if channel.user_id != user.id:
            raise concealed(CHANNEL_NOT_FOUND, reason="channel_not_owned", user=user)
        if channel.system:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="A system channel receives only system events, not an alert's",
            )
        channels.append(channel)
    return channels


def _link_channels(session: Session, alert: Alert, channels: list[NotificationChannel]) -> None:
    for link in session.exec(select(AlertChannel).where(AlertChannel.alert_id == alert.id)).all():
        session.delete(link)
    session.flush()
    for channel in channels:
        session.add(AlertChannel(alert_id=alert.id, channel_id=channel.id))


def _scope_metadata(alert: Alert) -> dict:
    return {key: getattr(alert, key) for key in _SCOPE_FIELDS if getattr(alert, key) is not None}


@router.post("", response_model=AlertPublic, status_code=status.HTTP_201_CREATED)
def create_alert(
    payload: AlertCreate,
    user: User = Depends(require_manage_alerts),
    session: Session = Depends(get_session),
):
    if refused := _alerts_disabled(session, user, "POST /alerts"):
        return refused
    _require_valid_query(payload.query, payload.regex)
    _require_room_for_another_alert(session, user)
    alert = Alert(
        user_id=user.id,
        created_at=utcnow(),
        **payload.model_dump(exclude={"webhook_url", "channel_ids"}),
    )
    _require_scope_allowed(session, user, alert)
    if payload.channel_ids is not None:
        channels = _owned_channels(session, user, payload.channel_ids)
    else:
        # A channel of its own counts toward the owner's channels like any.
        if not has_room_for_another_channel(session, user.id):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=TOO_MANY_CHANNELS
            )
        channels = [new_channel(session, user, f"{payload.name} webhook", payload.webhook_url)]
    session.add(alert)
    session.flush()
    _link_channels(session, alert, channels)
    record_audit_event(
        session,
        user_id=user.id,
        action="alert.create",
        target_type="alert",
        target_id=alert.id,
        metadata={
            "name": alert.name,
            **_scope_metadata(alert),
            "file_glob": alert.file_glob,
            "channel_ids": [c.id for c in channels],
            **(
                {"webhook_host": url_host(payload.webhook_url)}
                if payload.webhook_url is not None
                else {}
            ),
        },
    )
    session.commit()
    session.refresh(alert)
    return AlertPublic.from_model(session, alert)


ALERTS_DISABLED = "alerts_disabled"
ALERTS_DISABLED_MESSAGE = "Alerts are turned off."


def _alerts_disabled(session: Session, user: User, attempted: str) -> JSONResponse | None:
    """While the `alerts_enabled` system setting is off, alerts aren't
    created, changed or tested: the 409 `alerts_disabled` answer, audited as
    `access.denied` with that reason. None while alerts are on. Listing,
    reading and deleting go on, so alerts can still be cleaned up."""
    if system_settings.get_bool(session, "alerts_enabled"):
        return None
    record_audit_event(
        session,
        user_id=user.id,
        action="access.denied",
        target_type=None,
        target_id=None,
        metadata={"attempted": attempted, "reason": ALERTS_DISABLED},
    )
    session.commit()
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": ALERTS_DISABLED_MESSAGE, "error_code": ALERTS_DISABLED},
    )


ALERT_NOT_FOUND = "Alert not found"


def _get_owned_alert(session: Session, user: User, alert_id: int) -> Alert:
    """Only the owner reaches an alert, a super admin included: it holds the
    owner's webhook URL. Someone else's alert answers exactly like one that
    doesn't exist, and the attempt is audited (`concealed`,
    `alert_not_owned`)."""
    alert = session.get(Alert, alert_id)
    if alert is None:
        raise not_found(ALERT_NOT_FOUND, user=user)
    if alert.user_id != user.id:
        raise concealed(ALERT_NOT_FOUND, reason="alert_not_owned", user=user)
    return alert


@router.patch("/{alert_id}", response_model=AlertPublic)
def update_alert(
    alert_id: int,
    payload: AlertUpdate,
    user: User = Depends(require_manage_alerts),
    session: Session = Depends(get_session),
):
    if refused := _alerts_disabled(session, user, "PATCH /alerts/{alert_id}"):
        return refused
    alert = _get_owned_alert(session, user, alert_id)
    changed = payload.model_dump(exclude_unset=True)
    # Leaving the URL out, or sending null, keeps the one stored: the API
    # never returns it, so the web UI can't send it back unchanged.
    new_webhook_url = changed.pop("webhook_url", None)
    new_channel_ids = changed.pop("channel_ids", None)
    if new_channel_ids is not None:
        _link_channels(session, alert, _owned_channels(session, user, new_channel_ids))
        changed["channel_ids"] = new_channel_ids
    if new_webhook_url is not None:
        current = alert_channels(session, alert.id)
        if len(current) != 1 or current[0].kind != ChannelKind.webhook.value:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="webhook_url replaces the URL of an alert with one webhook channel only; "
                "change the channel itself",
            )
        set_channel_url(current[0], new_webhook_url)
        current[0].updated_at = utcnow()
        session.add(current[0])
        changed["webhook_url"] = "replaced"
    if any(key in changed for key in _SCOPE_FIELDS):
        # A new scope replaces the old one whole.
        for key in _SCOPE_FIELDS:
            setattr(alert, key, changed.pop(key, None))
        changed["scope"] = _scope_metadata(alert)
    for key, value in changed.items():
        if key not in ("scope", "webhook_url", "channel_ids"):
            setattr(alert, key, value)
    _require_valid_query(alert.query, alert.regex)
    _require_scope_allowed(session, user, alert)
    if not alert.query.strip() or not alert.file_glob.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="query and file_glob must not be empty",
        )
    session.add(alert)
    metadata: dict = {"fields": sorted(changed)}
    if "webhook_url" in changed:
        metadata["webhook_host"] = url_host(new_webhook_url)
    if "channel_ids" in changed:
        metadata["channel_ids"] = new_channel_ids
    record_audit_event(
        session,
        user_id=user.id,
        action="alert.update",
        target_type="alert",
        target_id=alert.id,
        metadata=metadata,
    )
    session.commit()
    session.refresh(alert)
    return AlertPublic.from_model(session, alert)


@router.delete("/{alert_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_alert(
    alert_id: int,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    alert = _get_owned_alert(session, user, alert_id)
    # Nothing of an alert may outlive it: its file positions and pending
    # deliveries go with it.
    forget_alert(session, alert.id)
    record_audit_event(
        session,
        user_id=user.id,
        action="alert.delete",
        target_type="alert",
        target_id=alert.id,
        metadata={"name": alert.name},
    )
    session.delete(alert)
    session.commit()


class ChannelTestResult(BaseModel):
    channel_id: int
    ok: bool
    error: str | None = None


# A channel the alert's test left out: it already had its tests for the
# hour (app/notifications/send.py, TEST_CALLS_PER_CHANNEL).
RATE_LIMITED = "rate_limited"


class AlertTestResult(BaseModel):
    ok: bool
    error: str | None = None
    channels: list[ChannelTestResult] = []


# Each test makes the server call out, so a user can send at most this many
# in TEST_WINDOW_SECONDS; over it, 429 with Retry-After. In memory and per
# process, like the other request limits.
TEST_CALLS_PER_USER = 5
TEST_WINDOW_SECONDS = 60.0
_test_calls = SlidingWindow(TEST_CALLS_PER_USER, TEST_WINDOW_SECONDS)
_test_calls_lock = threading.Lock()


def reset_test_limit_for_tests() -> None:
    with _test_calls_lock:
        _test_calls.events.clear()


def _require_test_allowed(user: User) -> None:
    with _test_calls_lock:
        wait = _test_calls.hit(str(user.id), time.monotonic())
    if wait is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many webhook tests; try again shortly",
            headers={"Retry-After": str(wait)},
        )


@router.post("/{alert_id}/test", response_model=AlertTestResult)
def test_alert_webhook(
    alert_id: int,
    user: User = Depends(require_manage_alerts),
    session: Session = Depends(get_session),
):
    """Sends one sample notification to each of the alert's enabled
    channels, in the same shape as a real one, so the owner can check the
    receivers without waiting for a matching line. Limited per user
    (TEST_CALLS_PER_USER)."""
    if refused := _alerts_disabled(session, user, "POST /alerts/{alert_id}/test"):
        return refused
    alert = _get_owned_alert(session, user, alert_id)
    _require_test_allowed(user)
    sample = {
        "alert_id": alert.id,
        "alert_name": alert.name,
        "query": alert.query,
        "regex": alert.regex,
        "matched_count": 1,
        "test": True,
        "hits": [
            {
                "source_id": alert.source_id,
                "source_name": "test",
                "file_path": "test.log",
                "offset": 0,
                "line": f'This is a test notification for alert "{alert.name}".',
            }
        ],
    }
    # An email recipient gets the test only when they see at least one
    # source the alert may read (app/notifications/send.py).
    scope = sorted(scope_source_ids(session, user, alert))
    results = []
    for channel in alert_channels(session, alert.id):
        if not channel.enabled:
            continue
        email = channel.kind == ChannelKind.email.value
        if channel.kind != ChannelKind.webhook.value and take_test_call(channel.id) is not None:
            # Over the channel's own test limit: this channel is left out.
            results.append(ChannelTestResult(channel_id=channel.id, ok=False, error=RATE_LIMITED))
            continue
        recipients = recipient_ids(channel) if email else [None]
        payload = {**sample, "scope_source_ids": scope} if email else sample
        errors = []
        for r in recipients:
            try:
                e = send(channel, payload, session=session, recipient_user_id=r)
            except Exception as exc:  # noqa: BLE001 - the test is always audited
                logger.warning(
                    "alert.test_send_failed", channel_id=channel.id, error_type=type(exc).__name__
                )
                e = SEND_FAILED
            if e not in (None, SKIPPED):
                errors.append(e)
        results.append(
            ChannelTestResult(channel_id=channel.id, ok=not errors, error="; ".join(errors) or None)
        )
    failed = [r for r in results if not r.ok]
    answer = AlertTestResult(
        ok=bool(results) and not failed,
        error=(
            "; ".join(f"channel {r.channel_id}: {r.error}" for r in failed) or None
            if results
            else "no enabled channel"
        ),
        channels=results,
    )
    record_audit_event(
        session,
        user_id=user.id,
        action="alert.test",
        target_type="alert",
        target_id=alert.id,
        metadata={
            "alert_id": alert.id,
            "channel_ids": [r.channel_id for r in results],
            "result": "ok" if answer.ok else "failed",
        },
    )
    session.commit()
    return answer
