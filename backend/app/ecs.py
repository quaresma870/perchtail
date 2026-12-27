"""Application log lines in the Elastic Common Schema (LOG_FORMAT=ecs, #383).

`to_ecs` is the last step before the JSON renderer of app.logging_config's
formatter, so it serves structlog lines and lines from stdlib loggers
alike. It names the fields every line has (`@timestamp`, `log.level`,
`log.logger`, `message`, `ecs.version`, `service.*`), the request's
(`http.request.id`, `http.request.method`, `url.path`) and an exception's
(`error.*`), and puts every other field under `perchtail.`, so nothing is
lost and nothing collides with an ECS field.

A line written by app.audit.record_audit_event carries `_audit` (only the
action, the reason, the `result`, the target's name and the user agent,
never the rest of the metadata) and becomes an ECS event: `event.kind`,
`event.action`, `event.category` and `event.type` from ECS_EVENT_MAP,
`event.outcome` from `event_outcome`, `event.reason`, `user.*`,
`source.ip`, `user_agent.original` and `perchtail.session_id` /
`perchtail.target.*`, `perchtail.similar_events_folded` when failures were
folded into it and `perchtail.failures_over_limit` when others went over a
ceiling. The lines app.auth_events writes for the failures it
folds carry `_audit` too, so they are the same `event.*` with only
`user.name`, `source.ip` and `perchtail.aggregated`: their other fields
are dropped.

A line of uvicorn's access log gets `http.request.method`, `url.path`
(app.logging_config's AccessLineFilter took the query out),
`http.response.status_code`, `http.version` and `source.ip`.

With LOG_FORMAT=json, `drop_ecs_only_fields` removes what only this format
uses, so those lines stay as they were."""

import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from app.version import APP_VERSION

ECS_VERSION = "8.11.0"
SERVICE_NAME = "perchtail"

# Bound to structlog's context by the request id middleware (app/main.py)
# and read only by to_ecs; `_audit` and `_error` are added to a line by
# record_audit_event and capture_error.
ECS_ONLY_FIELDS = ("http_method", "url_path", "_audit", "_error")

# uvicorn's access log, whose lines app.logging_config's AccessLineFilter
# gives as fields.
ACCESS_LOGGER = "uvicorn.access"

# The values ECS 8.11 allows for event.type within each event.category.
ALLOWED_TYPES: dict[str, frozenset[str]] = {
    "api": frozenset(
        {
            "access",
            "admin",
            "allowed",
            "change",
            "creation",
            "deletion",
            "denied",
            "end",
            "info",
            "start",
            "user",
        }
    ),
    "authentication": frozenset({"start", "end", "info"}),
    "configuration": frozenset({"access", "change", "creation", "deletion", "info"}),
    "database": frozenset({"access", "change", "info", "error"}),
    "email": frozenset({"info"}),
    "file": frozenset({"access", "change", "creation", "deletion", "info"}),
    "iam": frozenset({"admin", "change", "creation", "deletion", "group", "info", "user"}),
    "network": frozenset(
        {"access", "allowed", "connection", "denied", "end", "info", "protocol", "start"}
    ),
    "package": frozenset({"access", "change", "deletion", "info", "installation", "start"}),
    "session": frozenset({"start", "end", "info"}),
}

# The `result` values of audit metadata that decide event.outcome.
SUCCESS_RESULTS = frozenset({"ok", "sent", "succeeded", "accepted", "forced"})
FAILURE_RESULTS = frozenset(
    {"failed", "send_failed", "refused", "too_old", "timeout", "rate_limited", "not_configured"}
)


@dataclass(frozen=True)
class EcsEvent:
    """How one audit action is categorised: `category` and `type` as ECS
    lists, `outcome` when neither `result` nor the action's name decides
    it, and `by_result` for the actions whose `result` decides the outcome
    (any other action's `result` is ignored)."""

    category: tuple[str, ...]
    type: tuple[str, ...]
    outcome: str = "success"
    by_result: bool = False


