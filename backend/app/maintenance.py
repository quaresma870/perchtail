"""Maintenance mode: while it is on, PerchTail answers every request with
503 `maintenance` (Retry-After: 5) except the few below, and its scheduled
jobs are paused, so nothing writes to the database. Signed-in users are
sent to a maintenance page within 10 seconds (the frontend asks
`GET /system/maintenance` in the background).

Two origins share the same page and middleware:

- **manual** (`via` `settings` or `cli`): turned on by a super admin in
  Settings -> Backups and updates (`PUT /system/maintenance`) or with
  `python -m app.maintenance on`, for an upgrade by hand or any other
  intervention. It lives in a marker in DATA_DIR, `maintenance.json`, so it
  outlasts a restart, a container swap and a version change, and it ends
  only when someone turns it off. Nobody signs in while it is on, locally
  or through SSO. When a super admin turned it on in Settings, the marker
  names that session (`session_id`, the AuthSession's id, never its
  token), and only that session can still see the state, make a backup,
  turn it off and sign out; every other session gets 503. Turned on with
  the command, it names no session, so nobody works through the web until
  it is turned off on the host.
- **upgrade** (`via` `upgrade`): in memory only, turned on and off by the
  upgrade flow (`begin_upgrade` / `end_upgrade`, app/upgrade.py); nobody
  signs in while it is on, and only the session that asked for the upgrade
  (the `session_id` of `upgrade-in-progress.json`) can still see its
  progress and cancel it.

Files in DATA_DIR, each with one writer:

- `maintenance.json`, the marker: `{"id", "via", "since"}`, plus
  `session_id` when turned on in Settings, 0600, written
  through a temporary file renamed into place, with a new random id at each
  `on`. Only the command and `PUT /system/maintenance` write or delete it;
  the server never rewrites it, so an `off` is never undone by a write the
  server makes afterwards.
- `maintenance-audit.json`: the server's own record of which markers it has
  audited (`last_started_id`, `last_started_via`, `last_ended_id`, and the
  last 200 `ended_ids`).
- `maintenance-ended.json`: written by the command only, the markers its
  `off` deleted (`{"ended": [{"id", "via", "since", "ended_at"}]}`, the last
  50), so that an `on` and `off` made while the server was stopped, or
  within a second, are still audited.

The audit events (`system.maintenance_started`, `system.maintenance_ended`,
with `via` and `maintenance_id`) are always written by the server, so the
hash chain has a single writer: when it sees a new marker or a marker gone
(at most once a second, from the middleware, and after each PUT), and at
startup for what happened while it was stopped. Before writing an event it
looks for one with the same `maintenance_id`, so a crash between the audit
commit and the state file never duplicates it."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import get_settings
from app.logging_config import get_logger

logger = get_logger(__name__)

MARKER_NAME = "maintenance.json"
AUDIT_STATE_NAME = "maintenance-audit.json"
ENDED_NAME = "maintenance-ended.json"
# Written by the upgrade flow while an upgrade runs (one-click upgrade).
UPGRADE_MARKER_NAME = "upgrade-in-progress.json"

VIA_SETTINGS = "settings"
VIA_CLI = "cli"
VIA_UPGRADE = "upgrade"
_MANUAL = (VIA_SETTINGS, VIA_CLI)

STARTED = "system.maintenance_started"
ENDED = "system.maintenance_ended"

ENDED_KEEP = 50
ENDED_IDS_KEEP = 200
CHECK_SECONDS = 1.0
RETRY_AFTER_SECONDS = 5

ERROR_CODE = "maintenance"
MESSAGE = "PerchTail is under maintenance"


def _data_dir() -> Path:
    return Path(get_settings().data_dir)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _write_private(path: Path, content: dict) -> None:
    """Writes `content` as JSON at path, 0600, through a temporary file
    renamed into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(content))
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise ValueError(f"{path.name} can't be read") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return data


# --- The marker -------------------------------------------------------------


