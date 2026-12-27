"""The queue of notifications: one NotificationDelivery per channel, sent right
away, retried with backoff (1, 2, 4, 8 and then 15 minutes) while it fails
for up to RETRY_FOR, then dropped, counted on its channel and its alert,
and audited as `alert.delivery_failed`. Each delivery is sent and retried on
its own, so a channel that fails never holds back the others.

At each send, before anything goes out:

- a delivery whose channel or alert is gone or turned off, or whose owner
  may no longer alert, is dropped without being sent;
- one whose lines come from a source the owner no longer views is dropped
  and audited as `alert.delivery_dropped`;
- the lines are redacted again with the rules of the moment
  (app/alerts.py, `_payload_as_sent`); if that fails, nothing goes out."""

import threading
import time
from datetime import timedelta

from sqlmodel import Session, delete, func, select

from app.audit import record_audit_event
from app.auth.models import User
from app.crypto import decrypt_secret, encrypt_secret
from app.db import end_transaction
from app.logging_config import get_logger
from app.models import (
    Alert,
    ChannelKind,
    NotificationChannel,
    NotificationDelivery,
    NotificationSubscription,
)
from app.notifications.channels import addresses, alert_channels, recipient_ids
from app.notifications.render import HELD_TYPE
from app.notifications.send import FINAL_ERRORS, SEND_FAILED, SKIPPED, send, send_event
from app.timeutils import utcnow

logger = get_logger(__name__)

RETRY_FOR = timedelta(hours=1)

# A channel other than a webhook gets at most RATE_LIMIT messages per
# RATE_WINDOW_SECONDS (an email counts once per channel, whatever its
# recipients): beyond that an alert's matches are held, and the next pass
# sends one "N more matches" message instead, so Slack doesn't block the
# channel and mailboxes don't fill up. A webhook gets every call, as before.
# In memory, per process.
RATE_LIMIT = 30
RATE_WINDOW_SECONDS = 600.0
_rate_lock = threading.Lock()
_sent_at: dict[int, list[float]] = {}
# What was held back, per channel and alert: how many matches of each
# source, so an email recipient is told only of those they may see.
_held: dict[tuple[int, int], dict[int, int]] = {}
# System event messages held back, per channel: how many.
_held_events: dict[int, int] = {}


def reset_rate_limits_for_tests() -> None:
    with _rate_lock:
        _sent_at.clear()
        _held.clear()
        _held_events.clear()


def _take_slot(channel: NotificationChannel, now: float | None = None) -> bool:
    """Whether the channel may get another message now (and counts it)."""
    if channel.kind == ChannelKind.webhook.value:
        return True
    now = time.monotonic() if now is None else now
    with _rate_lock:
        recent = [t for t in _sent_at.get(channel.id, []) if now - t < RATE_WINDOW_SECONDS]
        if len(recent) >= RATE_LIMIT:
            _sent_at[channel.id] = recent
            return False
        recent.append(now)
        _sent_at[channel.id] = recent
        return True


def backoff(attempts: int) -> timedelta:
    return timedelta(minutes=min(15, 2 ** max(0, attempts - 1)))


def _queue(session: Session, channel: NotificationChannel, alert: Alert, payload: dict) -> int:
    """One delivery, or one per recipient of an email channel."""
    now = utcnow()
    recipients: list[int | None] = (
        list(recipient_ids(channel)) if channel.kind == ChannelKind.email.value else [None]
    )
    for recipient in recipients:
        session.add(
            NotificationDelivery(
                channel_id=channel.id,
                alert_id=alert.id,
                recipient_user_id=recipient,
                payload=payload,
                created_at=now,
                next_attempt_at=now,
            )
        )
    return len(recipients)


def _count_by_source(payload: dict) -> dict[int, int]:
    counts: dict[int, int] = {}
    for hit in payload.get("hits") or []:
        if isinstance(hit, dict) and isinstance(hit.get("source_id"), int):
            counts[hit["source_id"]] = counts.get(hit["source_id"], 0) + 1
    return counts


