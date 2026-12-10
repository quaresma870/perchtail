import threading
import time
from urllib.parse import urlparse

import re2
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator, model_validator
from sqlmodel import Session, func, select

from app import system_settings
from app.alerts import (
    compile_query,
    folder_subtree,
    forget_alert,
    masked_webhook_url,
    post_webhook,
    set_webhook_url,
    webhook_is_insecure,
    webhook_url,
)
from app.api.auth import get_current_active_user
from app.api.routing import ReleasingRoute
from app.audit import record_audit_event
from app.auth.models import Capability, GlobalCapability, User
from app.auth.rbac import concealed, require_global_capability, visible_source_ids
from app.crypto import encrypt_secret
from app.db import get_session
from app.models import Alert, Customer, Folder, Source
from app.password_reset_limits import SlidingWindow
from app.timeutils import utcnow
from app.webhook_safety import UnsafeWebhookURLError, assert_webhook_url_is_safe

require_manage_alerts = require_global_capability(
    GlobalCapability.manage_alerts, get_current_active_user
)

router = APIRouter(prefix="/alerts", tags=["alerts"], route_class=ReleasingRoute)

_SCOPE_FIELDS = ("source_id", "folder_id", "customer_id")

# The most alerts one account can own: each one is evaluated on every pass,
# against every file of its scope.
MAX_ALERTS_PER_OWNER = 100


class AlertPublic(BaseModel):
    id: int
    name: str
    query: str
    regex: bool
    source_id: int | None
    folder_id: int | None
    customer_id: int | None
    file_glob: str
    # The URL itself is never returned: only its scheme, host and port.
    webhook_url_masked: str
    # The URL is plain http:// (saved before https:// was required): it
    # still works, and the list says it isn't encrypted.
    webhook_insecure: bool
    enabled: bool
    last_checked_at: str | None
    last_fired_at: str | None
    failed_deliveries: int
    last_error: str | None

    @classmethod
    def from_model(cls, alert: Alert) -> "AlertPublic":
        return cls(
            id=alert.id,
            name=alert.name,
            query=alert.query,
            regex=alert.regex,
            source_id=alert.source_id,
            folder_id=alert.folder_id,
            customer_id=alert.customer_id,
            file_glob=alert.file_glob,
            webhook_url_masked=masked_webhook_url(webhook_url(alert)),
            webhook_insecure=webhook_is_insecure(webhook_url(alert)),
            enabled=alert.enabled,
            last_checked_at=alert.last_checked_at.isoformat() if alert.last_checked_at else None,
            last_fired_at=alert.last_fired_at.isoformat() if alert.last_fired_at else None,
            failed_deliveries=alert.failed_deliveries,
            last_error=alert.last_error,
        )


def _check_webhook_url(v: str) -> str:
    # https:// only: the calls carry matched log lines, and often a secret
    # in the URL itself.
    if not v.startswith("https://"):
        raise ValueError("webhook_url must be an https:// URL")
    try:
        assert_webhook_url_is_safe(v)
    except UnsafeWebhookURLError as exc:
        raise ValueError(str(exc)) from exc
    return v


def _check_scope(values: dict) -> None:
    if sum(1 for key in _SCOPE_FIELDS if values.get(key) is not None) > 1:
        raise ValueError("an alert is scoped to one source, folder or customer at most")


class AlertCreate(BaseModel):
    name: str
    query: str
    regex: bool = False
    source_id: int | None = None
    folder_id: int | None = None
    customer_id: int | None = None
    file_glob: str = "**/*.log"
    webhook_url: str
    enabled: bool = True

    @field_validator("webhook_url")
    @classmethod
    def _webhook_url_is_http(cls, v: str) -> str:
        return _check_webhook_url(v)

    @model_validator(mode="after")
    def _one_scope(self) -> "AlertCreate":
        _check_scope(self.model_dump())
        if not self.query.strip():
            raise ValueError("query must not be empty")
        if not self.file_glob.strip():
            raise ValueError("file_glob must not be empty")
        return self


class AlertUpdate(BaseModel):
    name: str | None = None
    query: str | None = None
    regex: bool | None = None
    source_id: int | None = None
    folder_id: int | None = None
    customer_id: int | None = None
    file_glob: str | None = None
    webhook_url: str | None = None
    enabled: bool | None = None

    @field_validator("webhook_url")
    @classmethod
    def _webhook_url_is_http(cls, v: str | None) -> str | None:
        return v if v is None else _check_webhook_url(v)

    @model_validator(mode="after")
    def _one_scope(self) -> "AlertUpdate":
        _check_scope(self.model_dump())
        return self


def _require_valid_query(query: str, regex: bool) -> None:
    try:
        compile_query(query, regex)
    except re2.error as exc:
        reason = exc.args[0] if exc.args else exc
        if isinstance(reason, bytes):
            reason = reason.decode("utf-8", errors="replace")
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid regex (alerts use RE2: no backreferences or lookaround): {reason}",
        ) from exc


