"""Notification channels: what each kind needs, checked when it is saved, and
kept encrypted.

A channel belongs to one user and is used by their alerts. Its
configuration is Fernet-encrypted at rest (app/crypto.py) and never returned
by the API: for a `webhook`, the URL, whose path or query often carries the
receiver's secret, of which the API shows only its scheme, host and port;
for an `email` channel, its recipients: PerchTail users, never free
addresses, each of whom gets only what they may see."""

import json
from urllib.parse import urlparse

from sqlmodel import Session, func, select

from app.audit import record_audit_event
from app.auth.models import GlobalCapability, User
from app.crypto import decrypt_secret, encrypt_secret
from app.models import AlertChannel, ChannelKind, NotificationChannel
from app.timeutils import utcnow
from app.webhook_safety import UnsafeWebhookURLError, assert_webhook_url_is_safe

# An alert notifies at least one channel and at most this many.
MAX_CHANNELS_PER_ALERT = 5
# The most channels one account can own.
MAX_CHANNELS_PER_OWNER = 100
MAX_NAME_CHARS = 120

KINDS = tuple(kind.value for kind in ChannelKind)


def channel_url(channel: NotificationChannel) -> str:
    """The channel's URL, decrypted (a `webhook`). Empty for a channel
    imported without one (app/config_transfer.py), which stays off until
    its owner gives it a URL."""
    return decrypt_secret(channel.config_encrypted)


TOO_MANY_CHANNELS = (
    f"You already have {MAX_CHANNELS_PER_OWNER} channels, the most an account can have."
)


def has_room_for_another_channel(session: Session, user_id: int) -> bool:
    """Whether the user owns fewer than MAX_CHANNELS_PER_OWNER channels."""
    owned = session.exec(
        select(func.count())
        .select_from(NotificationChannel)
        .where(NotificationChannel.user_id == user_id)
    ).one()
    return owned < MAX_CHANNELS_PER_OWNER


def set_channel_url(channel: NotificationChannel, url: str) -> None:
    channel.config_encrypted = encrypt_secret(url)


def check_webhook_url(url: str) -> str:
    """A webhook URL as it may be saved: https:// only (the calls carry
    matched log lines, and often a secret in the URL itself) and to a public
    address (app/webhook_safety.py). ValueError otherwise."""
    if not url.startswith("https://"):
        raise ValueError("webhook_url must be an https:// URL")
    try:
        assert_webhook_url_is_safe(url)
    except UnsafeWebhookURLError as exc:
        raise ValueError(str(exc)) from exc
    return url


SLACK_PREFIX = "https://hooks.slack.com/services/"


def check_slack_url(url: str) -> str:
    """A Slack Incoming Webhook URL: https://hooks.slack.com/services/…
    only, and to a public address like any webhook (ValueError otherwise).
    Checked again at each send."""
    if not url.startswith(SLACK_PREFIX) or len(url) <= len(SLACK_PREFIX):
        raise ValueError(f"a Slack channel's URL starts with {SLACK_PREFIX}")
    return check_webhook_url(url)


def check_channel_url(kind: str, url: str) -> str:
    """The URL a channel of `kind` may have."""
    return check_slack_url(url) if kind == ChannelKind.slack.value else check_webhook_url(url)


def masked_url(url: str) -> str:
    """What the API shows of a URL: its scheme, host and port, with the
    path and query left out (`https://hooks.example.com/…`)."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{host}{port}/…"


def url_is_insecure(url: str) -> bool:
    """Whether a webhook URL is plain http://. New and edited channels must
    use https://; an alert saved with http:// before that keeps sending
    until its channel is edited, with a warning."""
    return urlparse(url).scheme.lower() == "http"


def url_host(url: str) -> str | None:
    """Only the host goes into the audit log: the path or query string of a
    webhook URL often carries a secret token."""
    return urlparse(url).hostname


def alert_channels(session: Session, alert_id: int) -> list[NotificationChannel]:
    """An alert's channels, in the order they were added."""
    return list(
        session.exec(
            select(NotificationChannel)
            .join(AlertChannel, AlertChannel.channel_id == NotificationChannel.id)
            .where(AlertChannel.alert_id == alert_id)
            .order_by(NotificationChannel.id)
        ).all()
    )


def channel_alert_ids(session: Session, channel_id: int) -> list[int]:
    return sorted(
        session.exec(select(AlertChannel.alert_id).where(AlertChannel.channel_id == channel_id))
    )


