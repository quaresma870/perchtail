"""What a notification says, for the channels that aren't a webhook.

By default it says only the alert's name, how many lines matched, when, and
where to look in PerchTail. Source names and file paths go out only when the
channel's `include_names` is on, and the matching lines (already redacted)
only when its `include_lines` is on: at most MAX_LINES, each cut at
MAX_LINE_CHARS. A subject never holds names or lines, as subjects show in
notifications and lists."""

from dataclasses import dataclass

from app.config import get_settings
from app.models import NotificationChannel

MAX_LINES = 5
MAX_LINE_CHARS = 500
# PUBLIC_BASE_URL's default: a link to it would lead nowhere.
_DEFAULT_BASE_URL = "http://localhost:8080"
TEST_TEXT = "PerchTail test notification"


@dataclass
class Rendered:
    subject: str
    text: str


def link(path: str) -> str | None:
    """A link into PerchTail, or None while PUBLIC_BASE_URL is the default."""
    base = (get_settings().public_base_url or "").rstrip("/")
    if not base or base == _DEFAULT_BASE_URL:
        return None
    return f"{base}/#{path}"


def _line(text: str) -> str:
    text = " ".join(text.splitlines())
    return text if len(text) <= MAX_LINE_CHARS else text[: MAX_LINE_CHARS - 1] + "…"


def render_alert(channel: NotificationChannel, payload: dict, hits: list[dict]) -> Rendered:
    """An alert's notification. `hits` are the lines this message may carry
    (for an email, those of the sources its recipient sees)."""
    name = str(payload.get("alert_name") or "alert")
    subject = f"[PerchTail] {name}"
    if payload.get("test"):
        body = [f'{TEST_TEXT} for alert "{name}".']
    elif payload.get("more_matches"):
        count = int(payload["more_matches"])
        body = [
            f'{count} more {"match" if count == 1 else "matches"} for alert "{name}", '
            "held back to keep this channel within its limit."
        ]
    else:
        count = len(hits)
        body = [f'{count} new matching {"line" if count == 1 else "lines"} for alert "{name}".']
        if channel.include_names or channel.include_lines:
            for hit in hits[:MAX_LINES]:
                parts = []
                if channel.include_names:
                    parts.append(f'{hit.get("source_name")}: {hit.get("file_path")}')
                if channel.include_lines:
                    parts.append(_line(str(hit.get("line", ""))))
                body.append("  " + " | ".join(parts))
            if count > MAX_LINES:
                body.append(f"  … and {count - MAX_LINES} more")
    where = link("/alerts")
    if where:
        body += ["", f"See it in PerchTail: {where}"]
    return Rendered(subject=subject, text="\n".join(body) + "\n")


def render_test() -> Rendered:
    """The fixed message of a channel's test: no names, no lines."""
    body = [f"{TEST_TEXT}.", "If you got this, the channel works."]
    where = link("/settings/notifications")
    if where:
        body += ["", where]
    return Rendered(subject=f"[PerchTail] {TEST_TEXT}", text="\n".join(body) + "\n")


# --- Slack ----------------------------------------------------------------------


