"""One-click server upgrade: the marker a running upgrade leaves in DATA_DIR,
and what each start of PerchTail does with it.

Before the updater stops PerchTail to swap its version, PerchTail makes a
`pre-upgrade` backup and writes `DATA_DIR/upgrade-in-progress.json` (0600,
written through a temporary file renamed into place): the attempt's id, the
versions it goes from and to, the backup's file name and revision, who asked
for it, the id of the AuthSession that asked (never its token) and a
deadline. The marker is how the version that starts next knows what to do:

- **the new version** (`to_version` is this one) starts in upgrade
  maintenance and stays in it until the upgrade ends or the deadline passes;
  past the deadline it leaves maintenance, removes the marker and audits
  `system.upgrade_failed` (`updater_timeout`);
- **the previous version** (`from_version` is this one) is a rollback:
  `python -m app.upgrade_rollback`, run by the image's entrypoint before the
  migrations, restores the backup the marker names (app/upgrade_rollback.py),
  and leaves `upgrade-rolled-back.json` in the restored DATA_DIR for this
  start to audit `system.upgrade_rolled_back`;
- **any other version** removes the marker and audits
  `system.upgrade_failed` (`other_version_started`).

The audit events are written by the server process only, so the hash chain
has a single writer."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlmodel import Session

from app.config import get_settings
from app.logging_config import get_logger
from app.maintenance import UPGRADE_MARKER_NAME, _write_private
from app.version import APP_VERSION

logger = get_logger(__name__)

ROLLED_BACK_NAME = "upgrade-rolled-back.json"
# From the start of the attempt: the new version leaves upgrade maintenance
# by itself once this has passed without the upgrade ending.
DEADLINE = timedelta(minutes=45)
# How often a running new version looks at the marker and the deadline.
WATCH_SECONDS = 5.0

REQUESTED = "system.upgrade_requested"
SUCCEEDED = "system.upgrade_succeeded"
ROLLED_BACK = "system.upgrade_rolled_back"
FAILED = "system.upgrade_failed"


class InvalidMarkerError(ValueError):
    """The marker is there but isn't one this version can read."""


@dataclass(frozen=True)
class UpgradeMarker:
    attempt_id: str
    from_version: str
    to_version: str
    backup: str
    backup_revision: str | None
    requested_by: int | None
    session_id: int | None
    deadline: datetime

    @classmethod
    def from_dict(cls, raw: object) -> UpgradeMarker:
        if not isinstance(raw, dict):
            raise InvalidMarkerError("not a JSON object")
        try:
            values = {
                "attempt_id": _text(raw, "attempt_id"),
                "from_version": _text(raw, "from_version"),
                "to_version": _text(raw, "to_version"),
                "backup": _text(raw, "backup"),
                "backup_revision": _optional_text(raw, "backup_revision"),
                "requested_by": _optional_int(raw, "requested_by"),
                "session_id": _optional_int(raw, "session_id"),
                "deadline": _deadline(raw),
            }
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidMarkerError(str(exc)) from None
        if values["from_version"] == values["to_version"]:
            raise InvalidMarkerError("from_version and to_version are the same")
        if (
            "/" in values["backup"]
            or "\\" in values["backup"]
            or values["backup"] in ("", ".", "..")
        ):
            raise InvalidMarkerError("backup must be a file name")
        return cls(**values)

    def to_dict(self) -> dict:
        values = asdict(self)
        values["deadline"] = self.deadline.isoformat(timespec="seconds")
        return values


def _text(raw: dict, key: str) -> str:
    value = raw[key]
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _optional_text(raw: dict, key: str) -> str | None:
    value = raw.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value


def _optional_int(raw: dict, key: str) -> int | None:
    value = raw.get(key)
    if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
        raise ValueError(f"{key} must be an integer")
    return value


def _deadline(raw: dict) -> datetime:
    value = datetime.fromisoformat(_text(raw, "deadline"))
    if value.tzinfo is None:
        raise ValueError("deadline must carry a time zone")
    return value


def _data_dir(data_dir: Path | None = None) -> Path:
    return Path(data_dir) if data_dir is not None else Path(get_settings().data_dir)


def marker_path(data_dir: Path | None = None) -> Path:
    return _data_dir(data_dir) / UPGRADE_MARKER_NAME


def read_marker(data_dir: Path | None = None) -> UpgradeMarker | None:
    """The marker, None when there is none. Raises InvalidMarkerError when
    it is there but can't be read."""
    path = marker_path(data_dir)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise InvalidMarkerError(f"can't read it: {exc.strerror}") from None
    try:
        raw = json.loads(text)
    except ValueError:
        raise InvalidMarkerError("not JSON") from None
    return UpgradeMarker.from_dict(raw)


def write_marker(marker: UpgradeMarker, data_dir: Path | None = None) -> Path:
    path = marker_path(data_dir)
    _write_private(path, marker.to_dict())
    return path


def remove_marker(data_dir: Path | None = None) -> None:
    marker_path(data_dir).unlink(missing_ok=True)


def new_deadline(now: datetime | None = None) -> datetime:
    return (now or datetime.now(UTC)) + DEADLINE


# --- The rolled-back note -----------------------------------------------------


