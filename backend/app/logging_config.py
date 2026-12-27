import logging
import os
import re
import sys
import threading
from pathlib import Path

import structlog

from app import ecs
from app.config import get_settings
from app.log_rotation import NOISY_THIRD_PARTY_LOGGERS, SizeAndTimeRotatingFileHandler


def configure_logging() -> None:
    settings = get_settings()
    level = getattr(logging, settings.log_level.upper(), logging.INFO)

    Path(settings.log_dir).mkdir(parents=True, exist_ok=True)

    # The same in both formats: loggers cache this chain on first use, and
    # the format only changes the formatter below (app/ecs.py).
    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        ecs.capture_error,
        structlog.processors.format_exc_info,
    ]
    if settings.log_format == "ecs":
        # to_ecs reads the LogRecord, then drops it with the other meta keys.
        final_processors = [ecs.to_ecs]
    else:
        final_processors = [
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            ecs.drop_ecs_only_fields,
        ]

    # Loggers cached on first use keep a reference to the processor list, so
    # calling this again refills that same list instead of handing structlog
    # a new one the cached loggers would never see (the same way
    # structlog.testing.capture_logs swaps processors in place).
    processors = structlog.get_config()["processors"] if structlog.is_configured() else []
    if not isinstance(processors, list):
        processors = []
    processors[:] = [*shared_processors, structlog.stdlib.ProcessorFormatter.wrap_for_formatter]

    structlog.configure(
        processors=processors,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[*final_processors, structlog.processors.JSONRenderer()],
        # ExtraAdder: a stdlib logger's `extra={...}` become JSON fields, so
        # events logged without structlog (app.log_rotation) keep the
        # same `event` + fields shape as everything else.
        foreign_pre_chain=shared_processors + [structlog.stdlib.ExtraAdder(), drop_color_message],
    )

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)

    # Size or midnight, whichever comes first; retention by age and by total
    # size (see app/log_rotation.py).
    file_handler = SizeAndTimeRotatingFileHandler(
        os.path.join(settings.log_dir, "perchtail.log"),
        max_bytes=int(settings.log_max_file_mb * 1024 * 1024),
        retention_days=settings.log_retention_days,
        max_total_bytes=int(settings.log_max_total_mb * 1024 * 1024),
    )
    file_handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers = [stream_handler, file_handler]
    root_logger.setLevel(level)

    # uvicorn configures its loggers with text handlers of their own before
    # the app is imported: they go through the handlers above instead, so
    # their lines are in LOG_FORMAT too, and the access log loses the query
    # string before any handler sees it.
    for name in UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = []
        uvicorn_logger.propagate = True
    access_logger = logging.getLogger(ecs.ACCESS_LOGGER)
    if not any(isinstance(f, AccessLineFilter) for f in access_logger.filters):
        access_logger.addFilter(AccessLineFilter())
    error_logger = logging.getLogger("uvicorn.error")
    if not any(isinstance(f, WebSocketLineFilter) for f in error_logger.filters):
        error_logger.addFilter(WebSocketLineFilter())

    transport_logger = logging.getLogger(PARAMIKO_TRANSPORT_LOGGER)
    if not any(isinstance(f, RefusedAlgorithmsFilter) for f in transport_logger.filters):
        transport_logger.addFilter(RefusedAlgorithmsFilter())

    for name in NOISY_THIRD_PARTY_LOGGERS:
        logging.getLogger(name).setLevel(third_party_level(name, level, settings))
    file_handler.enforce_retention()
    if level < logging.INFO and not settings.log_quiet_third_party:
        get_logger(__name__).warning(
            "logging.third_party_debug",
            message=THIRD_PARTY_DEBUG_WARNING,
        )


PARAMIKO_TRANSPORT_LOGGER = "paramiko.transport"

# What paramiko's transport thread logs, at ERROR and once as the message and
# once as the traceback, when no algorithm the peer offers is accepted
# (`IncompatiblePeer`, or an SSHException with the same text in older versions).
_REFUSED_ALGORITHMS_RE = re.compile(r"Incompatible ssh (?:peer|server) \(no acceptable")