def _require_scope_allowed(session: Session, user: User, alert: Alert) -> None:
    """An alert can only point at a source, folder or customer that exists
    and that the owner can reach -- checked again at every pass (see
    app.alerts), and up front here so nobody sets one up on something they
    have no business watching. One the owner can't watch is answered
    exactly like one that doesn't exist (and the refusal is audited), so
    the answer can't tell which ids exist."""
    visible = visible_source_ids(session, user, Capability.view)
    if alert.source_id is not None:
        source = session.get(Source, alert.source_id)
        if source is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found")
        if visible is not None and alert.source_id not in visible:
            raise concealed(
                "Source not found", reason=f"missing_capability:{Capability.view}", user=user
            )
        if source.is_system:
            # Passes never read PerchTail's own logs (see app.alerts). Only
            # a super admin gets here.
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Alerts can't watch PerchTail's own logs",
            )
    for key, model, label in (
        ("folder_id", Folder, "Folder"),
        ("customer_id", Customer, "Customer"),
    ):
        scope_id = getattr(alert, key)
        if scope_id is None:
            continue
        if session.get(model, scope_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{label} not found")
        if visible is not None:
            # A folder covers its subfolders too, like the scope at each pass.
            in_scope = (
                Source.folder_id.in_(folder_subtree(session, scope_id))
                if key == "folder_id"
                else Source.customer_id == scope_id
            )
            reachable = session.exec(
                select(Source.id).where(in_scope, Source.id.in_(visible))
            ).first()
            if reachable is None:
                raise concealed(
                    f"{label} not found",
                    reason=f"missing_capability:{Capability.view}",
                    user=user,
                )


@router.get("", response_model=list[AlertPublic])
def list_alerts(
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    alerts = session.exec(select(Alert).where(Alert.user_id == user.id)).all()
    return [AlertPublic.from_model(a) for a in alerts]


def _require_room_for_another_alert(session: Session, user: User) -> None:
    """422 when the user already owns MAX_ALERTS_PER_OWNER alerts."""
    owned = session.exec(
        select(func.count()).select_from(Alert).where(Alert.user_id == user.id)
    ).one()
    if owned >= MAX_ALERTS_PER_OWNER:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"You already have {MAX_ALERTS_PER_OWNER} alerts, the most an account can "
                "have. Delete one before adding another."
            ),
        )


def _webhook_host(url: str) -> str | None:
    # Only the host goes into the audit log: the path or query string of a
    # webhook URL often carries a secret token.
    return urlparse(url).hostname


def _scope_metadata(alert: Alert) -> dict:
    return {key: getattr(alert, key) for key in _SCOPE_FIELDS if getattr(alert, key) is not None}


@router.post("", response_model=AlertPublic, status_code=status.HTTP_201_CREATED)
def create_alert(
    payload: AlertCreate,
    user: User = Depends(require_manage_alerts),
    session: Session = Depends(get_session),
):
    if refused := _alerts_disabled(session, user, "POST /alerts"):
        return refused
    _require_valid_query(payload.query, payload.regex)
    _require_room_for_another_alert(session, user)
    alert = Alert(
        user_id=user.id,
        created_at=utcnow(),
        webhook_url_encrypted=encrypt_secret(payload.webhook_url),
        **payload.model_dump(exclude={"webhook_url"}),
    )
    _require_scope_allowed(session, user, alert)
    session.add(alert)
    session.flush()
    record_audit_event(
        session,
        user_id=user.id,
        action="alert.create",
        target_type="alert",
        target_id=alert.id,
        metadata={
            "name": alert.name,
            **_scope_metadata(alert),
            "file_glob": alert.file_glob,
            "webhook_host": _webhook_host(payload.webhook_url),
        },
    )
    session.commit()
    session.refresh(alert)
    return AlertPublic.from_model(alert)


ALERTS_DISABLED = "alerts_disabled"
ALERTS_DISABLED_MESSAGE = "Alerts are turned off."


def _alerts_disabled(session: Session, user: User, attempted: str) -> JSONResponse | None:
    """While the `alerts_enabled` system setting is off, alerts aren't
    created, changed or tested: the 409 `alerts_disabled` answer, audited as
    `access.denied` with that reason. None while alerts are on. Listing,
    reading and deleting go on, so alerts can still be cleaned up."""
    if system_settings.get_bool(session, "alerts_enabled"):
        return None
    record_audit_event(
        session,
        user_id=user.id,
        action="access.denied",
        target_type=None,
        target_id=None,
        metadata={"attempted": attempted, "reason": ALERTS_DISABLED},
    )
    session.commit()
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": ALERTS_DISABLED_MESSAGE, "error_code": ALERTS_DISABLED},
    )