def write_rolled_back(marker: UpgradeMarker, data_dir: Path | None = None) -> Path:
    """Written by `python -m app.upgrade_rollback` into the restored DATA_DIR,
    for the start that follows to audit."""
    path = _data_dir(data_dir) / ROLLED_BACK_NAME
    content = {
        "attempt_id": marker.attempt_id,
        "from_version": marker.from_version,
        "to_version": marker.to_version,
        "requested_by": marker.requested_by,
        "backup": marker.backup,
        "restored_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    _write_private(path, content)
    return path


def _read_rolled_back(data_dir: Path) -> dict | None:
    path = data_dir / ROLLED_BACK_NAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


# --- At startup and while running ---------------------------------------------


def _record(session: Session, action: str, metadata: dict) -> None:
    from app.audit import record_audit_event

    record_audit_event(
        session, user_id=None, action=action, target_type="system", metadata=metadata
    )


def _failed(session: Session, marker: UpgradeMarker | None, reason: str) -> None:
    _record(
        session,
        FAILED,
        {
            "from_version": marker.from_version if marker else None,
            "to_version": marker.to_version if marker else None,
            "attempt_id": marker.attempt_id if marker else None,
            "requested_by": marker.requested_by if marker else None,
            "reason": reason,
        },
    )


ROLLBACK_REASONS = ("start_failed", "not_ready", "version_mismatch")


def rollback_reason(marker_attempt_id: str | None) -> str:
    """Why the updater rolled back, asked of the updater: `start_failed`,
    `not_ready` or `version_mismatch`; `unknown` when it doesn't say (no
    updater configured, no answer, or another attempt)."""
    updater = updater_client()
    if updater is None or marker_attempt_id is None:
        return "unknown"
    try:
        attempt = updater.status().attempt
    except UpdaterError:
        return "unknown"
    if attempt is None or attempt.id != marker_attempt_id or attempt.reason not in ROLLBACK_REASONS:
        return "unknown"
    return attempt.reason


IN_PROGRESS = "in_progress"


class RollbackNotRunError(RuntimeError):
    """The marker says this version is the one to go back to, but the
    backup wasn't restored: `python -m app.upgrade_rollback` must run before
    PerchTail starts."""


def at_startup(session: Session, data_dir: Path | None = None, now: datetime | None = None) -> str:
    """Called by the lifespan once the database is up, before the first
    request. Audits a rollback that `python -m app.upgrade_rollback` just
    made, and applies the marker's rules. Commits what it audits. Returns
    `in_progress` when this start is the new version of a running upgrade
    (maintenance is then on), or a short word for what it did."""
    from app.maintenance import state as maintenance_state

    directory = _data_dir(data_dir)
    now = now or datetime.now(UTC)

    rolled_back = _read_rolled_back(directory)
    if rolled_back is not None:
        _record(
            session,
            ROLLED_BACK,
            {
                "from_version": rolled_back.get("from_version"),
                "to_version": rolled_back.get("to_version"),
                "attempt_id": rolled_back.get("attempt_id"),
                "requested_by": rolled_back.get("requested_by"),
                "backup": rolled_back.get("backup"),
                "reason": rollback_reason(rolled_back.get("attempt_id")),
            },
        )
        # The previous version wrote the start of the upgrade maintenance
        # before the backup it was restored from.
        _maintenance_ended(session, rolled_back.get("attempt_id"))
        session.commit()
        (directory / ROLLED_BACK_NAME).unlink(missing_ok=True)
        logger.warning("upgrade.rolled_back", attempt_id=rolled_back.get("attempt_id"))

    try:
        marker = read_marker(directory)
    except InvalidMarkerError as exc:
        aside = directory / f"{UPGRADE_MARKER_NAME}.invalid-{now.strftime('%Y%m%dT%H%M%SZ')}"
        os.replace(marker_path(directory), aside)
        logger.error("upgrade.marker_invalid", error=str(exc), kept_as=aside.name)
        _failed(session, None, "marker_invalid")
        session.commit()
        return "marker_invalid"
    if marker is None:
        return "rolled_back" if rolled_back is not None else "none"

    logger.info(
        "upgrade.marker_found",
        attempt_id=marker.attempt_id,
        from_version=marker.from_version,
        to_version=marker.to_version,
    )
    if marker.to_version == APP_VERSION:
        if now >= marker.deadline:
            remove_marker(directory)
            _failed(session, marker, "updater_timeout")
            _maintenance_ended(session, marker.attempt_id)
            session.commit()
            return "updater_timeout"
        maintenance_state.begin_upgrade()
        return IN_PROGRESS
    if marker.from_version == APP_VERSION:
        logger.critical("upgrade.rollback_not_run", attempt_id=marker.attempt_id)
        raise RollbackNotRunError(
            "an upgrade from this version didn't finish and its backup wasn't restored: run "
            "`python -m app.upgrade_rollback` before starting PerchTail (the image's entrypoint "
            "does), or see Rolling back in docs/upgrade.md"
        )
    remove_marker(directory)
    _failed(session, marker, "other_version_started")
    _maintenance_ended(session, marker.attempt_id)
    session.commit()
    return "other_version_started"


def check_running_upgrade(
    engine, data_dir: Path | None = None, now: datetime | None = None
) -> bool:
    """While the new version waits in upgrade maintenance: ends it when the
    marker is gone, or when the deadline passes (removing the marker and
    auditing `updater_timeout`). Returns whether the upgrade still runs."""
    from app.maintenance import state as maintenance_state

    directory = _data_dir(data_dir)
    now = now or datetime.now(UTC)
    try:
        marker = read_marker(directory)
    except InvalidMarkerError:
        marker = None
    if marker is None or marker.to_version != APP_VERSION:
        maintenance_state.end_upgrade()
        return False
    attempt = _updater_attempt(marker.attempt_id)
    if attempt is not None and attempt.state == SUCCEEDED_STATE:
        finish_succeeded(engine, marker, attempt, directory)
        return False
    if now < marker.deadline:
        return True
    remove_marker(directory)
    with Session(engine) as session:
        _failed(session, marker, "updater_timeout")
        _maintenance_ended(session, marker.attempt_id)
        session.commit()
    maintenance_state.end_upgrade()
    logger.error("upgrade.deadline_passed", attempt_id=marker.attempt_id)
    return False


class UpgradeWatch:
    """A thread of its own (the scheduler is paused during maintenance)
    that calls check_running_upgrade every WATCH_SECONDS until the upgrade
    ends or PerchTail stops."""

    def __init__(self, engine, interval: float = WATCH_SECONDS) -> None:
        self._engine = engine
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="upgrade-watch", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                if not check_running_upgrade(self._engine):
                    return
            except Exception:
                logger.exception("upgrade.watch_failed")

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._interval + 1)


