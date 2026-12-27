"""One message to one channel: `send(channel, payload)` returns None when it
went out, or a short reason when it didn't. Everything that leaves goes
through the address policy of app/webhook_safety.py, resolved here and
pinned to the address that was checked (no DNS rebinding)."""

import threading
import time

import httpx
from sqlmodel import Session

from app.auth.models import Capability, User
from app.db import end_transaction
from app.logging_config import get_logger
from app.models import ChannelKind, NotificationChannel, Source
from app.notifications.channels import (
    SLACK_PREFIX,
    addresses,
    channel_url,
    recipient_ids,
    url_is_insecure,
)
from app.notifications.render import (
    TEST_TEXT,
    render_alert,
    render_event,
    render_slack,
    render_slack_event,
    render_slack_test,
    render_test,
)
from app.password_reset_limits import SlidingWindow
from app.webhook_safety import UnsafeWebhookURLError, resolve_pinned_webhook_target

logger = get_logger(__name__)

WEBHOOK_TIMEOUT_SECONDS = 10.0

# Each test makes the server send something: at most this many per channel
# in TEST_WINDOW_SECONDS, counting the channel's own Test and, for a channel
# that isn't a webhook, each alert's test that reaches it. In memory, per
# process.
TEST_CALLS_PER_CHANNEL = 5
TEST_WINDOW_SECONDS = 3600.0
_test_calls = SlidingWindow(TEST_CALLS_PER_CHANNEL, TEST_WINDOW_SECONDS)
_test_lock = threading.Lock()


def take_test_call(channel_id: int) -> int | None:
    """Counts one test sent to the channel: None while within the limit,
    else the seconds until another may go (and it isn't counted)."""
    with _test_lock:
        return _test_calls.hit(str(channel_id), time.monotonic())


def reset_channel_tests_for_tests() -> None:
    with _test_lock:
        _test_calls.events.clear()


def _release(session: Session | None) -> None:
    """Ends the session's transaction before a call that leaves the
    installation, so no database connection is held while a receiver or the
    SMTP server answers (app/db.py, `end_transaction`). What the session
    loaded stays readable."""
    if session is not None:
        end_transaction(session)


# What the owner is told when the receiver couldn't be reached, whatever the
# reason (refused, timed out, reset, TLS): the same words, so the answer
# can't be used to probe what answers where. The reason goes to the server
# log.
CONNECTION_FAILED = "connection failed"
# Not a failure: there was nothing for this recipient (they can't see any
# of the lines, have no email address any more, or turned these emails off).
SKIPPED = "skipped"
# What an exception out of a send is counted as: a failure of that delivery.
SEND_FAILED = "send failed"
# A failure retrying won't fix: given up at once.
EMAIL_NOT_CONFIGURED = "email_not_configured"
FINAL_ERRORS = frozenset({EMAIL_NOT_CONFIGURED})


def post_webhook(
    url: str, payload: dict, *, alert_id: int | None = None, channel_id: int | None = None
) -> str | None:
    """Sends one webhook call; None when it worked, else why it didn't.
    A call to a plain http:// URL logs alert.webhook_insecure (WARNING),
    without the URL."""
    if url_is_insecure(url):
        logger.warning("alert.webhook_insecure", alert_id=alert_id, channel_id=channel_id)
    try:
        target = resolve_pinned_webhook_target(url)
        with httpx.Client(timeout=WEBHOOK_TIMEOUT_SECONDS) as client:
            response = client.post(
                target.url,
                json=payload,
                headers={"Host": target.host_header},
                extensions={"sni_hostname": target.sni_hostname},
            )
        response.raise_for_status()
        return None
    except UnsafeWebhookURLError as exc:
        return f"blocked: {exc}"
    except httpx.HTTPStatusError as exc:
        # Never the URL: its path or query often carries the webhook's secret,
        # and this text is logged and shown on the channel and the alert.
        return f"HTTP {exc.response.status_code}"
    except httpx.HTTPError as exc:
        text = str(exc)
        logger.info(
            "alert.webhook_connection_failed",
            channel_id=channel_id,
            error_type=exc.__class__.__name__,
            # Never the URL (see above).
            error=None if "://" in text else text,
        )
        return CONNECTION_FAILED