@dataclass(frozen=True)
class Marker:
    id: str
    via: str
    since: str
    # The AuthSession that turned it on in Settings; None from the command.
    session_id: int | None = None


_invalid_logged: set[str] = set()


def read_marker(data_dir: Path | None = None) -> Marker | None:
    """The manual maintenance marker, or None when maintenance is off. A
    marker that can't be read still means maintenance is on: someone meant
    it (logged once as maintenance.marker_invalid)."""
    path = (data_dir or _data_dir()) / MARKER_NAME
    try:
        data = _read_json(path)
    except ValueError as exc:
        try:
            raw = path.read_bytes()
        except OSError:
            raw = str(path).encode()
        marker_id = "invalid-" + sha256(raw).hexdigest()[:24]
        if marker_id not in _invalid_logged:
            _invalid_logged.add(marker_id)
            logger.warning("maintenance.marker_invalid", file=str(path), error=str(exc))
        return Marker(id=marker_id, via=VIA_CLI, since="")
    if data is None:
        return None
    marker_id, via, since = data.get("id"), data.get("via"), data.get("since")
    if not isinstance(marker_id, str) or not marker_id or via not in _MANUAL:
        if path.name not in _invalid_logged:
            _invalid_logged.add(path.name)
            logger.warning("maintenance.marker_invalid", file=str(path), error="unexpected fields")
        return Marker(
            id=marker_id if isinstance(marker_id, str) and marker_id else "invalid",
            via=VIA_CLI,
            since="",
        )
    session_id = data.get("session_id")
    if via != VIA_SETTINGS or not isinstance(session_id, int) or isinstance(session_id, bool):
        session_id = None
    return Marker(
        id=marker_id,
        via=via,
        since=since if isinstance(since, str) else "",
        session_id=session_id,
    )


def write_marker(
    via: str, data_dir: Path | None = None, *, session_id: int | None = None
) -> Marker:
    """Turns manual maintenance on: a new marker with a new id. `session_id`
    is the AuthSession that turned it on in Settings, the only one that
    keeps working while it is on."""
    if via not in _MANUAL:
        raise ValueError(f"via must be one of {', '.join(_MANUAL)}")
    if via != VIA_SETTINGS:
        session_id = None
    marker = Marker(id=secrets.token_hex(16), via=via, since=_now_iso(), session_id=session_id)
    content: dict = {"id": marker.id, "via": marker.via, "since": marker.since}
    if session_id is not None:
        content["session_id"] = session_id
    _write_private((data_dir or _data_dir()) / MARKER_NAME, content)
    return marker


def remove_marker(data_dir: Path | None = None) -> Marker | None:
    """Turns manual maintenance off; returns the marker it removed."""
    directory = data_dir or _data_dir()
    marker = read_marker(directory)
    if marker is None:
        return None
    (directory / MARKER_NAME).unlink(missing_ok=True)
    return marker


def upgrade_marker_present(data_dir: Path | None = None) -> bool:
    return ((data_dir or _data_dir()) / UPGRADE_MARKER_NAME).exists()


def _record_ended_by_command(marker: Marker, data_dir: Path) -> None:
    """The command's own file: the marker its `off` deleted, the last 50."""
    path = data_dir / ENDED_NAME
    try:
        data = _read_json(path) or {}
    except ValueError:
        data = {}
    ended = [entry for entry in data.get("ended", []) if isinstance(entry, dict)]
    ended.append(
        {"id": marker.id, "via": marker.via, "since": marker.since, "ended_at": _now_iso()}
    )
    _write_private(path, {"ended": ended[-ENDED_KEEP:]})


def _ended_by_command(data_dir: Path) -> list[dict]:
    try:
        data = _read_json(data_dir / ENDED_NAME) or {}
    except ValueError as exc:
        logger.warning("maintenance.ended_file_invalid", error=str(exc))
        return []
    return [
        entry
        for entry in data.get("ended", [])
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"]
    ]


# --- The server's audit state -----------------------------------------------


