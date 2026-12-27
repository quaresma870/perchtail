"""Notification channels (app/notifications/): where an alert's matches go.

- Whoever may alert (`manage_alerts`, or a super admin) creates channels of
  their own, for their own alerts, and reaches only those.
- A super admin also lists everyone's channels (`?all=true`) and can turn
  one off or delete it, audited, but never read its URL: the API returns
  only its scheme, host and port, to everyone.
- Deleting a channel that alerts use needs `?force=true`; it is then taken
  off those alerts, and an alert left with no channel is turned off, with
  the reason in its last error."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlmodel import Session, delete, func, select

from app.api.alerts import require_manage_alerts
from app.api.auth import get_current_active_user, require_super_admin
from app.api.routing import ReleasingRoute
from app.api.text_fields import has_line_break_or_control
from app.audit import record_audit_event
from app.auth.models import GlobalCapability, User
from app.auth.rbac import concealed, forbidden, not_found
from app.db import get_session
from app.models import (
    Alert,
    AlertChannel,
    ChannelKind,
    NotificationChannel,
    NotificationDelivery,
    NotificationSubscription,
)
from app.notifications import events as system_events
from app.notifications.channels import (
    MAX_ADDRESSES,
    MAX_NAME_CHARS,
    TOO_MANY_CHANNELS,
    addresses,
    channel_alert_ids,
    channel_url,
    check_addresses,
    check_channel_url,
    check_recipients,
    check_webhook_url,
    eligible_recipients,
    has_room_for_another_channel,
    is_ready,
    mask_address,
    masked_url,
    new_channel,
    recipient_ids,
    set_addresses,
    set_channel_url,
    set_recipient_ids,
    url_host,
    url_is_insecure,
)
from app.notifications.send import (
    SKIPPED,
    TEST_CALLS_PER_CHANNEL,  # noqa: F401 - the limit, for callers and tests
    reset_channel_tests_for_tests,
    send_test,
    take_test_call,
)
from app.timeutils import utcnow

router = APIRouter(prefix="/notifications", tags=["notifications"], route_class=ReleasingRoute)

CHANNEL_NOT_FOUND = "Channel not found"
NO_CHANNEL_LEFT = "Its only notification channel was deleted"


class RecipientPublic(BaseModel):
    id: int
    username: str
    display_name: str | None

    @classmethod
    def from_user(cls, user: User) -> "RecipientPublic":
        return cls(id=user.id, username=user.username, display_name=user.display_name)


class ChannelPublic(BaseModel):
    id: int
    user_id: int
    owner: str | None
    name: str
    kind: str
    enabled: bool
    system: bool
    # A webhook's URL is never returned: only its scheme, host and port.
    url_masked: str | None
    # A plain http:// URL saved before https:// was required.
    insecure: bool
    # An email channel's recipients, PerchTail users.
    recipients: list[RecipientPublic]
    # A system email channel's addresses: how many, and each masked (its
    # first letter, `…@` and the domain); never the full address.
    address_count: int = 0
    addresses_masked: list[str] = []
    include_names: bool
    include_lines: bool
    alert_ids: list[int]
    last_delivered_at: datetime | None
    last_error: str | None
    failed_deliveries: int

    @classmethod
    def from_model(cls, session: Session, channel: NotificationChannel) -> "ChannelPublic":
        email = channel.kind == ChannelKind.email.value
        # None too for a channel imported without its URL.
        url = None if email else (channel_url(channel) or None)
        owner = session.get(User, channel.user_id)
        recipients = [
            RecipientPublic.from_user(u)
            for u in (session.get(User, i) for i in (recipient_ids(channel) if email else []))
            if u is not None
        ]
        free = addresses(channel)
        return cls(
            address_count=len(free),
            addresses_masked=[mask_address(a) for a in free],
            id=channel.id,
            user_id=channel.user_id,
            owner=owner.username if owner is not None else None,
            name=channel.name,
            kind=channel.kind,
            enabled=channel.enabled,
            system=channel.system,
            url_masked=masked_url(url) if url is not None else None,
            insecure=url_is_insecure(url) if url is not None else False,
            recipients=recipients,
            include_names=channel.include_names,
            include_lines=channel.include_lines,
            alert_ids=channel_alert_ids(session, channel.id),
            last_delivered_at=channel.last_delivered_at,
            last_error=channel.last_error,
            failed_deliveries=channel.failed_deliveries,
        )


def _check_name(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("name must not be empty")
    if has_line_break_or_control(value):
        raise ValueError("must not contain control characters")
    if len(value) > MAX_NAME_CHARS:
        raise ValueError(f"name must be at most {MAX_NAME_CHARS} characters")
    return value


class ChannelCreate(BaseModel):
    name: str
    kind: str = ChannelKind.webhook.value
    # A webhook's URL; an email channel's recipients.
    url: str | None = None
    recipient_ids: list[int] | None = None
    # A system channel (super admins only): PerchTail's own events, never an
    # alert's; as email, to free addresses (1 to MAX_ADDRESSES).
    system: bool = False
    addresses: list[str] | None = Field(default=None, max_length=MAX_ADDRESSES * 5)
    # What leaves besides the alert's name and count (not for a webhook,
    # which always sends both).
    include_names: bool = False
    include_lines: bool = False
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _check_name(v)

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        if v not in (ChannelKind.webhook.value, ChannelKind.email.value, ChannelKind.slack.value):
            raise ValueError("kind must be webhook, email or slack")
        return v

    @model_validator(mode="after")
    def _what_it_needs(self) -> "ChannelCreate":
        if self.kind in (ChannelKind.webhook.value, ChannelKind.slack.value):
            if self.url is None:
                raise ValueError(f"a {self.kind} channel needs a url")
            self.url = check_channel_url(self.kind, self.url)
        if self.kind != ChannelKind.email.value or not self.system:
            if self.addresses is not None:
                raise ValueError("only a system email channel has addresses")
        if self.kind == ChannelKind.email.value and self.system:
            if self.url is not None or self.recipient_ids is not None or self.addresses is None:
                raise ValueError("a system email channel needs addresses, no url or recipient_ids")
            self.addresses = check_addresses(self.addresses)
        elif self.kind == ChannelKind.email.value and (
            self.url is not None or not self.recipient_ids
        ):
            raise ValueError("an email channel needs recipient_ids and no url")
        if self.system:
            _check_system_content(self.kind, self.include_names, self.include_lines)
        return self


def _check_system_content(kind: str, names: bool | None, lines: bool | None) -> None:
    """A system channel never sends lines, and a system email never names a
    source (its addresses are free ones)."""
    if lines:
        raise ValueError("a system channel never sends lines")
    if names and kind == ChannelKind.email.value:
        raise ValueError("a system email channel never sends source names")


class ChannelUpdate(BaseModel):
    name: str | None = None
    url: str | None = None
    recipient_ids: list[int] | None = None
    addresses: list[str] | None = Field(default=None, max_length=MAX_ADDRESSES * 5)
    # Never changes: refused (422) when given.
    system: bool | None = None
    include_names: bool | None = None
    include_lines: bool | None = None
    enabled: bool | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        return v if v is None else _check_name(v)

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        return v if v is None else check_webhook_url(v)

    @field_validator("addresses")
    @classmethod
    def _addresses(cls, v: list[str] | None) -> list[str] | None:
        return v if v is None else check_addresses(v)

    @field_validator("system")
    @classmethod
    def _system(cls, v: bool | None) -> bool | None:
        if v is not None:
            raise ValueError("whether a channel is a system channel never changes")
        return v


def _get_channel(
    session: Session, user: User, channel_id: int, *, admin_ok: bool
) -> NotificationChannel:
    """The owner's channel; with `admin_ok`, any channel for a super admin.
    Someone else's answers exactly like one that doesn't exist, and the
    attempt is audited."""
    channel = session.get(NotificationChannel, channel_id)
    if channel is None:
        raise not_found(CHANNEL_NOT_FOUND, user=user)
    if channel.user_id != user.id and not (admin_ok and user.role.is_super_admin):
        raise concealed(CHANNEL_NOT_FOUND, reason="channel_not_owned", user=user)
    return channel


@router.get("/channels", response_model=list[ChannelPublic])
def list_channels(
    all_owners: bool = Query(default=False, alias="all"),
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """The user's own channels; with `all=true`, a super admin's view of
    every channel."""
    query = select(NotificationChannel).order_by(NotificationChannel.id)
    if not (all_owners and user.role.is_super_admin):
        query = query.where(NotificationChannel.user_id == user.id)
    return [ChannelPublic.from_model(session, c) for c in session.exec(query).all()]


@router.post("/channels", response_model=ChannelPublic, status_code=status.HTTP_201_CREATED)
def create_channel(
    payload: ChannelCreate,
    user: User = Depends(require_manage_alerts),
    session: Session = Depends(get_session),
):
    if payload.system and not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin creates system channels", reason="system_channel", user=user
        )
    if not has_room_for_another_channel(session, user.id):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=TOO_MANY_CHANNELS
        )
    if payload.system:
        channel = new_channel(
            session,
            user,
            payload.name,
            payload.url,
            kind=payload.kind,
            include_names=payload.include_names,
            enabled=payload.enabled,
            system=True,
            system_addresses=payload.addresses,
        )
    elif payload.kind == ChannelKind.email.value:
        try:
            recipients = check_recipients(session, user, payload.recipient_ids or [])
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from None
        channel = new_channel(
            session,
            user,
            payload.name,
            kind=payload.kind,
            recipients=recipients,
            include_names=payload.include_names,
            include_lines=payload.include_lines,
            enabled=payload.enabled,
        )
    else:
        channel = new_channel(
            session,
            user,
            payload.name,
            payload.url,
            kind=payload.kind,
            include_names=payload.include_names,
            include_lines=payload.include_lines,
            enabled=payload.enabled,
        )
    _audit_content_enabled(
        session,
        user,
        channel,
        (
            [k for k in ("include_names", "include_lines") if getattr(channel, k)]
            if channel.kind != ChannelKind.webhook.value
            else []
        ),
    )
    session.commit()
    session.refresh(channel)
    return ChannelPublic.from_model(session, channel)


@router.patch("/channels/{channel_id}", response_model=ChannelPublic)
def update_channel(
    channel_id: int,
    payload: ChannelUpdate,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """The owner changes the name, the URL or whether it is on. A super
    admin can turn someone else's channel off, and nothing else (turning it
    on again is its owner's)."""
    channel = _get_channel(session, user, channel_id, admin_ok=True)
    changed = payload.model_dump(exclude_unset=True, exclude_none=True)
    if channel.user_id != user.id and (
        set(changed) - {"enabled"} or changed.get("enabled") is True
    ):
        raise forbidden(
            "Only the channel's owner can change it; you can turn it off or delete it",
            reason="channel_not_owned",
            user=user,
        )
    if (
        channel.user_id == user.id
        and not user.role.is_super_admin
        and GlobalCapability.manage_alerts not in user.role.global_capabilities
    ):
        # Changing a channel is an alerting matter, like creating one.
        raise forbidden(
            "Not permitted",
            reason=f"missing_global_capability:{GlobalCapability.manage_alerts}",
            user=user,
        )
    if (
        channel.system
        and not user.role.is_super_admin
        and (set(changed) - {"enabled"} or changed.get("enabled") is True)
    ):
        # An owner who is no longer a super admin can only turn it off or
        # delete it; nothing it holds is sent meanwhile.
        raise forbidden(
            "Only a super admin changes a system channel", reason="system_channel", user=user
        )
    metadata: dict = {"channel_id": channel.id, "kind": channel.kind, "system": channel.system}
    is_email = channel.kind == ChannelKind.email.value
    if channel.system:
        try:
            _check_system_content(
                channel.kind, changed.get("include_names"), changed.get("include_lines")
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from None
    if "addresses" in changed:
        if not (is_email and channel.system):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="only a system email channel has addresses",
            )
        new_addresses = changed.pop("addresses")
        set_addresses(channel, new_addresses)
        metadata["address_count"] = len(new_addresses)
    if "url" in changed:
        if is_email:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="an email channel has recipients, not a url",
            )
        try:
            new_url = check_channel_url(channel.kind, changed.pop("url"))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from None
        set_channel_url(channel, new_url)
        metadata["url"] = "changed"
        metadata["url_host"] = url_host(channel_url(channel))
    if "recipient_ids" in changed:
        if not is_email or channel.system:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "a system email channel has addresses, not recipients"
                    if channel.system
                    else "only an email channel has recipients"
                ),
            )
        try:
            ids = check_recipients(
                session, user, changed.pop("recipient_ids"), keep=recipient_ids(channel)
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from None
        set_recipient_ids(channel, ids)
        metadata["recipient_ids"] = ids
    turned_on = []
    for key in ("include_names", "include_lines"):
        if key in changed:
            if channel.kind == ChannelKind.webhook.value:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="a webhook channel always sends names and lines",
                )
            if changed[key] and not getattr(channel, key):
                turned_on.append(key)
    if changed.get("enabled") is True and not is_ready(channel):
        # Imported without its URL or recipients: it stays off until they
        # are given.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Give the channel its addresses before turning it on"
                if is_email and channel.system
                else (
                    "Choose the channel's recipients before turning it on"
                    if is_email
                    else "Set the channel's URL before turning it on"
                )
            ),
        )
    for key, value in changed.items():
        setattr(channel, key, value)
    metadata["fields"] = sorted(
        [
            *changed,
            *(["url"] if "url" in metadata else []),
            *(["recipient_ids"] if "recipient_ids" in metadata else []),
            *(["addresses"] if "address_count" in metadata else []),
        ]
    )
    if channel.user_id != user.id:
        metadata["owner_id"] = channel.user_id
    channel.updated_at = utcnow()
    session.add(channel)
    record_audit_event(
        session,
        user_id=user.id,
        action="notification_channel.update",
        target_type="notification_channel",
        target_id=channel.id,
        metadata=metadata,
    )
    _audit_content_enabled(session, user, channel, turned_on)
    session.commit()
    session.refresh(channel)
    return ChannelPublic.from_model(session, channel)


