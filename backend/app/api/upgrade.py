"""The one-click server upgrade (app/upgrade.py), for super admins: its
state for the Updates card, the prechecks, the request, and the cancel.
Every endpoint answers 409 `disabled` while ONE_CLICK_UPGRADE=off, and the
request needs the password and the authentication code again."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlmodel import Session

from app import update_check, upgrade
from app.api.auth import (
    _require_password_reconfirmation,
    require_super_admin,
    session_cookie,
)
from app.api.routing import ReleasingRoute
from app.audit import record_audit_event
from app.auth.models import User
from app.db import end_transaction, get_session
from app.logging_config import get_logger
from app.version import APP_VERSION

logger = get_logger(__name__)

router = APIRouter(prefix="/system/upgrade", tags=["system"], route_class=ReleasingRoute)


class AttemptPublic(BaseModel):
    attempt_id: str
    version: str
    step: str
    done: bool
    result: str | None
    reason: str | None


class LastResult(BaseModel):
    result: str
    at: datetime
    from_version: str | None
    to_version: str | None
    reason: str | None


class UpgradeStatus(BaseModel):
    running_version: str
    # The three opt-in conditions: an updater (UPDATER_URL), the switch,
    # and no ONE_CLICK_UPGRADE=off.
    configured: bool
    enabled: bool
    locked: bool
    reachable: bool
    updater_version: str | None
    updater_out_of_date: bool
    # The updater upgrades another kind of install than this one.
    backend_mismatch: bool
    # How this server is installed (docker, kubernetes or source), for the
    # texts that point to the right log and guide.
    install_method: str
    attempt: AttemptPublic | None
    last_result: LastResult | None


class CheckPublic(BaseModel):
    id: str
    ok: bool
    text: str


class PrecheckRequest(BaseModel):
    version: str = Field(min_length=1, max_length=64)


class PrecheckResult(BaseModel):
    version: str
    ok: bool
    checks: list[CheckPublic]
    active_sessions: int
    database_size_bytes: int | None


class UpgradeRequest(BaseModel):
    version: str = Field(min_length=1, max_length=64)
    password: str
    code: str | None = None


class UpgradeAccepted(BaseModel):
    attempt_id: str


def _conflict(code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT, detail={"message": message, "error_code": code}
    )


def _not_locked() -> None:
    if upgrade.opt_in_locked():
        raise _conflict("disabled", "Turned off by the ONE_CLICK_UPGRADE setting on the server")


def _attempt() -> AttemptPublic | None:
    progress = upgrade.driver.progress()
    if progress is not None:
        return AttemptPublic(
            attempt_id=progress.attempt_id,
            version=progress.version,
            step=progress.step,
            done=progress.done,
            result=progress.result,
            reason=progress.reason,
        )
    # The new version, waiting in upgrade maintenance for the updater.
    try:
        marker = upgrade.read_marker()
    except upgrade.InvalidMarkerError:
        return None
    if marker is None or marker.to_version != APP_VERSION:
        return None
    return AttemptPublic(
        attempt_id=marker.attempt_id,
        version=marker.to_version,
        step=upgrade.STEP_HEALTH_CHECK,
        done=False,
        result=None,
        reason=None,
    )


@router.get("", response_model=UpgradeStatus)
def get_upgrade_status(
    user: User = Depends(require_super_admin), session: Session = Depends(get_session)
) -> UpgradeStatus:
    choice = upgrade.opt_in(session)
    # No connection held while the updater answers.
    end_transaction(session)
    found, _error = upgrade.updater_status()
    found = upgrade.cancel_orphan(session, found)
    # After the orphan check, so an attempt it just ended shows as failed.
    last = upgrade.last_result(session)
    return UpgradeStatus(
        running_version=APP_VERSION,
        configured=choice.configured,
        enabled=choice.enabled,
        locked=choice.locked,
        reachable=found is not None,
        updater_version=found.updater_version if found else None,
        updater_out_of_date=found is not None and upgrade.updater_out_of_date(found),
        backend_mismatch=found is not None and found.backend != update_check.install_method(),
        install_method=update_check.install_method(),
        attempt=_attempt(),
        last_result=LastResult(**last) if last else None,
    )


def _active_sessions(session: Session) -> int:
    from sqlalchemy import func
    from sqlmodel import select

    from app.auth.models import AuthSession
    from app.timeutils import utcnow

    return session.exec(
        select(func.count()).select_from(AuthSession).where(AuthSession.expires_at > utcnow())
    ).one()


def _precheck(session: Session, version: str) -> PrecheckResult:
    # No connection held while the updater answers; the checks after it
    # read the database in a new, short transaction.
    end_transaction(session)
    found, error = upgrade.updater_status()
    found = upgrade.cancel_orphan(session, found)
    checks = upgrade.prechecks(session, version, found, error)
    return PrecheckResult(
        version=version,
        ok=all(check.ok for check in checks),
        checks=[CheckPublic(id=c.id, ok=c.ok, text=c.text) for c in checks],
        active_sessions=_active_sessions(session),
        database_size_bytes=upgrade._database_size(session),
    )


@router.post("/precheck", response_model=PrecheckResult)
def precheck(
    payload: PrecheckRequest,
    user: User = Depends(require_super_admin),
    session: Session = Depends(get_session),
) -> PrecheckResult:
    _not_locked()
    result = _precheck(session, payload.version)
    if not result.ok:
        logger.info(
            "upgrade.precheck_failed",
            version=payload.version,
            failed=[check.id for check in result.checks if not check.ok],
        )
    return result


@router.post("", response_model=UpgradeAccepted, status_code=status.HTTP_202_ACCEPTED)
def request_upgrade(
    payload: UpgradeRequest,
    user: User = Depends(require_super_admin),
    session_token: str | None = Depends(session_cookie),
    session: Session = Depends(get_session),
) -> UpgradeAccepted:
    """Asks the updater to prepare the version, once the password, the
    code and every precheck pass. The updater is asked first, and
    `system.upgrade_requested` is committed afterwards with the attempt id
    it gave; if that commit fails, the attempt is cancelled on the updater,
    so an upgrade never runs unaudited. A refusal from the updater is
    audited as `system.upgrade_failed`."""
    from app.maintenance import _session_id_for_token

    _not_locked()
    _require_password_reconfirmation(
        session,
        user,
        payload.password,
        action="system_upgrade",
        mfa_code=(payload.code or "") if user.mfa_enabled else None,
    )
    result = _precheck(session, payload.version)
    failed = [check for check in result.checks if not check.ok]
    if failed:
        logger.info(
            "upgrade.precheck_failed", version=payload.version, failed=[c.id for c in failed]
        )
        raise _conflict(failed[0].id, failed[0].text)
    updater = upgrade.updater_client()
    if updater is None:  # the `enabled` precheck needs one
        raise _conflict("enabled", "Upgrade now needs an updater")
    session_id = _session_id_for_token(session, session_token) if session_token else None
    user_id = user.id
    end_transaction(session)
    # Until the driver runs, the attempt isn't taken for an orphan.
    with upgrade.request_lock:
        attempt_id = _start_attempt(session, updater, payload.version, user_id, session_id)
    return UpgradeAccepted(attempt_id=attempt_id)


def _start_attempt(
    session: Session,
    updater: upgrade.UpdaterClient,
    version: str,
    user_id: int | None,
    session_id: int | None,
) -> str:
    try:
        attempt_id = updater.start(version)
    except upgrade.UpdaterError as exc:
        record_audit_event(
            session,
            user_id=user_id,
            action="system.upgrade_failed",
            target_type="system",
            metadata={
                "from_version": APP_VERSION,
                "to_version": version,
                "attempt_id": None,
                "requested_by": user_id,
                "reason": exc.code,
            },
        )
        session.commit()
        raise _conflict(exc.code, f"The updater refused the upgrade: {exc.code}") from None
    record_audit_event(
        session,
        user_id=user_id,
        action="system.upgrade_requested",
        target_type="system",
        metadata={
            "from_version": APP_VERSION,
            "to_version": version,
            "attempt_id": attempt_id,
            "install": update_check.install_method(),
        },
    )
    try:
        session.commit()
    except Exception:
        # Not audited, so not run: the updater drops the attempt.
        try:
            updater.cancel(attempt_id)
        except upgrade.UpdaterError:
            pass
        raise
    logger.info("upgrade.requested", attempt_id=attempt_id, to_version=version)
    from app.db import engine

    upgrade.driver.start(
        engine,
        upgrade.Progress(
            attempt_id=attempt_id,
            version=version,
            requested_by=user_id,
            session_id=session_id,
        ),
        updater,
    )
    return attempt_id


@router.post("/cancel", status_code=status.HTTP_202_ACCEPTED)
def cancel_upgrade(
    user: User = Depends(require_super_admin), session: Session = Depends(get_session)
) -> dict:
    """Cancels the running attempt before PerchTail is stopped; 409
    `too_late` after that, or when nothing runs."""
    _not_locked()
    user_id = user.id
    end_transaction(session)
    updater = upgrade.updater_client()
    if updater is None or not upgrade.driver.cancel(updater, user_id):
        raise _conflict("too_late", "The upgrade can't be cancelled now")
    return {"cancelled": True}