@dataclass
class AuditState:
    last_started_id: str | None = None
    last_started_via: str | None = None
    last_ended_id: str | None = None
    ended_ids: list[str] | None = None

    @classmethod
    def read(cls, data_dir: Path) -> AuditState:
        try:
            data = _read_json(data_dir / AUDIT_STATE_NAME) or {}
        except ValueError as exc:
            logger.warning("maintenance.audit_state_invalid", error=str(exc))
            data = {}
        ended = data.get("ended_ids")
        return cls(
            last_started_id=data.get("last_started_id"),
            last_started_via=data.get("last_started_via"),
            last_ended_id=data.get("last_ended_id"),
            ended_ids=[i for i in ended if isinstance(i, str)] if isinstance(ended, list) else [],
        )

    def write(self, data_dir: Path) -> None:
        _write_private(
            data_dir / AUDIT_STATE_NAME,
            {
                "last_started_id": self.last_started_id,
                "last_started_via": self.last_started_via,
                "last_ended_id": self.last_ended_id,
                "ended_ids": (self.ended_ids or [])[-ENDED_IDS_KEEP:],
            },
        )

    def open_id(self) -> str | None:
        """The id of a maintenance audited as started and not yet ended."""
        if self.last_started_id and self.last_started_id != self.last_ended_id:
            return self.last_started_id
        return None


# For the tests: called between reading the marker and writing the state.
_after_marker_read: Callable[[], None] | None = None


def _already_recorded(session: Session, action: str, maintenance_id: str) -> bool:
    from app.auth.models import AuditLog

    rows = session.exec(
        select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id.desc()).limit(50)
    ).all()
    return any((row.event_metadata or {}).get("maintenance_id") == maintenance_id for row in rows)


def _record(
    session: Session, action: str, *, via: str, maintenance_id: str, user_id: int | None
) -> None:
    """Writes the event unless it is there already (a crash after the audit
    commit and before the state file), and commits."""
    from app.audit import record_audit_event

    if not _already_recorded(session, action, maintenance_id):
        record_audit_event(
            session,
            user_id=user_id,
            action=action,
            metadata={"via": via, "maintenance_id": maintenance_id},
        )
        session.commit()
        logger.info("maintenance.started" if action == STARTED else "maintenance.ended", via=via)


# --- The process's view -----------------------------------------------------


def _signature(path: Path) -> tuple | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    except OSError:
        return ("error",)
    return (info.st_ino, info.st_mtime_ns, info.st_size)


