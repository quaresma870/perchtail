"""App-wide handlers for connector errors: a SourceError becomes its own
status with a message that's safe for anyone who can view the source, and
the underlying detail goes to the log with the request id. Also the
one place every refused permission is audited (access_denied below), and
the safety net that turns a read over MAX_FETCH_MB or MAX_DECOMPRESSED_MB
into its 413 rather than a 500."""

import errno
import inspect

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import request_context
from app.archives import DecompressionLimitError
from app.audit import record_audit_event
from app.auth.rbac import ConcealedDenial, PermissionDenied
from app.collectors.base import (
    CHANGED_DURING_READ,
    INVALID_NAME,
    LINK_TARGET_HIDDEN,
    PATH_TOO_LONG,
    FetchCancelledError,
    FetchTooLargeError,
    PathChangedDuringReadError,
    PathOutsideBaseError,
    SourceError,
    SourceInvalidNameError,
    SourceNotFoundError,
    SourcePathTooLongError,
)
from app.db import get_session
from app.logging_config import get_logger
from app.scratch import ScratchFullError, disk_full_error, is_disk_full

logger = get_logger(__name__)


def not_found_content() -> dict:
    """The body of every 404 about a path of a source that can't be read:
    the one a path that isn't on the source gets (SourceNotFoundError). A
    path the rules hide, a link to a hidden target or out of the base path,
    a folder asked for as a file and an archive member that is hidden or
    missing all get it, so the answer says nothing about what is there."""
    return {
        "detail": SourceNotFoundError.public_message,
        "error_code": SourceNotFoundError.error_code,
    }


def _not_found() -> JSONResponse:
    return JSONResponse(status_code=404, content=not_found_content())


class PathNotFound(StarletteHTTPException):
    """A path the rules hide, or an archive member that is hidden or isn't
    in the archive: answered exactly as a path that isn't on the source
    (not_found_content). Not audited, as a path that isn't there."""

    def __init__(self) -> None:
        super().__init__(status_code=404, detail=SourceNotFoundError.public_message)


# Path parameters that name what a refused request was about, most specific
# first: /sources/{source_id}/rules/{rule_id} is about the rule.
_PATH_TARGETS = (
    ("rule_id", "rule"),
    ("pattern_id", "severity_pattern"),
    ("grant_id", "role_grant"),
    ("group_grant_id", "group_grant"),
    ("user_grant_id", "user_grant"),
    ("temporary_grant_id", "temporary_grant"),
    ("mapping_id", "sso_group_mapping"),
    ("provider_id", "sso_provider"),
    ("alert_id", "alert"),
    ("source_id", "source"),
    ("folder_id", "folder"),
    ("customer_id", "customer"),
    ("role_id", "role"),
    ("user_id", "user"),
    ("group_id", "group"),
)


def _target(path_params: dict) -> tuple[str | None, int | None]:
    for param, target_type in _PATH_TARGETS:
        raw = path_params.get(param)
        if raw is None:
            continue
        try:
            return target_type, int(raw)
        except (TypeError, ValueError):
            return target_type, None
    return None, None


def _reason(exc: StarletteHTTPException) -> str:
    if isinstance(exc, (PermissionDenied, ConcealedDenial)):
        return exc.reason
    detail = exc.detail
    if isinstance(detail, dict):
        detail = detail.get("error_code") or detail.get("message")
    return str(detail)[:200] if detail else "forbidden"


def _request_session(request: Request):
    """A database session the way the request's own endpoints get one, so a
    test that points get_session at its database sees the entry. Returns
    (session, generator to close or None)."""
    provider = request.app.dependency_overrides.get(get_session, get_session)
    value = provider()
    if inspect.isgenerator(value):
        return next(value), value
    return value, None