def slack_escape(text: str) -> str:
    """Slack's mrkdwn escapes: a log line never becomes a link or a mention."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _slack_message(title: str, summary: str, lines: list[str] | None, where: str | None) -> dict:
    text = summary + (f" <{where}|Open PerchTail>" if where else "")
    blocks: list[dict] = [
        {"type": "header", "text": {"type": "plain_text", "text": title[:150], "emoji": False}},
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
    ]
    if lines:
        code = "\n".join(lines).replace(FENCE, "` ` `")
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": FENCE + code + FENCE}})
    return {"text": summary, "blocks": blocks}


FENCE = "`" * 3


def render_slack(channel: NotificationChannel, payload: dict, hits: list[dict]) -> dict:
    """An alert's Slack message: Incoming Webhook JSON with blocks. The
    names, paths and lines only as the channel says, escaped."""
    rendered = render_alert(channel, payload, hits)
    name = slack_escape(str(payload.get("alert_name") or "alert"))
    summary_line, *rest = rendered.text.splitlines()
    detail = [slack_escape(line.strip()) for line in rest if line.startswith("  ")]
    return _slack_message(
        f"PerchTail: {name}",
        slack_escape(summary_line),
        detail or None,
        link("/alerts"),
    )


def render_slack_test() -> dict:
    return _slack_message(
        "PerchTail", f"{TEST_TEXT}. If you got this, the channel works.", None, None
    )


# --- system events --------------------------------------------------------------

# The Settings page that shows each event's case (frontend/src/lib/settings-nav.ts;
# the weak key's warning is on every system settings page,
# frontend/src/lib/system-warnings.ts). `update.available` links to its release.
EVENT_PAGES = {
    "source.unreachable": "/settings/sources",
    "agent.disconnected": "/settings/agents",
    "backup.failed": "/settings/backups",
    "audit.chain_broken": "/settings/audit-log",
    "security.weak_key": "/settings/source-defaults",
}
HELD_PAGE = "/settings/notifications"
HELD_TYPE = "system_events_held"


def format_since(value: str | None) -> str:
    """An ISO 8601 UTC time (`2026-12-14T10:00:00Z`) as messages show it."""
    text = (value or "").removesuffix("Z")
    return text.replace("T", " ")[:16] + " UTC" if text else "an unknown time"


def _source_label(data: dict, with_names: bool, *, the: str = "Source") -> str:
    source_id = data.get("source_id")
    name = data.get("source_name")
    if with_names and isinstance(name, str) and name:
        return f'{the} "{name}" (#{source_id})'
    return f"{the} #{source_id}"


def event_text(event: str, state: str, data: dict, since: str | None, *, with_names: bool):
    """An event message's title and summary (English). Source names only
    `with_names`; never a path, a key or log content."""
    when = format_since(since)
    resolved = state == "resolved"
    if event == "source.unreachable":
        label = _source_label(data, with_names)
        if resolved:
            title, summary = "Source reachable again", f"{label} is reachable again."
        else:
            title, summary = "Source unreachable", f"{label} has been unreachable since {when}."
    elif event == "agent.disconnected":
        label = _source_label(data, with_names, the="source")
        if resolved:
            title, summary = "Agent connected again", f"The agent of {label} is connected again."
        else:
            title = "Agent disconnected"
            summary = f"The agent of {label} has been disconnected since {when}."
    elif event == "backup.failed":
        if resolved:
            title, summary = "Backups succeed again", "Scheduled backups succeed again."
        else:
            title = "Backup failed"
            summary = f"Scheduled backups have been failing since {when}: {data.get('reason')}."
    elif event == "audit.chain_broken":
        if resolved:
            title, summary = "Audit chain verified", "The audit chain check found no break."
        else:
            title = "Audit chain broken"
            summary = f"The audit chain check found a break at entry {data.get('broken_row_id')}."
    elif event == "update.available":
        title = f"PerchTail {data.get('version')} is available"
        summary = f"You run {data.get('current_version')}."
    elif event == "security.weak_key":
        if resolved:
            title = "Encryption key no longer weak"
            summary = "CREDENTIAL_ENCRYPTION_KEY is no longer weak."
        else:
            from app.api.system_settings import WEAK_KEY_WARNING_ADVICE

            title = "Weak encryption key"
            summary = (
                "CREDENTIAL_ENCRYPTION_KEY is weaker than recommended. " + WEAK_KEY_WARNING_ADVICE
            )
    else:
        title, summary = "PerchTail event", event
    if state == "reminder":
        title += " (reminder)"
    return title, summary


def event_link(event: str, data: dict) -> str | None:
    if event == "update.available":
        url = data.get("release_url")
        return url if isinstance(url, str) and url.startswith("https://") else None
    page = EVENT_PAGES.get(event)
    return link(page) if page else None


def _event_parts(channel: NotificationChannel, payload: dict) -> tuple[str, str, str | None]:
    """Title, summary and link of an event message for `channel`: a system
    email never names a source, Slack only with `include_names`."""
    if payload.get("type") == HELD_TYPE:
        count = int(payload.get("count") or 0)
        title = f"{count} more system notifications"
        summary = (
            f"{count} more system notifications were held back to keep this channel"
            " within its limit; see Settings → Notifications."
        )
        return title, summary, link(HELD_PAGE)
    from app.models import ChannelKind

    with_names = channel.kind != ChannelKind.email.value and channel.include_names
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    event = str(payload.get("event") or "")
    title, summary = event_text(
        event, str(payload.get("state") or ""), data, payload.get("since"), with_names=with_names
    )
    return title, summary, event_link(event, data)


def render_event(channel: NotificationChannel, payload: dict) -> Rendered:
    """A system event's email: subject `[PerchTail] <title>`, the summary
    and the link."""
    title, summary, where = _event_parts(channel, payload)
    body = [summary]
    if where:
        body += ["", f"See it in PerchTail: {where}"]
    return Rendered(subject=f"[PerchTail] {title}", text="\n".join(body) + "\n")


def render_slack_event(channel: NotificationChannel, payload: dict) -> dict:
    """A system event's Slack message: title, summary and link, escaped."""
    title, summary, where = _event_parts(channel, payload)
    return _slack_message(slack_escape(title), slack_escape(summary), None, where)