class MaintenanceState:
    """What this process knows: the manual marker, read at most once a
    second, and the upgrade maintenance, in memory."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._checked_at = 0.0
        self._data_dir: Path | None = None
        self._marker: Marker | None = None
        self._seen: tuple | None = None
        self._synced: tuple | None = None
        self._upgrade = False

    def reset(self) -> None:
        """For tests, and a changed DATA_DIR."""
        with self._lock:
            self._checked_at = 0.0
            self._data_dir = None
            self._marker = None
            self._seen = None
            self._synced = None
            self._upgrade = False

    # The upgrade flow's maintenance. Each change pauses or resumes the
    # scheduled jobs here, since sync() only runs when the manual markers
    # change; a manual maintenance that is on keeps them paused.
    def begin_upgrade(self) -> None:
        self._upgrade = True
        apply_to_scheduler(self.is_active())

    def end_upgrade(self) -> None:
        self._upgrade = False
        apply_to_scheduler(self.is_active())

    def _refresh(self) -> None:
        now = time.monotonic()
        directory = _data_dir()
        with self._lock:
            if directory == self._data_dir and now - self._checked_at < CHECK_SECONDS:
                return
            seen = (_signature(directory / MARKER_NAME), _signature(directory / ENDED_NAME))
            if seen != self._seen or directory != self._data_dir:
                self._marker = read_marker(directory)
                self._seen = seen
            self._data_dir = directory
            self._checked_at = now

    def marker(self) -> Marker | None:
        self._refresh()
        return self._marker

    def via(self) -> str | None:
        """`upgrade`, `settings`, `cli`, or None when maintenance is off."""
        if self._upgrade:
            return VIA_UPGRADE
        marker = self.marker()
        return marker.via if marker else None

    def is_active(self) -> bool:
        return self.via() is not None

    def needs_sync(self) -> bool:
        """Whether the marker or the command's file changed since the last
        audit sync."""
        self._refresh()
        return self._seen != self._synced

    def sync(self, *, user_id: int | None = None, via: str | None = None, engine=None) -> None:
        """Audits what changed since the last sync: first the markers the
        command ended (maintenance-ended.json), then the marker itself. A
        started event names the marker's `via`; an ended one `via` (the PUT
        passes `settings`) or `cli`. `user_id` is the super admin of a PUT.
        Then pauses or resumes the scheduled jobs."""
        if engine is None:
            from app.db import engine as default_engine

            engine = default_engine
        directory = _data_dir()
        with self._sync_lock:
            seen = (_signature(directory / MARKER_NAME), _signature(directory / ENDED_NAME))
            state = AuditState.read(directory)
            with Session(engine) as session:
                self._sync_ended_by_command(session, state, directory)
                marker = read_marker(directory)
                if _after_marker_read is not None:
                    _after_marker_read()
                if marker is not None and marker.id != state.last_started_id:
                    open_id = state.open_id()
                    if open_id is not None:
                        # Replaced without an off in between: the old one ended.
                        self._end(session, state, directory, open_id, VIA_CLI, None)
                    _record(
                        session,
                        STARTED,
                        via=marker.via,
                        maintenance_id=marker.id,
                        user_id=user_id if marker.via == VIA_SETTINGS else None,
                    )
                    state.last_started_id = marker.id
                    state.last_started_via = marker.via
                    state.write(directory)
                elif marker is None and state.open_id() is not None:
                    ended_via = via or VIA_CLI
                    self._end(
                        session,
                        state,
                        directory,
                        state.open_id(),
                        ended_via,
                        user_id if ended_via == VIA_SETTINGS else None,
                    )
            with self._lock:
                self._marker = marker
                self._seen = seen
                self._synced = seen
                self._data_dir = directory
                self._checked_at = time.monotonic()
        apply_to_scheduler(self.is_active())

    @staticmethod
    def _end(session, state: AuditState, directory: Path, maintenance_id, via, user_id) -> None:
        _record(session, ENDED, via=via, maintenance_id=maintenance_id, user_id=user_id)
        state.last_ended_id = maintenance_id
        state.ended_ids = [*(state.ended_ids or []), maintenance_id][-ENDED_IDS_KEEP:]
        state.write(directory)

    def _sync_ended_by_command(self, session, state: AuditState, directory: Path) -> None:
        """The markers the command turned off that the server hasn't audited
        as ended yet, in the file's order."""
        for entry in _ended_by_command(directory):
            maintenance_id = entry["id"]
            if maintenance_id in (state.ended_ids or []):
                continue
            if maintenance_id != state.last_started_id:
                open_id = state.open_id()
                if open_id is not None:
                    self._end(session, state, directory, open_id, VIA_CLI, None)
                started_via = entry.get("via") if entry.get("via") in _MANUAL else VIA_CLI
                _record(
                    session, STARTED, via=started_via, maintenance_id=maintenance_id, user_id=None
                )
                state.last_started_id = maintenance_id
                state.last_started_via = started_via
                state.write(directory)
            self._end(session, state, directory, maintenance_id, VIA_CLI, None)


state = MaintenanceState()


def apply_to_scheduler(active: bool) -> None:
    """Scheduled jobs are paused while maintenance is on. APScheduler 3 keeps
    `running` true while paused, so /readyz stays ready."""
    from apscheduler.schedulers.base import STATE_PAUSED, STATE_RUNNING

    from app.scheduler import scheduler

    if active and scheduler.state == STATE_RUNNING:
        scheduler.pause()
        logger.info("maintenance.scheduler_paused")
    elif not active and scheduler.state == STATE_PAUSED:
        scheduler.resume()
        logger.info("maintenance.scheduler_resumed")