class RefusedAlgorithmsFilter(logging.Filter):
    """On paramiko's transport logger: drops the ERROR lines of a failed
    algorithm negotiation. PerchTail already reports that case itself, as a
    handled error with an actionable message (app/collectors/errors.py).
    Paramiko logs the traceback one line per record, so once the message
    is seen, every ERROR record of the same (transport) thread is dropped
    for a short while. Every other paramiko record passes unchanged."""

    WINDOW_SECONDS = 2.0
    MAX_THREADS = 64

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._until: dict[int, float] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if record.levelno < logging.ERROR:
                return True
            try:
                text = record.getMessage()
            except Exception:
                text = ""
            now = record.created
            with self._lock:
                if _REFUSED_ALGORITHMS_RE.search(text) is not None:
                    for thread, until in list(self._until.items()):
                        if until < now:
                            del self._until[thread]
                    self._until.pop(record.thread, None)
                    while len(self._until) >= self.MAX_THREADS:
                        del self._until[next(iter(self._until))]
                    self._until[record.thread] = now + self.WINDOW_SECONDS
                    return False
                until = self._until.get(record.thread)
                if until is None:
                    return True
                if now <= until:
                    return False
                del self._until[record.thread]
                return True
        except Exception:
            return True


UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", ecs.ACCESS_LOGGER)


class AccessLineFilter(logging.Filter):
    """On uvicorn's access logger, before its record reaches a handler:
    takes the query string out of the request's path, which can carry
    file paths and search text, and gives the line's parts as fields
    (`client_ip`, `method`, `path`, `http_version`, `status_code`), which
    LOG_FORMAT=ecs names as ECS fields (app/ecs.py, `_access_fields`).
    uvicorn logs `'%s - "%s %s HTTP/%s" %d'` with the client's `host:port`,
    the method, the path with its query, the HTTP version and the status."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5:
            return True
        client_addr, method, path, http_version, status_code = args
        path = str(path).split("?", 1)[0]
        record.args = (client_addr, method, path, http_version, status_code)
        record.client_ip = _client_ip(client_addr)
        record.method = method
        record.path = path
        record.http_version = http_version
        record.status_code = status_code
        return True


class WebSocketLineFilter(logging.Filter):
    """On uvicorn's error logger: its WebSocket lines (`'%s - "WebSocket %s"
    [accepted]'`, `403`, `[rejected]`, …) carry the client's `host:port` and
    the path with its query string; the query is taken out before any
    handler sees the record, as on the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if (
            isinstance(record.msg, str)
            and '"WebSocket %s"' in record.msg
            and isinstance(args, tuple)
            and len(args) >= 2
        ):
            record.args = (args[0], str(args[1]).split("?", 1)[0], *args[2:])
        return True


def drop_color_message(logger, method_name: str, event_dict: dict) -> dict:
    """uvicorn gives some lines a `color_message` extra (the same message
    with terminal colour codes) for its own formatter: not a field."""
    event_dict.pop("color_message", None)
    return event_dict


def _client_ip(client_addr) -> str | None:
    """The host of uvicorn's `host:port` (an IPv6 host comes unbracketed)."""
    if not client_addr:
        return None
    host, sep, port = str(client_addr).rpartition(":")
    return host if sep and port.isdigit() else str(client_addr)


THIRD_PARTY_DEBUG_WARNING = (
    "the protocol libraries log at DEBUG: their messages can include what is read from "
    "sources, before redaction, and slow down reads; set LOG_QUIET_THIRD_PARTY=true unless "
    "you are debugging a connection"
)


# At INFO these log every SMB message and every SSH session they close, most
# of an INFO log's lines: kept at WARNING unless PerchTail logs at DEBUG.
QUIET_AT_INFO_LOGGERS = frozenset({"smbprotocol", "spnego", "paramiko"})


def third_party_level(name: str, level: int, settings) -> int:
    """The level of one of NOISY_THIRD_PARTY_LOGGERS for the app's `level`.
    At DEBUG, LOG_QUIET_THIRD_PARTY (true by default) keeps the app's own
    DEBUG detail while capping the protocol libraries at INFO: their DEBUG
    messages can carry what is read from sources, before redaction."""
    if level < logging.INFO:
        return logging.INFO if settings.log_quiet_third_party else logging.NOTSET
    if name in QUIET_AT_INFO_LOGGERS:
        return max(logging.WARNING, level)
    return logging.NOTSET


def get_logger(*args, **kwargs):
    return structlog.get_logger(*args, **kwargs)