def _record_denial(
    request: Request,
    exc: StarletteHTTPException | None,
    user_id: int,
    reason: str | None = None,
    extra: dict | None = None,
) -> None:
    route = request.scope.get("route")
    attempted = f"{request.method} {getattr(route, 'path', request.url.path)}"
    target_type, target_id = _target(request.path_params)
    if reason is None:
        reason = _reason(exc) if exc is not None else "forbidden"
    session, generator = _request_session(request)
    try:
        # Whatever the refused request left pending is never committed with
        # the entry.
        session.rollback()
        record_audit_event(
            session,
            user_id=user_id,
            action="access.denied",
            target_type=target_type,
            target_id=target_id,
            metadata={"attempted": attempted, "reason": reason, **(extra or {})},
        )
        session.commit()
    finally:
        if generator is not None:
            generator.close()
    logger.warning(
        "access.denied",
        user_id=user_id,
        attempted=attempted,
        target_type=target_type,
        target_id=target_id,
        reason=reason,
    )


async def access_denied(request: Request, exc: StarletteHTTPException):
    """Every 403 a signed-in user gets is audited as `access.denied`, with
    what was attempted, on what, and why (the why only here: the answer the
    user gets is unchanged). Refusals an endpoint already audited itself
    (the file.*_denied events) aren't written twice. A 403 that isn't a
    permission refusal (the monitoring allowlist, where no user is known; a
    forced password change) isn't recorded. A refusal answered as 404 so
    it doesn't reveal its target (ConcealedDenial) is recorded the same
    way, and so is the 404 of an id that doesn't exist on the routes that
    hide one (rbac.not_found, reason `not_found`), so both do the same work
    before answering; any other 404 isn't. If recording fails, the refusal
    still goes out."""
    if isinstance(exc, PathNotFound):
        return _not_found()
    if exc.status_code == 403 or isinstance(exc, ConcealedDenial):
        context = request_context.current()
        if context is not None and context.user_id is not None and not context.denial_handled:
            try:
                await run_in_threadpool(_record_denial, request, exc, context.user_id)
            except Exception:  # noqa: BLE001 - never turn a 403 into a 500
                logger.exception("access.denied.audit_failed")
    return await http_exception_handler(request, exc)


async def source_error_handler(request: Request, exc: SourceError) -> JSONResponse:
    from app.collectors.agent import AGENT_UPDATE_REQUIRED, AgentUpdateRequiredError

    if isinstance(exc, AgentUpdateRequiredError):
        # Content refused from an agent to update: audited as access.denied
        # with the path asked for, unless the endpoint already recorded it
        # (the file.*_denied events of open, follow and download).
        await _audit_refused_path(request, AGENT_UPDATE_REQUIRED)
    if isinstance(exc, SourcePathTooLongError):
        # A path too long to ask the source about: the same 404 as a
        # missing one, audited as access.denied with its own reason (a
        # listing, say), unless the endpoint already recorded it.
        await _audit_refused_path(request, PATH_TOO_LONG)
    elif isinstance(exc, SourceInvalidNameError):
        # A name the source can't accept, answered as a path that isn't there
        # and audited as access.denied (invalid_name) like the other refused
        # reads, unless the endpoint already recorded it.
        await _audit_refused_path(request, INVALID_NAME)
    logger.warning(
        "source.error",
        error_type=type(exc).__name__,
        status_code=exc.status_code,
        detail=exc.detail,
        path=request.url.path,
    )
    content = {"detail": exc.public_message}
    if exc.error_code:
        content["error_code"] = exc.error_code
    return JSONResponse(status_code=exc.status_code, content=content)


async def path_outside_base(request: Request, exc: PathOutsideBaseError) -> JSONResponse:
    """Same answer as a path that isn't there (not_found_content), so
    nothing about the target leaks; audited as `access.denied`
    (`link_target_hidden`, or `changed_during_read` for a path that changed
    between the rules' check and the read, with the path asked for) unless
    the endpoint already recorded it (the file.*_denied events of open,
    follow and download)."""
    reason = (
        CHANGED_DURING_READ if isinstance(exc, PathChangedDuringReadError) else LINK_TARGET_HIDDEN
    )
    await _audit_refused_path(request, reason)
    return _not_found()


async def _audit_refused_path(request: Request, reason: str) -> None:
    """Records a refused read as `access.denied` with `reason` and the path
    asked for, unless the endpoint already audited it. A failure to record
    never changes the answer."""
    context = request_context.current()
    if context is not None and context.user_id is not None and not context.denial_handled:
        path = request.query_params.get("path")
        extra = {"path": path} if path is not None else None
        try:
            await run_in_threadpool(_record_denial, request, None, context.user_id, reason, extra)
        except Exception:  # noqa: BLE001 - never turn the refusal into a 500
            logger.exception("access.denied.audit_failed")