def queue_for_alert(
    session: Session, alert: Alert, payload: dict, by_source: dict[int, int] | None = None
) -> int:
    """Queues `payload` for each enabled channel of the alert (the caller
    commits), within each channel's limit; returns how many deliveries it
    queued. `by_source` counts the matches of each source (all of them,
    where the payload carries at most MAX_HITS_PER_DELIVERY lines); it is
    what a channel over its limit holds back."""
    counts = by_source if by_source is not None else _count_by_source(payload)
    queued = 0
    for channel in alert_channels(session, alert.id):
        if not channel.enabled or channel.user_id != alert.user_id:
            continue
        if not _take_slot(channel):
            with _rate_lock:
                held = _held.setdefault((channel.id, alert.id), {})
                for source_id, count in counts.items():
                    held[source_id] = held.get(source_id, 0) + count
            logger.info("notification.held", channel_id=channel.id, alert_id=alert.id)
            continue
        queued += _queue(session, channel, alert, payload)
    return queued


def flush_held(session: Session) -> int:
    """At each pass: the matches held back for a channel over its limit go
    as one "N more matches" message, once the channel has room (the caller
    commits). It carries how many came from each source
    (`held_by_source`), so each email recipient is told only of the
    matches of the sources they see (app/notifications/send.py)."""
    with _rate_lock:
        held = [(key, dict(counts)) for key, counts in _held.items()]
    queued = 0
    for (channel_id, alert_id), counts in held:
        channel = session.get(NotificationChannel, channel_id)
        alert = session.get(Alert, alert_id)
        if channel is None or alert is None or not channel.enabled or not alert.enabled:
            with _rate_lock:
                _held.pop((channel_id, alert_id), None)
            continue
        if not _take_slot(channel):
            continue
        with _rate_lock:
            counts = _held.pop((channel_id, alert_id), counts)
        count = sum(counts.values())
        if not count:
            continue
        payload = {
            "alert_id": alert.id,
            "alert_name": alert.name,
            "query": alert.query,
            "regex": alert.regex,
            "matched_count": count,
            "more_matches": count,
            "held_by_source": sorted([source_id, n] for source_id, n in counts.items()),
            "hits": [],
        }
        queued += _queue(session, channel, alert, payload)
    return queued


def _drop(session: Session, delivery: NotificationDelivery) -> None:
    session.delete(delivery)
    session.commit()


def deliver_due(session: Session) -> None:
    """Sends (again) every delivery that's due (module docstring)."""
    from app.alerts import _payload_as_sent, owner_may_alert, sources_out_of_view

    now = utcnow()
    rules_by_source: dict = {}
    for delivery in session.exec(
        select(NotificationDelivery).where(
            NotificationDelivery.next_attempt_at <= now,
            # A system event's are sent by its own job (deliver_due_events).
            NotificationDelivery.event.is_(None),
        )
    ).all():
        channel = session.get(NotificationChannel, delivery.channel_id)
        alert = session.get(Alert, delivery.alert_id) if delivery.alert_id is not None else None
        owner = session.get(User, alert.user_id) if alert is not None else None
        if (
            channel is None
            or not channel.enabled
            or alert is None
            or not alert.enabled
            or channel.user_id != alert.user_id
            or not owner_may_alert(owner)
        ):
            # Turned off, or its owner may no longer alert: what was matched
            # before doesn't go out any more either.
            _drop(session, delivery)
            continue
        out_of_view = sources_out_of_view(session, owner, delivery.payload)
        if out_of_view:
            # The lines were matched while the owner could view their
            # source; they no longer can (or the source is gone), so the
            # lines don't go out, and that is audited.
            logger.warning(
                "alert.delivery_dropped",
                alert_id=alert.id,
                channel_id=channel.id,
                source_ids=out_of_view,
            )
            record_audit_event(
                session,
                user_id=None,
                action="alert.delivery_dropped",
                target_type="alert",
                target_id=alert.id,
                metadata={
                    "reason": "owner_cannot_view_source",
                    "owner_id": owner.id,
                    "channel_id": channel.id,
                    "source_ids": out_of_view,
                    "attempts": delivery.attempts,
                },
            )
            _drop(session, delivery)
            continue
        try:
            payload = _payload_as_sent(session, delivery.payload, rules_by_source)
        except Exception as exc:  # noqa: BLE001 - fail closed: nothing goes out unredacted
            logger.error(
                "alert.redaction_failed", alert_id=alert.id, channel_id=channel.id, error=str(exc)
            )
            error = "redaction failed"
        else:
            try:
                error = send(
                    channel, payload, session=session, recipient_user_id=delivery.recipient_user_id
                )
            except Exception as exc:  # noqa: BLE001 - one delivery never stops the pass
                logger.warning(
                    "notification.send_failed",
                    channel_id=channel.id,
                    delivery_id=delivery.id,
                    error_type=type(exc).__name__,
                )
                error = SEND_FAILED
        delivery.attempts += 1
        if error == SKIPPED:
            # Nothing for this recipient: not a delivery, not a failure.
            _drop(session, delivery)
            continue
        if error is None:
            logger.info(
                "alert.webhook_sent",
                alert_id=alert.id,
                channel_id=channel.id,
                attempts=delivery.attempts,
            )
            alert.last_fired_at = now
            alert.last_error = None
            channel.last_delivered_at = now
            channel.last_error = None
            session.delete(delivery)
        elif error in FINAL_ERRORS or now - delivery.created_at >= RETRY_FOR:
            logger.warning(
                "alert.webhook_given_up", alert_id=alert.id, channel_id=channel.id, error=error
            )
            alert.failed_deliveries += 1
            alert.last_error = error
            channel.failed_deliveries += 1
            channel.last_error = error
            session.delete(delivery)
            # A delivery that never got through is in the audit log: matched
            # log lines that were meant to leave and didn't. Each retry
            # before it is only in the app log.
            record_audit_event(
                session,
                user_id=None,
                action="alert.delivery_failed",
                target_type="alert",
                target_id=alert.id,
                metadata={
                    "channel_id": channel.id,
                    "attempts": delivery.attempts,
                    "error": error,
                },
            )
        else:
            logger.warning(
                "alert.webhook_failed", alert_id=alert.id, channel_id=channel.id, error=error
            )
            alert.last_error = error
            channel.last_error = error
            delivery.next_attempt_at = now + backoff(delivery.attempts)
            session.add(delivery)
        session.add(alert)
        session.add(channel)
        session.commit()