# --- The middleware ---------------------------------------------------------

# Always answered: the maintenance page's own question, the probes, and the
# monitoring endpoints (read-only, behind the monitoring token).
_ALWAYS = {
    ("GET", "/system/maintenance"),
    ("GET", "/healthz"),
    ("GET", "/readyz"),
    ("GET", "/metrics"),
    ("GET", "/monitoring/health"),
}
# Upgrade maintenance: what the session that asked for the upgrade can
# still do (see its progress, cancel). Nobody else.
_UPGRADE_SESSION = {
    ("GET", "/auth/me"),
    ("GET", "/system/upgrade"),
    ("POST", "/system/upgrade/cancel"),
}
# Manual maintenance turned on in Settings: what the session that turned it
# on can still do. Nobody signs in, so no other session gets here.
_SUPER_ADMIN = {
    ("GET", "/auth/me"),
    ("GET", "/system/maintenance/admin"),
    ("GET", "/system/update"),
    ("GET", "/system/upgrade"),
    # Its `not_in_maintenance` check says why Upgrade now is refused.
    ("POST", "/system/upgrade/precheck"),
    ("PUT", "/system/maintenance"),
    ("POST", "/system/maintenance/backup"),
    ("POST", "/auth/logout"),
}


def unavailable_response() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": {"message": MESSAGE, "error_code": ERROR_CODE}},
        headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
    )


def unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"message": MESSAGE, "error_code": ERROR_CODE},
        headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
    )


def _frontend_dist() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"


def _is_frontend_file(path: str) -> bool:
    """The built frontend's files, which the maintenance page needs."""
    dist = _frontend_dist()
    if path in ("/", "/index.html"):
        return dist.is_dir()
    relative = path.lstrip("/")
    if not relative or ".." in relative.split("/"):
        return False
    candidate = dist / relative
    try:
        return candidate.resolve().is_relative_to(dist.resolve()) and candidate.is_file()
    except OSError:
        return False


def _session_id_for_token(session: Session, token: str) -> int | None:
    from app.auth.models import AuthSession
    from app.auth.sessions import hash_token

    return session.exec(
        select(AuthSession.id).where(AuthSession.token_hash == hash_token(token))
    ).first()


def _session_that_turned_it_on(request: Request, marker: Marker | None) -> bool:
    """Whether the request comes from the session that turned this manual
    maintenance on in Settings, still valid and still an active super
    admin's. A marker the command wrote names no session: nobody passes."""
    if marker is None:
        return False
    return _is_super_admin_session(request, marker.session_id)


def _session_that_requested_the_upgrade(request: Request) -> bool:
    """Whether the request comes from the session that asked for the
    running upgrade, still valid and still an active super admin's: the
    session the attempt this process drives was asked from (maintenance is
    on from its backup, before the marker is written), or else the
    `session_id` of upgrade-in-progress.json (app/upgrade.py)."""
    from app import upgrade

    progress = upgrade.driver.progress()
    if progress is not None and not progress.done:
        return _is_super_admin_session(request, progress.session_id)
    try:
        marker = upgrade.read_marker()
    except upgrade.InvalidMarkerError:
        return False
    return marker is not None and _is_super_admin_session(request, marker.session_id)


def _is_super_admin_session(request: Request, session_id: int | None) -> bool:
    """Whether the request's session cookie is the AuthSession `session_id`,
    still valid and an active super admin's."""
    from app.api.auth import session_cookie
    from app.auth.sessions import get_user_by_token
    from app.db import engine

    if session_id is None:
        return False
    token = session_cookie(request)
    if not token:
        return False
    with Session(engine) as session:
        if _session_id_for_token(session, token) != session_id:
            return False
        user = get_user_by_token(session, token, count_as_use=False)
        return bool(
            user is not None and user.active and user.role is not None and user.role.is_super_admin
        )