@router.delete("/channels/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_channel(
    channel_id: int,
    force: bool = False,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """Deletes a channel: its owner, or a super admin. One that alerts use
    needs `force=true` (409 `channel_in_use` otherwise, naming them)."""
    channel = _get_channel(session, user, channel_id, admin_ok=True)
    alert_ids = channel_alert_ids(session, channel.id)
    if alert_ids and not force:
        names = [a.name for a in (session.get(Alert, i) for i in alert_ids) if a is not None]
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": "Alerts use this channel: deleting it takes it off them.",
                "error_code": "channel_in_use",
                "alerts": names if channel.user_id == user.id else len(names),
            },
        )
    session.execute(
        delete(NotificationDelivery).where(NotificationDelivery.channel_id == channel.id)
    )
    session.execute(delete(AlertChannel).where(AlertChannel.channel_id == channel.id))
    session.execute(
        delete(NotificationSubscription).where(NotificationSubscription.channel_id == channel.id)
    )
    session.flush()
    turned_off = []
    for alert_id in alert_ids:
        left = session.exec(
            select(func.count()).select_from(AlertChannel).where(AlertChannel.alert_id == alert_id)
        ).one()
        alert = session.get(Alert, alert_id)
        if alert is not None and left == 0:
            alert.enabled = False
            alert.last_error = NO_CHANNEL_LEFT
            session.add(alert)
            turned_off.append(alert_id)
    record_audit_event(
        session,
        user_id=user.id,
        action="notification_channel.delete",
        target_type="notification_channel",
        target_id=channel.id,
        metadata={
            "channel_id": channel.id,
            "kind": channel.kind,
            "system": channel.system,
            "name": channel.name,
            "alert_ids": alert_ids,
            "alerts_turned_off": turned_off,
            **({"owner_id": channel.user_id} if channel.user_id != user.id else {}),
        },
    )
    session.delete(channel)
    session.commit()