# --- system events ----------------------------------------------------------------

# The `event` of a delivery that says how many event messages were held
# back (flush_held_events).
HELD_EVENT = "system.held"


def subscribed_channels(session: Session, event: str) -> list[NotificationChannel]:
    """The enabled system channels subscribed to `event` whose owner is an
    active super admin (the send checks it again)."""
    channels = list(
        session.exec(
            select(NotificationChannel)
            .join(
                NotificationSubscription,
                NotificationSubscription.channel_id == NotificationChannel.id,
            )
            .where(
                NotificationSubscription.event == event,
                NotificationChannel.system.is_(True),
                NotificationChannel.enabled.is_(True),
            )
            .order_by(NotificationChannel.id)
        ).all()
    )
    return [channel for channel in channels if _owner_is_super_admin(session, channel)]


def _queue_event(session: Session, channel: NotificationChannel, event: str, payload: dict) -> int:
    """One delivery, or one per address of a system email channel, each
    with its address encrypted."""
    now = utcnow()
    targets: list[str | None] = (
        [encrypt_secret(a) for a in addresses(channel)]
        if channel.kind == ChannelKind.email.value
        else [None]
    )
    for target in targets:
        session.add(
            NotificationDelivery(
                channel_id=channel.id,
                event=event,
                recipient_address_encrypted=target,
                payload=payload,
                created_at=now,
                next_attempt_at=now,
            )
        )
    return len(targets)


def queue_for_event(session: Session, event: str, payload: dict) -> int:
    """Queues a system event's message for each enabled system channel
    subscribed to it, within each channel's limit (the caller commits);
    returns how many deliveries it queued, counting a message held back
    for a channel over its limit as one (it goes in the "N more" message)."""
    queued = 0
    for channel in subscribed_channels(session, event):
        if not _take_slot(channel):
            with _rate_lock:
                _held_events[channel.id] = _held_events.get(channel.id, 0) + 1
            logger.info("notification.event_held", channel_id=channel.id, system_event=event)
            queued += 1
            continue
        queued += _queue_event(session, channel, event, payload)
    return queued