def _crud(category: tuple[str, ...], kind: tuple[str, ...], area: str, verbs=None) -> dict:
    """`area.create`, `area.update` and `area.delete` (or `verbs`, a
    {verb: event.type} map) under one category, with `kind` before the
    type of each."""
    verbs = verbs or {"create": "creation", "update": "change", "delete": "deletion"}
    return {
        f"{area}.{verb}": EcsEvent(category, (*kind, ecs_type)) for verb, ecs_type in verbs.items()
    }


_AUTH = ("authentication",)
_AUTH_IAM = ("authentication", "iam")
_CONFIG = ("configuration",)
_DATABASE = ("database",)
_FILE = ("file",)
_IAM = ("iam",)
_FILE_ACCESS = EcsEvent(_FILE, ("access",))
_FILE_REFUSED = EcsEvent(_FILE, ("access",), "failure")
_OWN_ACCOUNT = EcsEvent(_AUTH_IAM, ("user", "change"))
_USER_CHANGE = EcsEvent(_IAM, ("user", "change"))

# One entry per action of docs/audit-events.md (tests/test_ecs_logging.py
# fails while one is missing, and the page's "Elastic Common Schema" table
# lists the same values).
ECS_EVENT_MAP: dict[str, EcsEvent] = {
    # Sign-in and sessions
    "user.login": EcsEvent(("authentication", "session"), ("start",)),
    "user.login_failed": EcsEvent(_AUTH, ("start",), "failure"),
    "user.locked_out": EcsEvent(_AUTH, ("start",), "failure"),
    "user.login_throttled": EcsEvent(_AUTH, ("start",), "failure"),
    "user.sso_login_failed": EcsEvent(_AUTH, ("start",), "failure"),
    "user.logout": EcsEvent(("authentication", "session"), ("end",)),
    "session.revoke": EcsEvent(("session",), ("end",)),
    "user.sso_provision": EcsEvent(_IAM, ("user", "creation")),
    "user.sso_role_synced": _USER_CHANGE,
    "user.change_password": _OWN_ACCOUNT,
    "user.mfa_enable": _OWN_ACCOUNT,
    "user.mfa_disable": _OWN_ACCOUNT,
    "user.mfa_backup_codes_regenerated": _OWN_ACCOUNT,
    "user.mfa_required": EcsEvent(_AUTH, ("info",)),
    "user.mfa_secret_unreadable": EcsEvent(_AUTH, ("info",), "failure"),
    "user.reauth_failed": EcsEvent(_AUTH, ("info",), "failure"),
    "user.profile_update": _USER_CHANGE,
    "user.email_change": _USER_CHANGE,
    "user.email_change_notice": EcsEvent(("email",), ("info",), "unknown", by_result=True),
    "user.password_reset_requested": EcsEvent(_AUTH, ("info",), "unknown", by_result=True),
    "user.password_reset_completed": _OWN_ACCOUNT,
    "user.password_reset_failed": EcsEvent(_AUTH, ("info",), "failure"),
    # Access to sources and files
    "source.open": _FILE_ACCESS,
    "source.browse": _FILE_ACCESS,
    "file.open": _FILE_ACCESS,
    "file.follow": _FILE_ACCESS,
    "file.download": _FILE_ACCESS,
    "folder.download": _FILE_ACCESS,
    "file.download_redaction_skipped": _FILE_REFUSED,
    "file.open_denied": _FILE_REFUSED,
    "file.download_denied": _FILE_REFUSED,
    "files.search": _FILE_ACCESS,
    # Refused requests
    "access.denied": EcsEvent(("api",), ("access", "denied"), "failure"),
    # Administration
    **_crud(_CONFIG, (), "source"),
    "source.pins_removed": EcsEvent(_CONFIG, ("deletion",)),
    "source.credential_update": EcsEvent(_CONFIG, ("change",)),
    "source.agent_token_regenerate": EcsEvent(_CONFIG, ("change",)),
    "source.pick_folder": EcsEvent(_CONFIG, ("access",)),
    **_crud(
        _CONFIG,
        (),
        "rule",
        {
            "create": "creation",
            "update": "change",
            "delete": "deletion",
            "reorder": "change",
            "replace_raw": "change",
        },
    ),
    **_crud(_CONFIG, (), "customer"),
    **_crud(_CONFIG, (), "folder"),
    **_crud(_IAM, ("admin",), "role"),
    **_crud(_IAM, ("admin",), "role_grant"),
    **_crud(_IAM, ("group",), "group"),
    **_crud(_IAM, ("group",), "group_grant"),
    "group_member.add": EcsEvent(_IAM, ("group", "change")),
    "group_member.remove": EcsEvent(_IAM, ("group", "change")),
    **_crud(_IAM, ("user",), "user_grant"),
    "access.temporary_granted": EcsEvent(_IAM, ("admin", "creation")),
    "access.revoked": EcsEvent(_IAM, ("admin", "deletion")),
    "access.expired": EcsEvent(_IAM, ("admin", "deletion")),
    "user.create": EcsEvent(_IAM, ("user", "creation")),
    "user.update": _USER_CHANGE,
    "user.deactivate": _USER_CHANGE,
    "user.reset_password": _USER_CHANGE,
    "user.password_cleared": _USER_CHANGE,
    **_crud(_CONFIG, (), "sso_provider"),
    "sso_provider.issuer_mismatch": EcsEvent(_CONFIG, ("info",), "failure"),
    **_crud(_IAM, ("group",), "sso_group_mapping"),
    **_crud(_CONFIG, (), "severity_pattern"),
    **_crud(_CONFIG, (), "redaction_rule"),
    "redaction_override.set": EcsEvent(_CONFIG, ("change",)),
    **_crud(_CONFIG, (), "alert"),
    **_crud(_CONFIG, (), "notification_channel"),
    "notification_channel.content_enabled": EcsEvent(_CONFIG, ("change",)),
    "notification_channel.test": EcsEvent(("network",), ("connection",), "unknown", by_result=True),
    "alert.test": EcsEvent(("network",), ("connection",), "unknown", by_result=True),
    "alert.delivery_failed": EcsEvent(("network",), ("connection",), "failure"),
    "alert.delivery_dropped": EcsEvent(("network",), ("info",), "failure"),
    "notification_subscription.create": EcsEvent(_CONFIG, ("creation",)),
    "notification_subscription.delete": EcsEvent(_CONFIG, ("deletion",)),
    "notification.delivery_failed": EcsEvent(("network",), ("connection",), "failure"),
    **_crud(_CONFIG, (), "smtp_settings"),
    "smtp_settings.test": EcsEvent(("email",), ("info",), "unknown", by_result=True),
    "system_settings.update": EcsEvent(_CONFIG, ("change",)),
    "system.maintenance_started": EcsEvent(_CONFIG, ("change",)),
    "system.maintenance_ended": EcsEvent(_CONFIG, ("change",)),
    "system.upgrade_requested": EcsEvent(_CONFIG, ("change",)),
    "system.upgrade_succeeded": EcsEvent(_CONFIG, ("change",)),
    "system.upgrade_rolled_back": EcsEvent(_CONFIG, ("change",), "failure"),
    "system.upgrade_failed": EcsEvent(_CONFIG, ("change",), "failure"),
    "monitoring_token.regenerate": EcsEvent(_CONFIG, ("change",)),
    "config.export": EcsEvent(_CONFIG, ("access",)),
    "config.import": EcsEvent(_CONFIG, ("change",)),
    "access_report.generate": EcsEvent(_IAM, ("info",)),
    "access_report.explain": EcsEvent(_IAM, ("info",)),
    "credential_key.rotate": EcsEvent(_DATABASE, ("change",)),
    "database.migrate": EcsEvent(_DATABASE, ("change",), by_result=True),
    "backup.create": EcsEvent(_DATABASE, ("access",), by_result=True),
    "backup.verify": EcsEvent(_DATABASE, ("access",), by_result=True),
    "backup.restore": EcsEvent(_DATABASE, ("change",), by_result=True),
    "agent.upgrade": EcsEvent(("package",), ("installation",), "unknown", by_result=True),
    "agent.upgrade_resume": EcsEvent(("package",), ("change",)),
    "agent.connection_replaced": EcsEvent(("network",), ("connection",)),
    # The audit log itself
    "audit.view": EcsEvent(_CONFIG, ("access",)),
    "audit.export": EcsEvent(_CONFIG, ("access",)),
    "audit.purge": EcsEvent(_DATABASE, ("change",)),
    "audit.anchor_recorded": EcsEvent(_DATABASE, ("info",)),
    "audit.outbox_rejected": EcsEvent(_DATABASE, ("error",), "failure"),
    "audit.integrity_check_failed": EcsEvent(_DATABASE, ("error",), "failure"),
    "audit.chain.known_breaks_recorded": EcsEvent(_DATABASE, ("change",)),
}