# What Slack answers a refused Incoming Webhook call with: kept as the
# error. Anything else in the body is never kept.
SLACK_ERRORS = frozenset(
    {
        "invalid_payload",
        "user_not_found",
        "channel_not_found",
        "channel_is_archived",
        "action_prohibited",
        "posting_to_general_channel_denied",
        "too_many_attachments",
        "no_service",
        "no_service_id",
        "no_team",
        "team_disabled",
        "invalid_token",
        "no_text",
        "rate_limited",
    }
)


def post_slack(url: str, message: dict, *, channel_id: int | None = None) -> str | None:
    """Sends one Slack Incoming Webhook call: None when Slack answered 200
    `ok`; else a known error code, the HTTP status, or why it couldn't be
    sent. The URL is checked again here (hooks.slack.com, public address,
    pinned)."""
    if not url.startswith(SLACK_PREFIX):
        return "blocked: not a Slack Incoming Webhook URL"
    try:
        target = resolve_pinned_webhook_target(url)
        with httpx.Client(timeout=WEBHOOK_TIMEOUT_SECONDS) as client:
            response = client.post(
                target.url,
                json=message,
                headers={"Host": target.host_header},
                extensions={"sni_hostname": target.sni_hostname},
            )
    except UnsafeWebhookURLError as exc:
        return f"blocked: {exc}"
    except httpx.HTTPError as exc:
        logger.info(
            "notification.slack_connection_failed",
            channel_id=channel_id,
            error_type=exc.__class__.__name__,
        )
        return CONNECTION_FAILED
    body = response.text.strip()[:64]
    if response.status_code == 200 and body == "ok":
        return None
    if body in SLACK_ERRORS:
        return body
    return f"HTTP {response.status_code}"


def send(
    channel: NotificationChannel,
    payload: dict,
    *,
    session: Session | None = None,
    recipient_user_id: int | None = None,
) -> str | None:
    """Sends `payload` (an alert's, as app/alerts.py builds it) to the
    channel. A `webhook` gets it as it is, byte for byte what alerts
    always sent; an `email`, a plain-text message to `recipient_user_id`
    (app/notifications/render.py). With a `session`, its transaction is
    ended before anything goes out (`_release`)."""
    if channel.kind == ChannelKind.webhook.value:
        url = channel_url(channel)
        _release(session)
        return post_webhook(
            url,
            payload,
            alert_id=payload.get("alert_id"),
            channel_id=channel.id,
        )
    if channel.kind == ChannelKind.email.value and session is not None:
        return _email_alert(session, channel, payload, recipient_user_id)
    if channel.kind == ChannelKind.slack.value:
        hits = [hit for hit in payload.get("hits") or [] if isinstance(hit, dict)]
        url = channel_url(channel)
        message = render_slack(channel, payload, hits)
        _release(session)
        return post_slack(url, message, channel_id=channel.id)
    return f"unsupported channel kind {channel.kind}"


def send_event(
    channel: NotificationChannel,
    payload: dict,
    *,
    session: Session,
    address: str | None = None,
) -> str | None:
    """Sends a system event's message (app/notifications/events.py) to a
    system channel: a `webhook` gets the payload as it is, Slack its blocks,
    an email to `address` alone. The session's transaction ends before
    anything goes out."""
    if channel.kind == ChannelKind.webhook.value:
        url = channel_url(channel)
        _release(session)
        return post_webhook(url, payload, channel_id=channel.id)
    if channel.kind == ChannelKind.slack.value:
        url = channel_url(channel)
        message = render_slack_event(channel, payload)
        _release(session)
        return post_slack(url, message, channel_id=channel.id)
    if channel.kind == ChannelKind.email.value:
        if not address:
            return SKIPPED
        rendered = render_event(channel, payload)
        return _email(session, address, rendered.subject, rendered.text)
    return f"unsupported channel kind {channel.kind}"


def wants_emails(user: User) -> bool:
    """Whether the user takes the notification emails others' channels send
    them (My profile, "Notifications sent to me")."""
    from app.preferences import own_choices

    return own_choices(user).get("notification_emails") != "off"