# Requests let through while maintenance was off and not answered yet: the
# one-click upgrade waits for them (up to 30 s) before its backup.
_in_flight = 0
_in_flight_lock = threading.Lock()


def requests_in_flight() -> int:
    return _in_flight


def _count_in_flight(change: int) -> None:
    global _in_flight
    with _in_flight_lock:
        _in_flight += change


class MaintenanceMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if state.needs_sync():
            await run_in_threadpool(state.sync)
        via = state.via()
        if via is None:
            _count_in_flight(1)
            try:
                return await call_next(request)
            finally:
                _count_in_flight(-1)
        method = "GET" if request.method == "HEAD" else request.method
        key = (method, request.url.path)
        if key in _ALWAYS or (method == "GET" and _is_frontend_file(request.url.path)):
            return await call_next(request)
        if (
            via in _MANUAL
            and key in _SUPER_ADMIN
            and await run_in_threadpool(_session_that_turned_it_on, request, state.marker())
        ):
            return await call_next(request)
        if (
            via == VIA_UPGRADE
            and key in _UPGRADE_SESSION
            and await run_in_threadpool(_session_that_requested_the_upgrade, request)
        ):
            return await call_next(request)
        return unavailable_response()


def refuse_sign_in_during_maintenance() -> None:
    """For the local sign-in and the SSO endpoints, first thing: while
    maintenance is on, manual or upgrade, nobody signs in. The answer is the
    same 503 for every name, before the password is checked, the login
    throttle consulted or anything audited. The middleware already refuses
    these requests; this covers maintenance turned on while one was on its
    way."""
    if state.is_active():
        raise unavailable()


# --- The API ----------------------------------------------------------------


class MaintenancePublic(BaseModel):
    active: bool


class MaintenanceAdmin(BaseModel):
    active: bool
    via: str | None
    since: str | None
    upgrade_in_progress: bool


class MaintenanceChange(BaseModel):
    active: bool
    password: str
    code: str | None = None


class Reconfirmation(BaseModel):
    password: str
    code: str | None = None


class MaintenanceBackup(BaseModel):
    file: str


def _admin_status() -> MaintenanceAdmin:
    via = state.via()
    marker = state.marker()
    return MaintenanceAdmin(
        active=via is not None,
        via=via,
        since=(marker.since or None) if marker is not None and via in _MANUAL else None,
        upgrade_in_progress=via == VIA_UPGRADE or upgrade_marker_present(),
    )


def get_maintenance() -> MaintenancePublic:
    """Public: the maintenance page asks it without a session. Opens no
    database session and says nothing but whether maintenance is on."""
    return MaintenancePublic(active=state.is_active())


def _reconfirm(session, user, payload, action: str) -> None:
    from app.api.auth import _require_password_reconfirmation

    _require_password_reconfirmation(
        session,
        user,
        payload.password,
        action=action,
        mfa_code=(payload.code or "") if user.mfa_enabled else None,
    )


def _conflict(code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT, detail={"message": message, "error_code": code}
    )