async def fetch_too_large(request: Request, exc: FetchTooLargeError):
    """A safety net: a read over MAX_FETCH_MB that an endpoint didn't turn
    into its 413 gets the same 413 (app/api/archive.py, _fetch_too_large),
    never a 500."""
    from app.api.archive import _fetch_too_large

    return await http_exception_handler(request, _fetch_too_large(exc))


async def decompression_too_large(request: Request, exc: DecompressionLimitError):
    """A safety net: content over MAX_DECOMPRESSED_MB once decompressed that
    an endpoint didn't turn into its 413 gets the same 413
    (app/api/archive.py, _too_large), never a 500."""
    from app.api.archive import _too_large

    return await http_exception_handler(request, _too_large(exc))


async def scratch_full(request: Request, exc: ScratchFullError) -> JSONResponse:
    # 507 Insufficient Storage: refused before anything was fetched.
    return JSONResponse(
        status_code=507,
        content={"detail": {"message": exc.message, "error_code": exc.reason}},
    )


async def disk_full(request: Request, exc: OSError) -> JSONResponse:
    """Scratch's disk (or quota) filled up while a file was copied,
    extracted, redacted or rebuilt there, after the copy was let start: the
    same 507 as a copy refused before it started, logged as a WARNING
    without a traceback. Any other OSError goes on to the server's error
    handling, as before."""
    if not is_disk_full(exc):
        raise exc
    route = request.scope.get("route")
    logger.warning(
        "scratch.disk_full",
        operation=getattr(route, "name", None),
        source_id=request.path_params.get("source_id"),
        errno=errno.errorcode.get(exc.errno or 0, exc.errno),
    )
    return await scratch_full(request, disk_full_error())


READ_CANCELLED = "read_cancelled"


async def read_cancelled(request: Request, exc: FetchCancelledError) -> JSONResponse:
    # The reader cancelled an /open (app/fetch_control.py): nothing was
    # served, and the viewer, which asked for it, closes what it was opening.
    return JSONResponse(
        status_code=409,
        content={"detail": "The read was cancelled", "error_code": READ_CANCELLED},
    )


_SQLITE_INTEGER_OVERFLOW = "too large to convert to SQLite INTEGER"
# PostgreSQL's numeric_value_out_of_range: its INTEGER columns hold 32 bits.
_POSTGRESQL_OUT_OF_RANGE = "22003"
# psycopg's refusal of text with NUL (0x00), raised before the statement is sent.
_POSTGRESQL_NUL = "cannot contain NUL"


# A unique index refusing a row: SQLite's message, PostgreSQL's unique_violation.
_SQLITE_UNIQUE = "UNIQUE constraint failed: "
_POSTGRESQL_UNIQUE = "23505"


async def unique_conflict(request: Request, exc: IntegrityError) -> JSONResponse:
    # Endpoints check that a name (or a pair) is free before writing it. Two
    # requests doing so at once both pass, and the second one's commit hits
    # the unique index: that is the conflict the check would have answered,
    # not a server error. Any other integrity error is a bug and stays a 500.
    orig = exc.orig
    text = str(orig)
    if getattr(orig, "sqlstate", None) == _POSTGRESQL_UNIQUE:
        constraint = getattr(getattr(orig, "diag", None), "constraint_name", None)
    elif text.startswith(_SQLITE_UNIQUE):
        constraint = text[len(_SQLITE_UNIQUE) :]
    else:
        raise exc
    route = request.scope.get("route")
    # The index's name or its columns, never the values (PostgreSQL's message
    # quotes them).
    logger.warning(
        "api.unique_conflict",
        method=request.method,
        path=getattr(route, "path", None),
        constraint=constraint,
    )
    return JSONResponse(status_code=409, content={"detail": "Already in use"})


async def integer_out_of_range(request: Request, exc: OverflowError) -> JSONResponse:
    # SQLite stores signed 64-bit integers; a larger one in the path or body
    # is invalid input, not a server error. Any other OverflowError
    # is a bug and stays a 500.
    if _SQLITE_INTEGER_OVERFLOW not in str(exc):
        raise exc
    return _out_of_range(request)