def flush_held_events(session: Session) -> int:
    """The event messages held back for a channel over its limit go as one
    "N more system notifications" message once it has room (the caller
    commits)."""
    with _rate_lock:
        held = list(_held_events.items())
    queued = 0
    for channel_id, count in held:
        channel = session.get(NotificationChannel, channel_id)
        if channel is None or not channel.enabled or not channel.system:
            with _rate_lock:
                _held_events.pop(channel_id, None)
            continue
        if not _take_slot(channel):
            continue
        with _rate_lock:
            count = _held_events.pop(channel_id, count)
        if count:
            queued += _queue_event(
                session, channel, HELD_EVENT, {"type": HELD_TYPE, "count": count}
            )
    return queued


def drop_event_deliveries(session: Session) -> int:
    """System notifications turned off: drops every pending event delivery
    and returns how many (the caller audits and commits). Alerts' stay."""
    pending = NotificationDelivery.event.is_not(None)
    dropped = session.exec(
        select(func.count()).select_from(NotificationDelivery).where(pending)
    ).one()
    session.execute(delete(NotificationDelivery).where(pending))
    with _rate_lock:
        _held_events.clear()
    return dropped


def _owner_is_super_admin(session: Session, channel: NotificationChannel) -> bool:
    owner = session.get(User, channel.user_id)
    return owner is not None and owner.active and owner.role.is_super_admin


def deliver_due_events(session: Session) -> None:
    """Sends (again) every system event delivery that's due, by the rules
    of deliver_due: backoff, RETRY_FOR, no transaction held while sending.
    Nothing goes out while `system_notifications_enabled` is off. A delivery
    whose channel is gone, off or no longer a super admin's is dropped; an
    email whose address the channel no longer has, too. One that gives up
    is counted on its channel and audited as `notification.delivery_failed`."""
    from app import system_settings

    if not system_settings.get_bool(session, "system_notifications_enabled"):
        end_transaction(session)
        return
    now = utcnow()
    for delivery in session.exec(
        select(NotificationDelivery).where(
            NotificationDelivery.next_attempt_at <= now,
            NotificationDelivery.event.is_not(None),
        )
    ).all():
        channel = session.get(NotificationChannel, delivery.channel_id)
        if channel is None or not channel.enabled or not channel.system:
            _drop(session, delivery)
            continue
        if not _owner_is_super_admin(session, channel):
            logger.warning("notification.delivery_dropped_owner", channel_id=channel.id)
            _drop(session, delivery)
            continue
        address = None
        if channel.kind == ChannelKind.email.value:
            try:
                address = decrypt_secret(delivery.recipient_address_encrypted or "")
            except Exception:  # noqa: BLE001 - unreadable: dropped below, never sent
                address = None
            if not address or address not in addresses(channel):
                # Taken off the channel since: not sent, not a failure.
                _drop(session, delivery)
                continue
        try:
            error = send_event(channel, delivery.payload, session=session, address=address)
        except Exception as exc:  # noqa: BLE001 - one delivery never stops the pass
            logger.warning(
                "notification.send_failed",
                channel_id=channel.id,
                delivery_id=delivery.id,
                error_type=type(exc).__name__,
            )
            error = SEND_FAILED
        delivery.attempts += 1
        if error == SKIPPED:
            _drop(session, delivery)
            continue
        if error is None:
            logger.info(
                "notification.event_sent",
                channel_id=channel.id,
                system_event=delivery.event,
                attempts=delivery.attempts,
            )
            channel.last_delivered_at = now
            channel.last_error = None
            session.delete(delivery)
        elif error in FINAL_ERRORS or now - delivery.created_at >= RETRY_FOR:
            logger.warning(
                "notification.event_given_up",
                channel_id=channel.id,
                system_event=delivery.event,
                error=error,
            )
            channel.failed_deliveries += 1
            channel.last_error = error
            session.delete(delivery)
            record_audit_event(
                session,
                user_id=None,
                action="notification.delivery_failed",
                target_type="notification_channel",
                target_id=channel.id,
                metadata={
                    "channel_id": channel.id,
                    "event": delivery.event,
                    "attempts": delivery.attempts,
                },
            )
        else:
            logger.warning(
                "notification.event_failed", channel_id=channel.id, system_event=delivery.event
            )
            channel.last_error = error
            delivery.next_attempt_at = now + backoff(delivery.attempts)
            session.add(delivery)
        session.add(channel)
        session.commit()