# Resolved when the router is included (app/main.py), so this module can be
# imported by the command without the API's imports.
def build_router() -> APIRouter:
    from app.api.auth import require_super_admin, session_cookie
    from app.api.routing import ReleasingRoute
    from app.auth.models import User
    from app.db import get_session

    api = APIRouter(prefix="/system/maintenance", tags=["system"], route_class=ReleasingRoute)
    api.add_api_route("", get_maintenance, methods=["GET"], response_model=MaintenancePublic)

    @api.get("/admin", response_model=MaintenanceAdmin)
    def get_maintenance_admin(user: User = Depends(require_super_admin)) -> MaintenanceAdmin:
        return _admin_status()

    @api.put("", response_model=MaintenanceAdmin)
    def change_maintenance(
        payload: MaintenanceChange,
        user: User = Depends(require_super_admin),
        session_token: str | None = Depends(session_cookie),
        session: Session = Depends(get_session),
    ) -> MaintenanceAdmin:
        """Turns manual maintenance on or off, with the password and the
        authentication code. Turned on here, the marker names this session,
        the only one that keeps working until it is off. An upgrade's
        maintenance isn't turned off here."""
        _reconfirm(session, user, payload, "system_maintenance")
        via = state.via()
        if payload.active:
            if via is not None:
                raise _conflict("already_active", "Maintenance mode is already on")
            session_id = _session_id_for_token(session, session_token) if session_token else None
            write_marker(VIA_SETTINGS, session_id=session_id)
        else:
            if via == VIA_UPGRADE or upgrade_marker_present():
                raise _conflict(
                    "upgrade_in_progress", "An upgrade is in progress: it ends maintenance itself"
                )
            if via is None:
                raise _conflict("not_active", "Maintenance mode is off")
            remove_marker()
        user_id = user.id
        session.close()
        state.sync(user_id=user_id, via=VIA_SETTINGS)
        return _admin_status()

    @api.post("/backup", response_model=MaintenanceBackup)
    def maintenance_backup(
        payload: Reconfirmation,
        user: User = Depends(require_super_admin),
        session: Session = Depends(get_session),
    ) -> MaintenanceBackup:
        """A backup made in the server's process during manual maintenance,
        as `python -m app.backup create` would make it."""
        from app.backup import BackupError, create_backup

        _reconfirm(session, user, payload, "system_maintenance_backup")
        if state.via() not in _MANUAL:
            raise _conflict("not_in_maintenance", "Maintenance mode is off")
        session.close()
        try:
            path = create_backup("manual")
        except BackupError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
            ) from None
        return MaintenanceBackup(file=path.name)

    return api


# --- The command ------------------------------------------------------------


def _is_root() -> bool:
    geteuid = getattr(os, "geteuid", None)
    return geteuid is not None and geteuid() == 0


ROOT_REFUSAL = (
    "run it as the perchtail user (docker compose exec -u perchtail ...), so that PerchTail "
    "can read the marker it writes"
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.maintenance",
        description="Turn PerchTail's maintenance mode on or off, or show it "
        "(docs/upgrade.md, Maintenance mode). Works with PerchTail running or stopped.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("on", help="turn maintenance mode on")
    off = commands.add_parser("off", help="turn maintenance mode off")
    off.add_argument(
        "--force",
        action="store_true",
        help="turn the manual maintenance off even while an upgrade is in progress",
    )
    commands.add_parser("status", help="show whether maintenance mode is on (exit 0, 3 or 4)")
    args = parser.parse_args(argv)

    if _is_root():
        print(f"ERROR: refusing to run as root: {ROOT_REFUSAL}", file=sys.stderr)
        return 2

    directory = _data_dir()
    marker = read_marker(directory)
    if args.command == "status":
        if marker is not None:
            print(f"on (via {marker.via}, since {marker.since or 'unknown'})")
            return 0
        if upgrade_marker_present(directory):
            print("on (upgrade in progress)")
            return 3
        print("off")
        return 4
    if args.command == "on":
        if marker is not None:
            print(f"Maintenance mode is already on (via {marker.via}, since {marker.since}).")
            return 0
        written = write_marker(VIA_CLI, directory)
        print(
            f"Maintenance mode is on (since {written.since}). Signed-in users see the "
            "maintenance page within 10 seconds. Turn it off with: python -m app.maintenance off"
        )
        return 0
    if upgrade_marker_present(directory) and not args.force:
        print(
            "ERROR: an upgrade is in progress and ends maintenance itself; --force turns the "
            "manual maintenance off anyway",
            file=sys.stderr,
        )
        return 1
    if marker is None:
        print("Maintenance mode is already off.")
        return 0
    removed = remove_marker(directory)
    if removed is not None:
        _record_ended_by_command(removed, directory)
    print("Maintenance mode is off.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