def _recipient(session: Session, channel: NotificationChannel, user_id: int | None) -> User | None:
    """The recipient, when they may still be sent to: one of the channel's,
    active, with an email address, and taking these emails (the owner always
    does, for their own channels)."""
    user = session.get(User, user_id) if user_id is not None else None
    if user is None or not user.active or not user.email:
        return None
    if user.id not in recipient_ids(channel):
        return None
    if user.id != channel.user_id and not wants_emails(user):
        return None
    return user


def _sees(session: Session, user: User, source_id) -> bool:
    from app.auth.rbac import resolve_capability

    source = session.get(Source, source_id) if isinstance(source_id, int) else None
    return (
        source is not None
        and not source.is_system
        and resolve_capability(session, user, source, Capability.view)
    )


def _email(session: Session, to: str, subject: str, text: str) -> str | None:
    """Sends one email: the SMTP settings are read first, then the
    transaction ends before the SMTP server is reached."""
    from app.email_delivery import (
        EmailDeliveryError,
        EmailNotConfiguredError,
        get_smtp_settings,
        send_with_settings,
    )

    config = get_smtp_settings(session)
    _release(session)
    try:
        send_with_settings(config, to, subject, text)
    except EmailNotConfiguredError:
        return EMAIL_NOT_CONFIGURED
    except EmailDeliveryError as exc:
        return str(exc)
    return None


def _visible_count(session: Session, user: User, held_by_source) -> int:
    """How many of the matches held back for a channel (app/notifications/
    queue.py, `[source_id, count]` pairs) come from sources `user` sees."""
    total = 0
    for pair in held_by_source or []:
        if isinstance(pair, list | tuple) and len(pair) == 2 and isinstance(pair[1], int):
            if _sees(session, user, pair[0]):
                total += pair[1]
    return total


def _sees_any(session: Session, user: User, source_ids) -> bool:
    return any(_sees(session, user, source_id) for source_id in source_ids or [])


def _email_alert(
    session: Session, channel: NotificationChannel, payload: dict, recipient_id: int | None
) -> str | None:
    """One recipient's email: only the lines of the sources they see (none,
    and nothing is sent). A "N more matches" message counts only the held
    matches of the sources they see; an alert's test goes only to a
    recipient who sees at least one source of the alert's scope."""
    user = _recipient(session, channel, recipient_id)
    if user is None:
        logger.info("notification.recipient_skipped", channel_id=channel.id, user_id=recipient_id)
        return SKIPPED
    hits = [hit for hit in payload.get("hits") or [] if isinstance(hit, dict)]
    if payload.get("test"):
        sees = _sees_any(session, user, payload.get("scope_source_ids"))
        hits = []
    elif payload.get("more_matches"):
        count = _visible_count(session, user, payload.get("held_by_source"))
        sees = count > 0
        payload = {**payload, "matched_count": count, "more_matches": count}
        hits = []
    else:
        hits = [hit for hit in hits if _sees(session, user, hit.get("source_id"))]
        sees = bool(hits)
    if not sees:
        logger.info("notification.recipient_sees_nothing", channel_id=channel.id, user_id=user.id)
        return SKIPPED
    rendered = render_alert(channel, payload, hits)
    return _email(session, user.email, rendered.subject, rendered.text)


def send_test(
    session: Session, channel: NotificationChannel
) -> list[tuple[int | None, str | None]]:
    """A channel's test: a fixed message, with no names and no lines, by the
    same path as a real one. One result per recipient of an email channel,
    else one."""
    if channel.kind == ChannelKind.webhook.value:
        payload = {"test": True, "channel_id": channel.id, "text": TEST_TEXT}
        url = channel_url(channel)
        _release(session)
        return [(None, post_webhook(url, payload, channel_id=channel.id))]
    if channel.kind == ChannelKind.slack.value:
        url = channel_url(channel)
        _release(session)
        return [(None, post_slack(url, render_slack_test(), channel_id=channel.id))]
    rendered = render_test()
    results = []
    if channel.system:
        # One message per address, each alone in its To.
        for address in addresses(channel):
            results.append((None, _email(session, address, rendered.subject, rendered.text)))
        return results
    for user_id in recipient_ids(channel):
        user = _recipient(session, channel, user_id)
        if user is None:
            results.append((user_id, SKIPPED))
            continue
        results.append((user_id, _email(session, user.email, rendered.subject, rendered.text)))
    return results