ALERT_NOT_FOUND = "Alert not found"


def _get_owned_alert(session: Session, user: User, alert_id: int) -> Alert:
    """Only the owner reaches an alert, a super admin included: it holds the
    owner's webhook URL. Someone else's alert answers exactly like one that
    doesn't exist, and the attempt is audited (`concealed`,
    `alert_not_owned`)."""
    alert = session.get(Alert, alert_id)
    if alert is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ALERT_NOT_FOUND)
    if alert.user_id != user.id:
        raise concealed(ALERT_NOT_FOUND, reason="alert_not_owned", user=user)
    return alert


@router.patch("/{alert_id}", response_model=AlertPublic)
def update_alert(
    alert_id: int,
    payload: AlertUpdate,
    user: User = Depends(require_manage_alerts),
    session: Session = Depends(get_session),
):
    if refused := _alerts_disabled(session, user, "PATCH /alerts/{alert_id}"):
        return refused
    alert = _get_owned_alert(session, user, alert_id)
    changed = payload.model_dump(exclude_unset=True)
    # Leaving the URL out, or sending null, keeps the one stored: the API
    # never returns it, so the web UI can't send it back unchanged.
    new_webhook_url = changed.pop("webhook_url", None)
    if new_webhook_url is not None:
        set_webhook_url(alert, new_webhook_url)
        changed["webhook_url"] = "replaced"
    if any(key in changed for key in _SCOPE_FIELDS):
        # A new scope replaces the old one whole.
        for key in _SCOPE_FIELDS:
            setattr(alert, key, changed.pop(key, None))
        changed["scope"] = _scope_metadata(alert)
    for key, value in changed.items():
        if key not in ("scope", "webhook_url"):
            setattr(alert, key, value)
    _require_valid_query(alert.query, alert.regex)
    _require_scope_allowed(session, user, alert)
    if not alert.query.strip() or not alert.file_glob.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="query and file_glob must not be empty",
        )
    session.add(alert)
    metadata: dict = {"fields": sorted(changed)}
    if "webhook_url" in changed:
        metadata["webhook_host"] = _webhook_host(new_webhook_url)
    record_audit_event(
        session,
        user_id=user.id,
        action="alert.update",
        target_type="alert",
        target_id=alert.id,
        metadata=metadata,
    )
    session.commit()
    session.refresh(alert)
    return AlertPublic.from_model(alert)


@router.delete("/{alert_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_alert(
    alert_id: int,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    alert = _get_owned_alert(session, user, alert_id)
    # Nothing of an alert may outlive it: its file positions and pending
    # deliveries go with it.
    forget_alert(session, alert.id)
    record_audit_event(
        session,
        user_id=user.id,
        action="alert.delete",
        target_type="alert",
        target_id=alert.id,
        metadata={"name": alert.name},
    )
    session.delete(alert)
    session.commit()


class AlertTestResult(BaseModel):
    ok: bool
    error: str | None = None


# Each test makes the server call out, so a user can send at most this many
# in TEST_WINDOW_SECONDS; over it, 429 with Retry-After. In memory and per
# process, like the other request limits.
TEST_CALLS_PER_USER = 5
TEST_WINDOW_SECONDS = 60.0
_test_calls = SlidingWindow(TEST_CALLS_PER_USER, TEST_WINDOW_SECONDS)
_test_calls_lock = threading.Lock()


def reset_test_limit_for_tests() -> None:
    with _test_calls_lock:
        _test_calls.events.clear()


def _require_test_allowed(user: User) -> None:
    with _test_calls_lock:
        wait = _test_calls.hit(str(user.id), time.monotonic())
    if wait is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many webhook tests; try again shortly",
            headers={"Retry-After": str(wait)},
        )


@router.post("/{alert_id}/test", response_model=AlertTestResult)
def test_alert_webhook(
    alert_id: int,
    user: User = Depends(require_manage_alerts),
    session: Session = Depends(get_session),
):
    """Sends one sample call to the alert's webhook, in the same shape as a
    real one, so the owner can check the receiver without waiting for a
    matching line. Limited per user (TEST_CALLS_PER_USER)."""
    if refused := _alerts_disabled(session, user, "POST /alerts/{alert_id}/test"):
        return refused
    alert = _get_owned_alert(session, user, alert_id)
    _require_test_allowed(user)
    error = post_webhook(
        webhook_url(alert),
        {
            "alert_id": alert.id,
            "alert_name": alert.name,
            "query": alert.query,
            "regex": alert.regex,
            "matched_count": 1,
            "test": True,
            "hits": [
                {
                    "source_id": alert.source_id,
                    "source_name": "test",
                    "file_path": "test.log",
                    "offset": 0,
                    "line": f'This is a test notification for alert "{alert.name}".',
                }
            ],
        },
        alert_id=alert.id,
    )
    return AlertTestResult(ok=error is None, error=error)