# --- system events ------------------------------------------------------------------


class SubscriptionsPublic(BaseModel):
    channel_id: int
    events: list[str]


class SubscriptionsUpdate(BaseModel):
    # The whole list: it replaces the channel's subscriptions.
    events: list[str] = Field(max_length=len(system_events.EVENTS) * 4)

    @field_validator("events")
    @classmethod
    def _known(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - set(system_events.EVENTS))
        if unknown:
            raise ValueError(f"unknown events: {', '.join(unknown)}")
        return [event for event in system_events.EVENTS if event in v]


def _system_channel(session: Session, user: User, channel_id: int) -> NotificationChannel:
    """A system channel, any super admin's (the caller is one, who sees
    every channel anyway); any other channel is refused with 422."""
    channel = session.get(NotificationChannel, channel_id)
    if channel is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=CHANNEL_NOT_FOUND)
    if not channel.system:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only a system channel has subscriptions",
        )
    return channel


def _subscribed(session: Session, channel_id: int) -> list[str]:
    found = set(
        session.exec(
            select(NotificationSubscription.event).where(
                NotificationSubscription.channel_id == channel_id
            )
        ).all()
    )
    return [event for event in system_events.EVENTS if event in found]


@router.get("/channels/{channel_id}/subscriptions", response_model=SubscriptionsPublic)
def get_subscriptions(
    channel_id: int,
    user: User = Depends(require_super_admin),
    session: Session = Depends(get_session),
):
    """The system events a system channel is subscribed to. Super admins
    only, on any super admin's system channel."""
    channel = _system_channel(session, user, channel_id)
    return SubscriptionsPublic(channel_id=channel.id, events=_subscribed(session, channel.id))