def _names_a_failure(action: str) -> bool:
    """Whether the action's name says it failed or was refused: a last
    part ending in `_failed` or `_denied`, or being `denied`, `locked_out`
    or a throttle."""
    last = action.rsplit(".", 1)[-1]
    return (
        last.endswith(("_failed", "_denied"))
        or last in ("denied", "locked_out")
        or "throttled" in last
    )


def event_outcome(action: str, result: object = None) -> str:
    """event.outcome of an audit action: `unknown` when ECS_EVENT_MAP
    doesn't have it; otherwise, for an action marked `by_result`, from
    `result` when it is one of SUCCESS_RESULTS or FAILURE_RESULTS; then
    `failure` when the action's name says so, then the map's outcome."""
    entry = ECS_EVENT_MAP.get(action)
    if entry is None:
        return "unknown"
    if entry.by_result:
        if result in SUCCESS_RESULTS:
            return "success"
        if result in FAILURE_RESULTS:
            return "failure"
    if _names_a_failure(action):
        return "failure"
    return entry.outcome


def capture_error(logger, method_name: str, event_dict: dict) -> dict:
    """Before structlog's format_exc_info: keeps the exception's type and
    message as `_error`, which format_exc_info's traceback text loses."""
    exc_info = event_dict.get("exc_info")
    if not exc_info:
        return event_dict
    if isinstance(exc_info, BaseException):
        exc = exc_info
    elif isinstance(exc_info, tuple):
        exc = exc_info[1]
    else:
        exc = sys.exc_info()[1]
    if exc is not None:
        event_dict["_error"] = _error_of(exc)
    return event_dict