# --- The updater --------------------------------------------------------------

# The oldest updater this version works with, and the fingerprints of
# release keys that were retired: an updater that still trusts one is out of
# date and has to be upgraded by hand.
MIN_UPDATER_VERSION = {"docker": "1.1.0", "kubernetes": "1.1.0"}
RETIRED_RELEASE_KEYS: frozenset[str] = frozenset()
# What the precheck `updater_install_supported` says for each reason the
# updater gives for an install it can't upgrade (`install.reason`).
UNSUPPORTED_INSTALL = {
    "not_helm_managed": (
        "This install wasn't made with Helm: upgrade it as described in the Kubernetes guide."
    ),
    "gitops_managed": "This install is managed by GitOps: upgrade it through your repository.",
    "unsupported_layout": "The updater doesn't recognize this install's layout.",
}
UPDATER_TIMEOUT_SECONDS = 5.0

# The states of an attempt in the updater (docs/updater.md).
PREPARING = "preparing"
READY = "ready"
SWITCHING = "switching"
HEALTH_CHECK = "health_check"
SUCCEEDED_STATE = "succeeded"
ROLLING_BACK = "rolling_back"
ROLLED_BACK_STATE = "rolled_back"
FAILED_STATE = "failed"
CANCELLED = "cancelled"
ACTIVE_STATES = frozenset({PREPARING, READY, SWITCHING, HEALTH_CHECK, ROLLING_BACK})
BEFORE_SWITCH = frozenset({PREPARING, READY})


class UpdaterError(RuntimeError):
    """The updater didn't answer, or refused. `code` is the updater's own
    (`busy`, `not_newer`, `not_final`, `major_change`, `rate_limited`, ...)
    or `unreachable`."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True)
class Attempt:
    id: str
    version: str
    state: str
    step: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    result: str | None = None
    reason: str | None = None
    key: str | None = None

    @classmethod
    def from_dict(cls, raw: object) -> Attempt | None:
        if not isinstance(raw, dict):
            return None
        try:
            return cls(
                id=_text(raw, "id"),
                version=_text(raw, "version"),
                state=_text(raw, "state"),
                step=_optional_text(raw, "step"),
                started_at=_optional_text(raw, "started_at"),
                finished_at=_optional_text(raw, "finished_at"),
                result=_optional_text(raw, "result"),
                reason=_optional_text(raw, "reason"),
                key=_optional_text(raw, "key"),
            )
        except (KeyError, ValueError):
            return None

    def duration_seconds(self) -> int | None:
        try:
            start = datetime.fromisoformat(self.started_at or "")
            end = datetime.fromisoformat(self.finished_at or "")
        except ValueError:
            return None
        return max(0, int((end - start).total_seconds()))


@dataclass(frozen=True)
class UpdaterStatus:
    updater_version: str
    backend: str
    current_version: str | None
    current_digest: str | None
    keys: tuple[str, ...]
    attempts_left_24h: int | None
    attempt: Attempt | None
    # Whether the updater can upgrade this install, and why not (`install` in
    # its status). An updater that doesn't say (the Docker one before 1.1.0's
    # Kubernetes backend) can.
    install_supported: bool = True
    install_reason: str | None = None


def _install_support(raw: object) -> tuple[bool, str | None]:
    """`install` of the updater's status: (supported, reason). Absent means
    supported; present but not understood means it isn't (fail closed)."""
    if raw is None:
        return True, None
    if not isinstance(raw, dict) or not isinstance(raw.get("supported"), bool):
        return False, "unsupported_layout"
    if raw["supported"]:
        return True, None
    reason = raw.get("reason")
    return False, reason if isinstance(reason, str) and reason else "unsupported_layout"