@router.put("/channels/{channel_id}/subscriptions", response_model=SubscriptionsPublic)
def put_subscriptions(
    channel_id: int,
    payload: SubscriptionsUpdate,
    user: User = Depends(require_super_admin),
    session: Session = Depends(get_session),
):
    """Replaces a system channel's subscriptions with `events`. Each event
    added is audited as notification_subscription.create, each taken off as
    notification_subscription.delete."""
    channel = _system_channel(session, user, channel_id)
    before = set(_subscribed(session, channel.id))
    wanted = set(payload.events)
    owner = {"owner_id": channel.user_id} if channel.user_id != user.id else {}
    for event in system_events.EVENTS:
        if event in wanted and event not in before:
            session.add(NotificationSubscription(channel_id=channel.id, event=event))
            action = "notification_subscription.create"
        elif event in before and event not in wanted:
            session.execute(
                delete(NotificationSubscription).where(
                    NotificationSubscription.channel_id == channel.id,
                    NotificationSubscription.event == event,
                )
            )
            action = "notification_subscription.delete"
        else:
            continue
        record_audit_event(
            session,
            user_id=user.id,
            action=action,
            target_type="notification_channel",
            target_id=channel.id,
            metadata={"channel_id": channel.id, "event": event, **owner},
        )
    session.commit()
    return SubscriptionsPublic(channel_id=channel.id, events=_subscribed(session, channel.id))