def _error_of(exc: BaseException) -> dict:
    kind = type(exc)
    name = kind.__qualname__
    if kind.__module__ != "builtins":
        name = f"{kind.__module__}.{name}"
    return {"type": name, "message": str(exc)}


def drop_ecs_only_fields(logger, method_name: str, event_dict: dict) -> dict:
    """LOG_FORMAT=json: what only to_ecs reads stays out of the line."""
    for name in ECS_ONLY_FIELDS:
        event_dict.pop(name, None)
    return event_dict


def ecs_timestamp(created: float) -> str:
    """`2026-12-05T10:00:00.123Z`: UTC, milliseconds."""
    moment = datetime.fromtimestamp(created, tz=UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _error_fields(event_dict: dict) -> dict | None:
    """error.* from capture_error's `_error` and the traceback text
    format_exc_info left in `exception`. structlog's ProcessorFormatter
    gives a stdlib record's exc_info to the same chain."""
    error = event_dict.pop("_error", None)
    stack_trace = event_dict.pop("exception", None)
    if error is None and stack_trace is None:
        return None
    fields = dict(error or {})
    if stack_trace is not None:
        fields["stack_trace"] = stack_trace
    return fields


def _put(document: dict, path: tuple[str, ...], value) -> None:
    if value is None:
        return
    for name in path[:-1]:
        document = document.setdefault(name, {})
    document[path[-1]] = value


def _audit_fields(document: dict, extra: dict, audit: dict) -> None:
    action = audit.get("action")
    entry = ECS_EVENT_MAP.get(action)
    event = {"kind": "event", "action": action}
    if entry is not None:
        event["category"] = list(entry.category)
        event["type"] = list(entry.type)
    event["outcome"] = event_outcome(action, audit.get("result"))
    if audit.get("reason") is not None:
        event["reason"] = audit["reason"]
    document["event"] = event

    if extra.get("aggregated") is True:
        # A repeat folded out of the audit log (app/auth_events.py) keeps only
        # who and from where: the rest of its fields (a reset request's
        # submitted identifier, say) never reaches an ECS line. LOG_FORMAT=json
        # keeps them, as before.
        _put(document, ("user", "name"), extra.get("username"))
        _put(document, ("source", "ip"), extra.get("client_ip"))
        extra.clear()
        document["perchtail"] = {"aggregated": True}
        return

    user_id = extra.pop("user_id", None)
    _put(document, ("user", "id"), None if user_id is None else str(user_id))
    _put(document, ("user", "name"), extra.pop("username", None))
    _put(document, ("source", "ip"), extra.pop("client_ip", None))
    _put(document, ("user_agent", "original"), audit.get("user_agent"))
    perchtail = document.setdefault("perchtail", {})
    _put(perchtail, ("session_id",), extra.pop("session_id", None))
    _put(perchtail, ("target", "type"), extra.pop("target_type", None))
    _put(perchtail, ("target", "id"), extra.pop("target_id", None))
    _put(perchtail, ("target", "name"), audit.get("target_name"))
    _put(perchtail, ("similar_events_folded",), audit.get("similar_events_folded"))
    _put(perchtail, ("failures_over_limit",), audit.get("failures_over_limit"))
    if not perchtail:
        del document["perchtail"]


def _access_fields(document: dict, extra: dict) -> None:
    """A line of uvicorn's access log, its query already taken out and its
    parts made fields (app.logging_config, AccessLineFilter): the request
    and the response under their ECS names."""
    _put(document, ("http", "request", "method"), extra.pop("method", None))
    _put(document, ("url", "path"), extra.pop("path", None))
    _put(document, ("http", "response", "status_code"), extra.pop("status_code", None))
    _put(document, ("http", "version"), extra.pop("http_version", None))
    _put(document, ("source", "ip"), extra.pop("client_ip", None))


def to_ecs(logger, method_name: str, event_dict: dict) -> dict:
    """The line as an ECS document (see the module's docstring). Runs in
    place of structlog's remove_processors_meta: it reads the LogRecord
    (`_record`) for the time and the logger's name."""
    record = event_dict.pop("_record", None)
    event_dict.pop("_from_structlog", None)
    event_dict.pop("timestamp", None)
    level = event_dict.pop("level", None) or (record.levelname if record else method_name)
    message = event_dict.pop("event", "")

    document: dict = {
        "@timestamp": ecs_timestamp(record.created if record is not None else time.time()),
        "log": {"level": str(level).lower()},
        "message": message if isinstance(message, str) else str(message),
        "ecs": {"version": ECS_VERSION},
        "service": {"name": SERVICE_NAME, "version": APP_VERSION},
    }
    if record is not None:
        document["log"]["logger"] = record.name

    _put(document, ("http", "request", "id"), event_dict.pop("request_id", None))
    _put(document, ("http", "request", "method"), event_dict.pop("http_method", None))
    _put(document, ("url", "path"), event_dict.pop("url_path", None))

    error = _error_fields(event_dict)
    if error:
        document["error"] = error

    audit = event_dict.pop("_audit", None)
    if "message" in event_dict:
        event_dict["detail"] = event_dict.pop("message")
    if isinstance(audit, dict):
        _audit_fields(document, event_dict, audit)
    elif record is not None and record.name == ACCESS_LOGGER:
        _access_fields(document, event_dict)
    if event_dict:
        document.setdefault("perchtail", {}).update(event_dict)
    return document