_ATTEMPT_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class UpdaterClient:
    """The updater's API v1 (docs/updater.md): a bearer token, JSON both
    ways, no redirects followed. PerchTail only ever sends a version."""

    def __init__(self, url: str, token: str, *, transport=None) -> None:
        self._url = url.rstrip("/")
        self._token = token
        self._transport = transport

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        import httpx

        try:
            with httpx.Client(
                timeout=UPDATER_TIMEOUT_SECONDS,
                follow_redirects=False,
                transport=self._transport,
            ) as http:
                response = http.request(
                    method,
                    self._url + path,
                    json=body,
                    headers={"Authorization": f"Bearer {self._token}"},
                )
        except httpx.HTTPError as exc:
            raise UpdaterError("unreachable", type(exc).__name__) from None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code >= 400:
            code = payload.get("error") if isinstance(payload, dict) else None
            raise UpdaterError(
                code if isinstance(code, str) and code else f"http_{response.status_code}"
            )
        if not isinstance(payload, dict):
            raise UpdaterError("invalid_answer")
        return payload

    def status(self) -> UpdaterStatus:
        raw = self._request("GET", "/v1/status")
        try:
            keys = raw.get("keys") or []
            left = raw.get("attempts_left_24h")
            install_supported, install_reason = _install_support(raw.get("install"))
            return UpdaterStatus(
                updater_version=_text(raw, "updater_version"),
                backend=_text(raw, "backend"),
                current_version=_optional_text(raw, "current_version"),
                current_digest=_optional_text(raw, "current_digest"),
                keys=tuple(str(key) for key in keys) if isinstance(keys, list) else (),
                attempts_left_24h=left if isinstance(left, int) else None,
                attempt=Attempt.from_dict(raw.get("attempt")),
                install_supported=install_supported,
                install_reason=install_reason,
            )
        except (KeyError, ValueError):
            raise UpdaterError("invalid_answer") from None

    def start(self, version: str) -> str:
        raw = self._request("POST", "/v1/upgrades", {"version": version})
        attempt_id = raw.get("id")
        # It goes into the path of the switch and the cancel: only the
        # updater's own format, a lowercase UUID, is taken.
        if not isinstance(attempt_id, str) or not _ATTEMPT_ID.fullmatch(attempt_id):
            raise UpdaterError("invalid_answer")
        return attempt_id

    def switch(self, attempt_id: str) -> None:
        self._request("POST", f"/v1/upgrades/{attempt_id}/switch")

    def cancel(self, attempt_id: str) -> None:
        self._request("POST", f"/v1/upgrades/{attempt_id}/cancel")


def updater_client() -> UpdaterClient | None:
    """The configured updater, or None without UPDATER_URL."""
    settings = get_settings()
    if not settings.updater_url:
        return None
    return UpdaterClient(settings.updater_url, settings.updater_token)


def _updater_attempt(attempt_id: str) -> Attempt | None:
    updater = updater_client()
    if updater is None:
        return None
    try:
        attempt = updater.status().attempt
    except UpdaterError:
        return None
    return attempt if attempt is not None and attempt.id == attempt_id else None


def updater_out_of_date(status: UpdaterStatus) -> bool:
    from app.versions import is_newer, parse_version

    if parse_version(status.updater_version) is None:
        return True
    minimum = MIN_UPDATER_VERSION.get(status.backend, MIN_UPDATER_VERSION["docker"])
    if is_newer(minimum, status.updater_version):
        return True
    return any(key in RETIRED_RELEASE_KEYS for key in status.keys)


# --- Opt-in -------------------------------------------------------------------


@dataclass(frozen=True)
class OptIn:
    configured: bool  # UPDATER_URL is set
    enabled: bool  # the switch under Backups and updates
    locked: bool  # ONE_CLICK_UPGRADE=off

    @property
    def complete(self) -> bool:
        return self.configured and self.enabled and not self.locked


def opt_in(session: Session) -> OptIn:
    from app import system_settings

    settings = get_settings()
    return OptIn(
        configured=bool(settings.updater_url),
        enabled=system_settings.get_bool(session, "one_click_upgrade_enabled"),
        locked=settings.one_click_upgrade == "off",
    )


def opt_in_locked() -> bool:
    """ONE_CLICK_UPGRADE=off: turned off from outside the portal."""
    return get_settings().one_click_upgrade == "off"


# --- Prechecks ----------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    id: str
    ok: bool
    text: str


def _free_bytes(path: Path) -> int | None:
    import shutil

    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return None


def _database_size(session: Session) -> int | None:
    from app.api.monitoring import _database_size as database_size

    return database_size(session)[0]


def _last_backup_size() -> int:
    from app.backup import list_backups

    backups = list_backups()
    return backups[0].size_bytes if backups else 0


def _same_major(version: str) -> bool:
    from app.versions import parse_version

    target, current = parse_version(version), parse_version(APP_VERSION)
    return target is not None and current is not None and target[0] == current[0]