async def database_value_out_of_range(request: Request, exc: DataError) -> JSONResponse:
    # The same on PostgreSQL, whose INTEGER columns already refuse a
    # number from 2**31 up: the database answers numeric_value_out_of_range.
    # Text with NUL, which PostgreSQL can't store and psycopg refuses before
    # sending, is invalid input too. Any other data error stays a 500.
    if _POSTGRESQL_NUL in str(exc.orig):
        return _nul_in_text(request)
    if getattr(exc.orig, "sqlstate", None) != _POSTGRESQL_OUT_OF_RANGE:
        raise exc
    return _out_of_range(request)


def _nul_in_text(request: Request) -> JSONResponse:
    route = request.scope.get("route")
    logger.warning(
        "api.nul_in_text",
        method=request.method,
        # The route's template, not the URL: no values from the request.
        path=getattr(route, "path", None),
    )
    return JSONResponse(
        status_code=422, content={"detail": "Text in the request contains a NUL character"}
    )


def _out_of_range(request: Request) -> JSONResponse:
    route = request.scope.get("route")
    logger.warning(
        "api.integer_out_of_range",
        method=request.method,
        # The route's template, not the URL: no values from the request.
        path=getattr(route, "path", None),
    )
    return JSONResponse(
        status_code=422, content={"detail": "A number in the request is out of range"}
    )


DATABASE_BUSY = "database_busy"
# Seconds the client is asked to wait before trying again.
DATABASE_BUSY_RETRY_AFTER = 5


async def database_busy(request: Request, exc: PoolTimeoutError) -> JSONResponse:
    """No database connection came free within the pool's timeout
    (app/db.py, POOL_TIMEOUT_SECONDS): the server is overloaded, not broken,
    so 503 with Retry-After instead of a 500. Logged with the route, never
    the request's body or parameters."""
    route = request.scope.get("route")
    logger.warning(
        "database.pool_exhausted",
        method=request.method,
        path=getattr(route, "path", None) or request.url.path,
    )
    return JSONResponse(
        status_code=503,
        content={
            "detail": {
                "message": "The server is busy. Try again in a few seconds.",
                "error_code": DATABASE_BUSY,
            }
        },
        headers={"Retry-After": str(DATABASE_BUSY_RETRY_AFTER)},
    )


def log_validation_failure(request: Request, exc: RequestValidationError) -> None:
    """One line per request refused as invalid (422): the method, the path,
    the user when the session was already resolved, and where each problem
    was (`loc`), never the values sent."""
    context = request_context.current()
    logger.info(
        "request.validation_failed",
        method=request.method,
        path=request.url.path,
        user_id=context.user_id if context is not None else None,
        fields=[".".join(str(part) for part in error.get("loc", ())) for error in exc.errors()],
    )


def validation_response(exc: RequestValidationError) -> JSONResponse:
    """FastAPI's 422 answer without the `input` of each error: the client
    already has what it sent, and a refused password or token shouldn't
    travel back in the answer."""
    errors = [{k: v for k, v in error.items() if k != "input"} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


async def validation_failed(request: Request, exc: RequestValidationError):
    log_validation_failure(request, exc)
    return validation_response(exc)


def install(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, access_denied)
    app.add_exception_handler(SourceError, source_error_handler)
    app.add_exception_handler(PathOutsideBaseError, path_outside_base)
    app.add_exception_handler(FetchTooLargeError, fetch_too_large)
    app.add_exception_handler(DecompressionLimitError, decompression_too_large)
    app.add_exception_handler(ScratchFullError, scratch_full)
    app.add_exception_handler(OSError, disk_full)
    app.add_exception_handler(FetchCancelledError, read_cancelled)
    app.add_exception_handler(OverflowError, integer_out_of_range)
    app.add_exception_handler(RequestValidationError, validation_failed)
    app.add_exception_handler(DataError, database_value_out_of_range)
    app.add_exception_handler(IntegrityError, unique_conflict)
    app.add_exception_handler(PoolTimeoutError, database_busy)