class SystemEventPublic(BaseModel):
    event: str
    # How many subjects (sources, or the one global) have it open, and since
    # when the earliest of them.
    open_count: int
    open_since: datetime | None


@router.get("/system-events", response_model=list[SystemEventPublic])
def list_system_events(
    user: User = Depends(require_super_admin),
    session: Session = Depends(get_session),
):
    """The six system events, each with how many subjects have it open and
    since when. Super admins only; ids and counts, never names."""
    summary = system_events.open_summary(session)
    return [
        SystemEventPublic(event=event, open_count=count, open_since=since)
        for event, (count, since) in summary.items()
    ]


def _audit_content_enabled(
    session: Session, user: User, channel: NotificationChannel, which: list[str]
) -> None:
    """Names, paths or lines now leave for this channel: audited apart."""
    if not which:
        return
    record_audit_event(
        session,
        user_id=user.id,
        action="notification_channel.content_enabled",
        target_type="notification_channel",
        target_id=channel.id,
        metadata={"channel_id": channel.id, "kind": channel.kind, "enabled": sorted(which)},
    )


@router.get("/recipients", response_model=list[RecipientPublic])
def list_recipients(
    user: User = Depends(require_manage_alerts),
    session: Session = Depends(get_session),
):
    """Who the user may put on an email channel: PerchTail users with an
    email address, everyone with `manage_users`, otherwise only themselves."""
    return [RecipientPublic.from_user(u) for u in eligible_recipients(session, user)]