def prechecks(
    session: Session, version: str, status: UpdaterStatus | None, error: UpdaterError | None
) -> list[Check]:
    """Every precheck, in order, with a stable id and the text the dialog
    shows. `status` is the updater's answer, or None with the `error` it
    gave instead."""
    from app import update_check
    from app.auth.models import AuditChainState
    from app.backup import RESTORE_MARKER
    from app.db import sqlite_file
    from app.maintenance import state as maintenance_state
    from app.versions import is_final, is_newer

    checks: list[Check] = []
    choice = opt_in(session)
    if choice.complete:
        checks.append(Check("enabled", True, "The one-click upgrade is turned on."))
    elif not choice.configured:
        checks.append(Check("enabled", False, "No updater is set up (UPDATER_URL)."))
    elif choice.locked:
        checks.append(
            Check("enabled", False, "Turned off by the ONE_CLICK_UPGRADE setting on the server.")
        )
    else:
        checks.append(Check("enabled", False, "The one-click upgrade is turned off."))

    install = update_check.install_method()
    if status is None:
        reason = error.code if error is not None else "not set up"
        checks.append(Check("updater_reachable", False, f"The updater doesn't answer ({reason})."))
    elif status.backend != install:
        checks.append(
            Check(
                "updater_reachable",
                False,
                f"The updater upgrades {status.backend} installs; this one is {install}.",
            )
        )
    else:
        checks.append(Check("updater_reachable", True, "The updater answers."))
    if status is None:
        # Why is in `updater_reachable`.
        checks.append(Check("updater_version", False, "The updater's version is unknown."))
    elif updater_out_of_date(status):
        checks.append(
            Check(
                "updater_version",
                False,
                "Updater out of date: upgrade it by hand to use Upgrade now.",
            )
        )
    else:
        checks.append(Check("updater_version", True, f"Updater {status.updater_version}."))
    if status is None:
        checks.append(
            Check("updater_install_supported", False, "Unknown: the updater doesn't answer.")
        )
    elif status.install_supported and not status.current_version:
        # The updater reads the running version from the image, never from
        # PerchTail, and refuses every upgrade when it can't (current_unknown).
        checks.append(
            Check(
                "updater_install_supported",
                False,
                "The updater can't tell which version this install runs: upgrade it by hand.",
            )
        )
    elif status.install_supported:
        checks.append(
            Check("updater_install_supported", True, "The updater supports this install.")
        )
    else:
        checks.append(
            Check(
                "updater_install_supported",
                False,
                UNSUPPORTED_INSTALL.get(
                    status.install_reason or "",
                    UNSUPPORTED_INSTALL["unsupported_layout"],
                ),
            )
        )
    left = status.attempts_left_24h if status is not None else None
    if left is None:
        checks.append(Check("updater_attempts_left", False, "Unknown: the updater doesn't answer."))
    elif left > 0:
        checks.append(
            Check(
                "updater_attempts_left",
                True,
                f"The updater can start {left} more upgrade(s) today.",
            )
        )
    else:
        checks.append(
            Check(
                "updater_attempts_left",
                False,
                "The updater has started 5 upgrades in the last 24 hours: try again later.",
            )
        )

    latest = update_check.get_state(session).latest_version
    target_ok = (
        version == latest
        and is_final(version)
        and _same_major(version)
        and is_newer(version, APP_VERSION)
    )
    checks.append(
        Check(
            "target_newer",
            target_ok,
            (
                f"{version} is the latest release and newer than {APP_VERSION}."
                if target_ok
                else f"{version} isn't the latest final release of this major version"
                f" newer than {APP_VERSION}."
            ),
        )
    )

    running = (
        driver.running()
        or marker_path().exists()
        or (
            status is not None
            and status.attempt is not None
            and status.attempt.state in ACTIVE_STATES
        )
    )
    checks.append(
        Check(
            "no_attempt_running",
            not running,
            "Another upgrade is in progress." if running else "No other upgrade is in progress.",
        )
    )
    restore_pending = (_data_dir() / RESTORE_MARKER).exists()
    checks.append(
        Check(
            "no_pending_restore",
            not restore_pending,
            (
                "A restore hasn't been recorded yet: restart PerchTail first."
                if restore_pending
                else "No restore is waiting to be recorded."
            ),
        )
    )
    in_maintenance = maintenance_state.is_active()
    checks.append(
        Check(
            "not_in_maintenance",
            not in_maintenance,
            "Maintenance mode is on." if in_maintenance else "Maintenance mode is off.",
        )
    )

    database_size = _database_size(session) or 0
    needed = 2 * max(_last_backup_size(), database_size)
    free = _free_bytes(Path(get_settings().backup_dir))
    space_ok = free is not None and free >= needed
    checks.append(
        Check(
            "backup_space",
            space_ok,
            f"Free space for the backup: {_size(free)} (needs {_size(needed)}).",
        )
    )
    database_file = sqlite_file()
    if database_file is None:
        checks.append(Check("database_space", True, "The database isn't a file on this host."))
    else:
        free = _free_bytes(database_file.parent)
        ok = free is not None and free >= database_size
        checks.append(
            Check(
                "database_space",
                ok,
                f"Free space next to the database: {_size(free)} (needs {_size(database_size)}).",
            )
        )
    chain = session.get(AuditChainState, 1)
    chain_ok = chain is None or chain.status != "broken"
    checks.append(
        Check(
            "audit_chain_ok",
            chain_ok,
            (
                "The last audit chain check passed."
                if chain_ok
                else "The last audit chain check found a break."
            ),
        )
    )
    return checks


def _size(value: int | None) -> str:
    if value is None:
        return "unknown"
    size = float(value)
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def updater_status() -> tuple[UpdaterStatus | None, UpdaterError | None]:
    updater = updater_client()
    if updater is None:
        return None, None
    try:
        return updater.status(), None
    except UpdaterError as exc:
        return None, exc


# --- The flow -----------------------------------------------------------------

POLL_SECONDS = 2.0
# How long requests already running may take to finish once upgrade
# maintenance is on, before the backup starts.
DRAIN_SECONDS = 30.0