def new_channel(
    session: Session,
    user: User,
    name: str,
    url: str | None = None,
    *,
    kind: str = ChannelKind.webhook.value,
    recipients: list[int] | None = None,
    include_names: bool = False,
    include_lines: bool = False,
    enabled: bool = True,
    imported_by: int | None = None,
    system: bool = False,
    system_addresses: list[str] | None = None,
) -> NotificationChannel:
    """A new channel of `user`, audited (the caller commits): a webhook with
    its URL (always sending names and lines), or an email channel with its
    recipients, checked by the caller. Also used when an alert is created
    with a webhook URL of its own, and by an import (`imported_by`, the
    super admin importing, audited as the one who created it). A `system`
    channel (a super admin's, for PerchTail's own events) never sends lines,
    and as email goes to `system_addresses` and never names a source."""
    now = utcnow()
    webhook = kind == ChannelKind.webhook.value
    uses_url = kind in (ChannelKind.webhook.value, ChannelKind.slack.value)
    if system:
        names = webhook or (kind == ChannelKind.slack.value and include_names)
        lines = False
    else:
        names = True if webhook else include_names
        lines = True if webhook else include_lines
    channel = NotificationChannel(
        user_id=user.id,
        name=name[:MAX_NAME_CHARS],
        kind=kind,
        enabled=enabled,
        system=system,
        include_names=names,
        include_lines=lines,
        config_encrypted="",
        created_at=now,
        updated_at=now,
    )
    if uses_url:
        set_channel_url(channel, url or "")
    elif system:
        set_addresses(channel, system_addresses or [])
    else:
        set_recipient_ids(channel, recipients or [])
    session.add(channel)
    session.flush()
    record_audit_event(
        session,
        user_id=user.id if imported_by is None else imported_by,
        action="notification_channel.create",
        target_type="notification_channel",
        target_id=channel.id,
        metadata={
            "channel_id": channel.id,
            "kind": channel.kind,
            "system": channel.system,
            "name": channel.name,
            **({} if imported_by is None else {"via": "import", "owner_id": user.id}),
            **(
                {"url_host": url_host(url or "")}
                if uses_url
                else (
                    {"address_count": len(system_addresses or [])}
                    if system
                    else {"recipient_ids": recipients or []}
                )
            ),
        },
    )
    return channel


def is_ready(channel: NotificationChannel) -> bool:
    """Whether the channel has somewhere to send: a URL, or at least one
    recipient. One imported without (app/config_transfer.py) is turned on
    only once its owner gives it one."""
    if channel.kind == ChannelKind.email.value:
        return bool(addresses(channel) if channel.system else recipient_ids(channel))
    return bool(channel_url(channel))


# --- system email channels ------------------------------------------------------

# The most addresses one system email channel has.
MAX_ADDRESSES = 20


def addresses(channel: NotificationChannel) -> list[str]:
    """A system email channel's addresses: free addresses a super admin
    typed (an operations list, say), never PerchTail users. Empty for any
    other channel."""
    if not channel.system or channel.kind != ChannelKind.email.value:
        return []
    try:
        value = json.loads(decrypt_secret(channel.config_encrypted))
    except ValueError:
        return []
    return [a for a in value if isinstance(a, str)] if isinstance(value, list) else []


def set_addresses(channel: NotificationChannel, values: list[str]) -> None:
    channel.config_encrypted = encrypt_secret(json.dumps(values))


def check_addresses(values: list[str]) -> list[str]:
    """The addresses a system email channel may have: 1 to MAX_ADDRESSES,
    each normalized as a profile's email (app/profile.py), without repeats,
    in the order given. ValueError otherwise."""
    from app.profile import ProfileError, normalize_email

    kept: list[str] = []
    for value in values:
        try:
            address = normalize_email(value)
        except ProfileError:
            raise ValueError("addresses must be valid email addresses") from None
        if address is None:
            raise ValueError("addresses must not be empty")
        if address not in kept:
            kept.append(address)
    if not kept:
        raise ValueError("a system email channel needs at least one address")
    if len(kept) > MAX_ADDRESSES:
        raise ValueError(f"a system email channel has at most {MAX_ADDRESSES} addresses")
    return kept


def mask_address(address: str) -> str:
    """What the API shows of an address: its first letter, `…@` and the
    domain (`o…@example.com`)."""
    local, _, domain = address.partition("@")
    return f"{local[:1]}…@{domain}"


# --- email channels -------------------------------------------------------------

# The most recipients one email channel has.
MAX_RECIPIENTS = 50


def recipient_ids(channel: NotificationChannel) -> list[int]:
    """An email channel's recipients, the ids of PerchTail users."""
    try:
        value = json.loads(decrypt_secret(channel.config_encrypted))
    except ValueError:
        return []
    return [i for i in value if isinstance(i, int)] if isinstance(value, list) else []


def set_recipient_ids(channel: NotificationChannel, ids: list[int]) -> None:
    channel.config_encrypted = encrypt_secret(json.dumps(sorted(set(ids))))


def may_choose_others(user: User) -> bool:
    """Whether `user` may make an email channel for other users: a super
    admin, or with `manage_users` (who sees every user); otherwise only
    themselves."""
    return user.role.is_super_admin or GlobalCapability.manage_users in (
        user.role.global_capabilities or []
    )


def eligible_recipients(session: Session, owner: User) -> list[User]:
    """Who `owner` may send an email channel to: active users with an email
    address, every one with `manage_users` (or as a super admin), else only
    the owner."""
    if not may_choose_others(owner):
        return [owner] if owner.active and owner.email else []
    return list(
        session.exec(
            select(User)
            .where(User.active.is_(True), User.email.is_not(None))
            .order_by(User.username)
        ).all()
    )


def check_recipients(
    session: Session, owner: User, ids: list[int], *, keep: list[int] | None = None
) -> list[int]:
    """The recipients `owner` may choose (ValueError otherwise). Those in
    `keep`, already on the channel, aren't checked again, so a channel whose
    recipient was deactivated or whose owner lost `manage_users` can still
    be edited, and that recipient taken off; each recipient is checked
    again at every send (app/notifications/send.py)."""
    if not ids:
        raise ValueError("an email channel needs at least one recipient")
    if len(set(ids)) > MAX_RECIPIENTS:
        raise ValueError(f"an email channel has at most {MAX_RECIPIENTS} recipients")
    allowed = {user.id for user in eligible_recipients(session, owner)}
    if set(ids) - set(keep or []) - allowed:
        raise ValueError(
            "recipients must be PerchTail users with an email address"
            + ("" if may_choose_others(owner) else ": without manage_users, only yourself")
        )
    return sorted(set(ids))