class NotificationSetup(BaseModel):
    # The system SMTP server is set up and on: without it an email channel
    # sends nothing (its deliveries fail with email_not_configured).
    email_configured: bool
    # Messages carry a link to PerchTail: not while PUBLIC_BASE_URL is left
    # at its default.
    links: bool


@router.get("/setup", response_model=NotificationSetup)
def notification_setup(
    user: User = Depends(require_manage_alerts),
    session: Session = Depends(get_session),
):
    """What Settings -> Notifications warns about: whether email can be
    sent, and whether messages can link to PerchTail. Two yes-or-no
    answers, never the settings themselves."""
    from app.email_delivery import get_smtp_settings
    from app.notifications.render import link

    smtp = get_smtp_settings(session)
    return NotificationSetup(
        email_configured=smtp is not None and smtp.enabled,
        links=link("/alerts") is not None,
    )


class ChannelTestRecipient(BaseModel):
    user_id: int | None
    ok: bool
    error: str | None = None


class ChannelTestResult(BaseModel):
    ok: bool
    error: str | None = None
    recipients: list[ChannelTestRecipient] = []


def reset_test_limit_for_tests() -> None:
    reset_channel_tests_for_tests()


@router.post("/channels/{channel_id}/test", response_model=ChannelTestResult)
def test_channel(
    channel_id: int,
    user: User = Depends(require_manage_alerts),
    session: Session = Depends(get_session),
):
    """Sends the channel a fixed test message, with no names and no lines,
    by the same path as a real one. Its owner only; at most
    TEST_CALLS_PER_CHANNEL an hour, an alert's tests to it included.
    Audited as notification_channel.test."""
    channel = _get_channel(session, user, channel_id, admin_ok=False)
    if channel.system and not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin tests a system channel", reason="system_channel", user=user
        )
    wait = take_test_call(channel.id)
    if wait is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many tests of this channel; try again later",
            headers={"Retry-After": str(wait)},
        )
    results = send_test(session, channel)
    failed = [error for _id, error in results if error not in (None, SKIPPED)]
    sent = [error for _id, error in results if error is None]
    ok = bool(sent) and not failed
    error = "; ".join(failed) or (None if sent else "no recipient could be sent to")
    metadata: dict = {
        "channel_id": channel.id,
        "kind": channel.kind,
        "result": "ok" if ok else "failed",
    }
    if channel.kind == ChannelKind.email.value and channel.system:
        metadata["address_count"] = len(results)
    elif channel.kind == ChannelKind.email.value:
        metadata["recipient_ids"] = [user_id for user_id, _ in results]
    record_audit_event(
        session,
        user_id=user.id,
        action="notification_channel.test",
        target_type="notification_channel",
        target_id=channel.id,
        metadata=metadata,
    )
    session.commit()
    return ChannelTestResult(
        ok=ok,
        error=error,
        recipients=[
            ChannelTestRecipient(user_id=user_id, ok=e is None, error=e) for user_id, e in results
        ],
    )