# What the session that asked sees, in order.
STEP_CHECKING = "checking"
STEP_DOWNLOADING = "downloading"
STEP_BACKING_UP = "backing_up"
STEP_STOPPING = "stopping"
STEP_STARTING = "starting"
STEP_HEALTH_CHECK = "health_check"
STEP_ROLLING_BACK = "rolling_back"


def _maintenance_started(session: Session, attempt_id: str) -> None:
    from app import maintenance

    maintenance._record(
        session,
        "system.maintenance_started",
        via=maintenance.VIA_UPGRADE,
        maintenance_id=attempt_id,
        user_id=None,
    )


def _maintenance_ended(session: Session, attempt_id: str | None) -> None:
    """Records the end of the attempt's upgrade maintenance, after the event
    that ended the attempt, only when its start was recorded and its end
    wasn't yet (looked up by `maintenance_id`, so a second start or a
    second caller never writes it twice). Doesn't commit: the caller
    commits it with the attempt's end."""
    from app import maintenance
    from app.audit import record_audit_event

    if not attempt_id:
        return
    if not maintenance._already_recorded(session, maintenance.STARTED, attempt_id):
        return
    if maintenance._already_recorded(session, maintenance.ENDED, attempt_id):
        return
    record_audit_event(
        session,
        user_id=None,
        action="system.maintenance_ended",
        metadata={"via": maintenance.VIA_UPGRADE, "maintenance_id": attempt_id},
    )
    logger.info("maintenance.ended", via=maintenance.VIA_UPGRADE)


def _leave_maintenance() -> None:
    from app.maintenance import state as maintenance_state

    # Also resumes the scheduled jobs, unless a manual maintenance is on.
    maintenance_state.end_upgrade()


def finish_succeeded(engine, marker: UpgradeMarker, attempt: Attempt, data_dir=None) -> None:
    """The updater says the attempt succeeded: audits it, removes the
    marker and leaves maintenance. Run by the new version (its UpgradeWatch)."""
    with Session(engine) as session:
        _record(
            session,
            SUCCEEDED,
            {
                "from_version": marker.from_version,
                "to_version": marker.to_version,
                "attempt_id": marker.attempt_id,
                "requested_by": marker.requested_by,
                "backup": marker.backup,
                "key": attempt.key,
                "duration_seconds": attempt.duration_seconds(),
            },
        )
        _maintenance_ended(session, marker.attempt_id)
        session.commit()
        remove_marker(data_dir)
    _leave_maintenance()
    logger.info("upgrade.succeeded", attempt_id=marker.attempt_id, to_version=marker.to_version)


@dataclass
class Progress:
    attempt_id: str
    version: str
    requested_by: int | None
    session_id: int | None
    step: str = STEP_CHECKING
    switched: bool = False
    done: bool = False
    result: str | None = None  # succeeded, rolled_back, failed, cancelled
    reason: str | None = None
    backup: str | None = None


class UpgradeDriver:
    """Runs one attempt from this (the current) version: waits for the
    updater to be ready, turns upgrade maintenance on, makes the backup,
    writes the marker and asks for the switch. A thread of its own, since
    the scheduler is paused during maintenance. Once the switch is asked
    for, the updater stops this process; if this process is still there
    when the attempt ends (the fake updater of the tests never stops it),
    it records the end itself."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._progress: Progress | None = None
        self._thread: threading.Thread | None = None
        # Set to wake the thread early: a cancel, or a stop.
        self._cancel = threading.Event()
        self._stopping = False
        self._cancel_user: int | None = None
        self.poll_seconds = POLL_SECONDS
        self.drain_seconds = DRAIN_SECONDS

    def running(self) -> bool:
        with self._lock:
            return self._progress is not None and not self._progress.done

    def progress(self) -> Progress | None:
        with self._lock:
            return None if self._progress is None else Progress(**asdict(self._progress))

    def stop(self) -> None:
        """At shutdown, and for tests: the thread ends without recording
        anything."""
        self._stopping = True
        self._cancel.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def reset(self) -> None:
        """For tests."""
        self.stop()
        with self._lock:
            self._progress = None
            self._thread = None
        self._cancel = threading.Event()
        self._stopping = False
        self._cancel_user = None

    def start(self, engine, progress: Progress, updater: UpdaterClient) -> None:
        with self._lock:
            self._progress = progress
            self._cancel = threading.Event()
            self._stopping = False
            self._cancel_user = None
            self._thread = threading.Thread(
                target=self._run, args=(engine, updater), name="upgrade-driver", daemon=True
            )
            self._thread.start()

    def cancel(self, updater: UpdaterClient, user_id: int | None) -> bool:
        """Cancels before the switch; False when it is too late."""
        with self._lock:
            progress = self._progress
            if progress is None or progress.done or progress.switched:
                return False
            # Known before the updater is asked: the thread may see the
            # attempt `cancelled` on the updater before this call returns.
            self._cancel_user = user_id
        try:
            updater.cancel(progress.attempt_id)
        except UpdaterError as exc:
            if exc.code in ("not_cancellable", "http_409"):
                with self._lock:
                    if not self._cancel.is_set():
                        self._cancel_user = None
                return False
            # No answer: this side stops anyway, and never asks for the switch.
            logger.warning("upgrade.cancel_failed", error=exc.code)
        with self._lock:
            if self._progress is None or self._progress.switched:
                return False
            self._cancel.set()
        return True

    def _cancelled(self) -> bool:
        return self._cancel.is_set() and not self._stopping

    def _update(self, **changes) -> None:
        with self._lock:
            if self._progress is not None:
                for key, value in changes.items():
                    setattr(self._progress, key, value)

    def _run(self, engine, updater: UpdaterClient) -> None:
        try:
            self._drive(engine, updater)
        except Exception:
            logger.exception("upgrade.driver_failed")
            progress = self.progress()
            if progress is not None and not progress.done:
                self._end(engine, "failed", "internal_error", switched=progress.switched)

    def _drive(self, engine, updater: UpdaterClient) -> None:
        progress = self.progress()
        if progress is None:
            return
        while True:
            if self._stopping:
                return
            if self._cancelled():
                self._end(engine, "cancelled", "cancelled", user_id=self._cancel_user)
                return
            try:
                attempt = updater.status().attempt
            except UpdaterError:
                attempt = None
            current = self.progress()
            if attempt is not None and attempt.id == progress.attempt_id:
                if not current.switched:
                    if attempt.state == PREPARING:
                        step = STEP_DOWNLOADING if attempt.step == "download" else STEP_CHECKING
                        self._update(step=step)
                    elif attempt.state == READY:
                        if not self._prepare_and_switch(engine, updater, progress):
                            return
                    elif attempt.state in (FAILED_STATE, CANCELLED):
                        cancelled = attempt.state == CANCELLED
                        self._end(
                            engine,
                            "cancelled" if cancelled else "failed",
                            attempt.reason or attempt.state,
                            # The updater may report the cancel before this
                            # thread sees it asked for: it is still theirs.
                            user_id=self._cancel_user if cancelled else None,
                        )
                        return
                else:
                    if attempt.state == SWITCHING:
                        step = STEP_STARTING if attempt.step == "start" else STEP_STOPPING
                        self._update(step=step)
                    elif attempt.state == HEALTH_CHECK:
                        self._update(step=STEP_HEALTH_CHECK)
                    elif attempt.state == ROLLING_BACK:
                        self._update(step=STEP_ROLLING_BACK)
                    elif attempt.state == SUCCEEDED_STATE:
                        marker = read_marker()
                        if marker is not None:
                            finish_succeeded(engine, marker, attempt)
                        self._update(done=True, result="succeeded")
                        return
                    elif attempt.state == ROLLED_BACK_STATE:
                        self._end(
                            engine,
                            "rolled_back",
                            attempt.reason if attempt.reason in ROLLBACK_REASONS else "unknown",
                            switched=True,
                        )
                        return
                    elif attempt.state in (FAILED_STATE, CANCELLED):
                        self._end(engine, "failed", attempt.reason or "failed", switched=True)
                        return
            if self._cancel.wait(self.poll_seconds):
                continue

    def _drain(self) -> None:
        """Waits up to drain_seconds for the requests that came in before
        maintenance to be answered, or for a cancel."""
        from app.maintenance import requests_in_flight

        deadline = time.monotonic() + self.drain_seconds
        while requests_in_flight() > 0 and time.monotonic() < deadline:
            if self._cancel.wait(0.1):
                return

    def _prepare_and_switch(self, engine, updater: UpdaterClient, progress: Progress) -> bool:
        """Maintenance, backup, marker, switch. False when it ended the attempt."""
        from app.backup import create_backup
        from app.maintenance import state as maintenance_state
        from app.schema_version import database_revision

        self._update(step=STEP_BACKING_UP)
        # Also pauses the scheduled jobs.
        maintenance_state.begin_upgrade()
        with Session(engine) as session:
            _maintenance_started(session, progress.attempt_id)
        self._drain()
        if self._stopping:
            return False
        if self._cancelled():
            self._end(engine, "cancelled", "cancelled", user_id=self._cancel_user)
            return False
        try:
            backup = create_backup("pre-upgrade")
        except Exception as exc:
            logger.error("upgrade.backup_failed", attempt_id=progress.attempt_id, error=str(exc))
            try:
                updater.cancel(progress.attempt_id)
            except UpdaterError:
                pass
            self._end(engine, "failed", "backup_failed")
            return False
        marker = UpgradeMarker(
            attempt_id=progress.attempt_id,
            from_version=APP_VERSION,
            to_version=progress.version,
            backup=backup.name,
            backup_revision=database_revision(engine),
            requested_by=progress.requested_by,
            session_id=progress.session_id,
            deadline=new_deadline(),
        )
        with self._lock:
            # A cancel that came during the backup wins; after this, it is too late.
            cancelled = self._cancel.is_set()
            if not cancelled and self._progress is not None:
                self._progress.backup = backup.name
                self._progress.step = STEP_STOPPING
                self._progress.switched = True
        if cancelled:
            if not self._stopping:
                self._end(engine, "cancelled", "cancelled", user_id=self._cancel_user)
            return False
        write_marker(marker)
        try:
            updater.switch(progress.attempt_id)
        except UpdaterError as exc:
            logger.error("upgrade.switch_refused", attempt_id=progress.attempt_id, error=exc.code)
            remove_marker()
            try:
                updater.cancel(progress.attempt_id)
            except UpdaterError:
                pass
            self._end(engine, "failed", f"switch_{exc.code}")
            return False
        logger.info("upgrade.switch_asked", attempt_id=progress.attempt_id)
        return True

    def _end(
        self,
        engine,
        result: str,
        reason: str,
        *,
        user_id: int | None = None,
        switched: bool = False,
    ) -> None:
        """Records how the attempt ended, removes the marker and leaves
        maintenance. A rolled-back attempt seen by this process means
        nothing was changed under it (only the fake updater does that)."""
        progress = self.progress()
        if progress is None:
            return
        marker = None
        try:
            marker = read_marker()
        except InvalidMarkerError:
            pass
        remove_marker()
        with Session(engine) as session:
            if result == "rolled_back":
                _record(
                    session,
                    ROLLED_BACK,
                    {
                        "from_version": APP_VERSION,
                        "to_version": progress.version,
                        "attempt_id": progress.attempt_id,
                        "requested_by": progress.requested_by,
                        "backup": marker.backup if marker else progress.backup,
                        "reason": reason,
                    },
                )
            else:
                from app.audit import record_audit_event

                record_audit_event(
                    session,
                    user_id=user_id,
                    action=FAILED,
                    target_type="system",
                    metadata={
                        "from_version": APP_VERSION,
                        "to_version": progress.version,
                        "attempt_id": progress.attempt_id,
                        "requested_by": progress.requested_by,
                        "reason": reason,
                    },
                )
            _maintenance_ended(session, progress.attempt_id)
            session.commit()
        _leave_maintenance()
        self._update(done=True, result=result, reason=reason)
        logger.warning(
            "upgrade.ended", attempt_id=progress.attempt_id, result=result, reason=reason
        )


driver = UpgradeDriver()


# --- An attempt left before the switch ------------------------------------------

INTERRUPTED = "interrupted"
# Held by a request from the moment it asks the updater for an attempt until
# its UpgradeDriver runs, so that attempt is never taken for an orphan
# meanwhile. The orphan check only tries it: taken means not an orphan.
request_lock = threading.Lock()
# The orphans this process cancelled: the updater may still show one as it
# was for a moment after accepting the cancel.
_orphans_cancelled: set[str] = set()


def cancel_orphan(session: Session, status: UpdaterStatus | None) -> UpdaterStatus | None:
    """An attempt the updater holds before the switch (`preparing` or
    `ready`) while no UpgradeDriver runs in this process and no marker is
    in DATA_DIR was left behind: PerchTail stopped or restarted between the
    request and the switch, or the cancel after a failed backup didn't
    reach the updater. It is cancelled on the updater and, once the updater
    accepts, audited once as `system.upgrade_failed` (`interrupted`),
    followed by the end of its upgrade maintenance when its start was
    recorded.
    Returns the status as it is now. Ends the session's transaction before
    asking the updater."""
    attempt = status.attempt if status is not None else None
    if attempt is None or attempt.state not in BEFORE_SWITCH:
        return status
    cancelled = replace(status, attempt=replace(attempt, state=CANCELLED))
    if not request_lock.acquire(blocking=False):
        return status
    try:
        if attempt.id in _orphans_cancelled:
            return cancelled
        if driver.running() or marker_path().exists():
            return status
        updater = updater_client()
        if updater is None:
            return status
        from app.db import end_transaction

        end_transaction(session)
        try:
            updater.cancel(attempt.id)
        except UpdaterError as exc:
            logger.info("upgrade.orphan_cancel_refused", attempt_id=attempt.id, error=exc.code)
            return status
        _orphans_cancelled.add(attempt.id)
        _record(
            session,
            FAILED,
            {
                "from_version": APP_VERSION,
                "to_version": attempt.version,
                "attempt_id": attempt.id,
                "requested_by": None,
                "reason": INTERRUPTED,
            },
        )
        # A process stopped during the drain or the backup recorded the
        # upgrade maintenance's start and never its end.
        _maintenance_ended(session, attempt.id)
        session.commit()
    finally:
        request_lock.release()
    logger.warning("upgrade.orphan_cancelled", attempt_id=attempt.id, to_version=attempt.version)
    return cancelled


def last_results(session: Session) -> dict[str, datetime]:
    """When each result last happened, from the audit log: `succeeded`,
    `rolled_back`, `failed`."""
    from sqlalchemy import func
    from sqlmodel import select

    from app.auth.models import AuditLog

    found: dict[str, datetime] = {}
    for result, action in (
        ("succeeded", SUCCEEDED),
        ("rolled_back", ROLLED_BACK),
        ("failed", FAILED),
    ):
        moment = session.exec(
            select(func.max(AuditLog.timestamp)).where(AuditLog.action == action)
        ).one()
        if moment is not None:
            found[result] = moment
    return found


def last_result(session: Session) -> dict | None:
    """The newest upgrade result in the audit log, for the Updates card."""
    from sqlmodel import select

    from app.auth.models import AuditLog

    row = session.exec(
        select(AuditLog)
        .where(AuditLog.action.in_((SUCCEEDED, ROLLED_BACK, FAILED)))
        .order_by(AuditLog.id.desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    metadata = row.event_metadata or {}
    return {
        "result": {SUCCEEDED: "succeeded", ROLLED_BACK: "rolled_back", FAILED: "failed"}[
            row.action
        ],
        "at": row.timestamp,
        "from_version": metadata.get("from_version"),
        "to_version": metadata.get("to_version"),
        "reason": metadata.get("reason"),
    }
