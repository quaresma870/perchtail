"""Temporary access (#247): an admin with `manage_users` gives a user or a
group capabilities on a customer, folder or source until a date and time,
with the reason, and may revoke it before then.

A temporary grant gives nothing once `expires_at` has passed, whether or not
it has been removed (app/auth/rbac.py, `UserAccessLookup` only loads the
ones still running). The `temporary_access_expiry` job deletes the expired
ones every minute, recording `access.expired` for each.

Temporary access is given only while the `temporary_access_enabled` system
setting is on (off by default). Turning it off revokes the running grants the
super admin picks (app/api/system_settings.py, `_revoke_on_disable`); the
others keep giving access until they end, and can still be listed and
revoked: access is resolved without reading the setting.

Authority follows a user's own grants (app/api/groups.py,
app/api/users.py): the user or group within the actor's authority, the
grant within what the actor holds at that scope (never counting the
actor's own temporary grants), checked again once it is added; short of a
super admin, nobody gives or revokes temporary access for themselves or for
a group they are in, nor for an account whose role manages users or roles
(`peer_admin`). Revoking only takes access away."""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlmodel import Session, select

from app import system_settings
from app.api.auth import get_current_active_user
from app.api.groups import (
    OWN_ACCESS_REFUSED,
    is_member,
    require_changed_group_within_authority,
    require_changed_user_within_authority,
    require_grant_within_authority_of,
    require_no_peer_admin_member,
    require_not_own_access,
    require_not_peer_admin,
    validate_grant_scope,
)
from app.api.routing import ReleasingRoute
from app.audit import record_audit_event
from app.audit_labels import scope_name
from app.auth.models import (
    Capability,
    GlobalCapability,
    ScopeType,
    TemporaryGrant,
    User,
    UserGroup,
)
from app.auth.rbac import (
    concealed,
    customer_in_reach,
    folder_in_reach,
    forbidden,
    group_within_authority,
    record_temporary_revoked,
    require_global_capability,
    require_user_within_authority,
    source_in_reach,
    temporary_grant_metadata,
    user_within_authority,
)
from app.db import get_session
from app.logging_config import get_logger
from app.models import Source
from app.timeutils import utcnow

logger = get_logger(__name__)

router = APIRouter(
    prefix="/temporary-access", tags=["temporary-access"], route_class=ReleasingRoute
)

require_manage_users = require_global_capability(
    GlobalCapability.manage_users, get_current_active_user
)

NOT_FOUND = "Temporary access not found"
USER_NOT_FOUND = "User not found"
GROUP_NOT_FOUND = "Group not found"
INACTIVE_USER = "That user is deactivated: temporary access can't be given to them"

GROUP_BEYOND_REASON = "group_beyond_authority"

TEMPORARY_ACCESS_DISABLED = "temporary_access_disabled"
DISABLED_MESSAGE = (
    "Temporary access is turned off. A super admin can turn it on under"
    " Settings → Sign-in security."
)

MAX_REASON_CHARS = 500


class TemporaryAccessCreate(BaseModel):
    """Exactly one of `user_id` and `group_id`."""

    user_id: int | None = None
    group_id: int | None = None
    scope_type: ScopeType
    scope_id: int
    capabilities: list[Capability] = Field(min_length=1)
    # UTC; a time without a zone is taken as UTC.
    expires_at: datetime
    reason: str = Field(max_length=MAX_REASON_CHARS)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("expires_at")
    @classmethod
    def _naive_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            return value.astimezone(UTC).replace(tzinfo=None)
        return value

    @model_validator(mode="after")
    def _one_holder(self):
        if (self.user_id is None) == (self.group_id is None):
            raise ValueError("give exactly one of user_id and group_id")
        return self


class TemporaryAccessPublic(BaseModel):
    id: int
    user_id: int | None
    group_id: int | None
    # The user's username or the group's name.
    holder_name: str | None
    scope_type: ScopeType
    scope_id: int
    scope_name: str | None
    capabilities: list[Capability]
    # Naive UTC, like every other time in the API.
    expires_at: datetime
    reason: str
    created_by_id: int | None
    created_by_name: str | None
    created_at: datetime


def _capability_list(capabilities) -> list[Capability]:
    held = {str(capability) for capability in capabilities or []}
    return [capability for capability in Capability if str(capability) in held]


def _public(session: Session, grant: TemporaryGrant) -> TemporaryAccessPublic:
    if grant.user_id is not None:
        holder = session.get(User, grant.user_id)
        holder_name = holder.username if holder else None
    else:
        group = session.get(UserGroup, grant.group_id)
        holder_name = group.name if group else None
    creator = session.get(User, grant.created_by_id) if grant.created_by_id else None
    return TemporaryAccessPublic(
        id=grant.id,
        user_id=grant.user_id,
        group_id=grant.group_id,
        holder_name=holder_name,
        scope_type=grant.scope_type,
        scope_id=grant.scope_id,
        scope_name=scope_name(session, grant.scope_type, grant.scope_id),
        capabilities=_capability_list(grant.capabilities),
        expires_at=grant.expires_at,
        reason=grant.reason,
        created_by_id=grant.created_by_id,
        created_by_name=creator.username if creator else None,
        created_at=grant.created_at,
    )


def _scope_out_of_reach(session: Session, actor: User, grant: TemporaryGrant) -> str | None:
    """Why the grant's scope is outside the actor's reach, or None."""
    if grant.scope_type == ScopeType.customer:
        reached = customer_in_reach(session, actor, grant.scope_id)
        return None if reached else "customer_out_of_reach"
    if grant.scope_type == ScopeType.folder:
        reached = folder_in_reach(session, actor, grant.scope_id)
        return None if reached else "folder_out_of_reach"
    source = session.get(Source, grant.scope_id)
    if source is None or not source_in_reach(session, actor, source):
        return "source_out_of_reach"
    return None


def _holder_beyond_authority(session: Session, actor: User, grant: TemporaryGrant) -> str | None:
    """Why the user or group holding the grant is beyond the actor's
    authority, or None."""
    if grant.user_id is not None:
        user = session.get(User, grant.user_id)
        if user is not None and not user_within_authority(session, actor, user):
            return "user_beyond_authority"
        return None
    group = session.get(UserGroup, grant.group_id)
    if group is not None and not group_within_authority(session, actor, group):
        return GROUP_BEYOND_REASON
    return None


def _outside_purview(session: Session, actor: User, grant: TemporaryGrant) -> str | None:
    """Why the grant is outside what the actor may see or revoke: its scope out of
    their reach, or its holder beyond their authority. None when within."""
    if actor.role.is_super_admin:
        return None
    return _scope_out_of_reach(session, actor, grant) or _holder_beyond_authority(
        session, actor, grant
    )


def _require_enabled(session: Session, actor: User) -> None:
    """No temporary access is given while the `temporary_access_enabled`
    setting is off: 409 `temporary_access_disabled`, audited as
    `access.denied` with that reason. Listing and revoking go on, and the
    grants already given run to their end."""
    if system_settings.get_bool(session, "temporary_access_enabled"):
        return
    record_audit_event(
        session,
        user_id=actor.id,
        action="access.denied",
        target_type=None,
        target_id=None,
        metadata={"attempted": "POST /temporary-access", "reason": TEMPORARY_ACCESS_DISABLED},
    )
    session.commit()
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={"message": DISABLED_MESSAGE, "error_code": TEMPORARY_ACCESS_DISABLED},
    )


def _require_duration(session: Session, expires_at: datetime, now: datetime) -> None:
    """In the future, and no further than the longest temporary access the
    system settings allow. Refused with 422, not audited: it's a value out of
    range, not a matter of authority."""
    if expires_at <= now:
        raise HTTPException(
            status_code=422,
            detail="The end of temporary access must be in the future",
        )
    max_hours = system_settings.get_int(session, "temporary_access_max_hours")
    if expires_at > now + timedelta(hours=max_hours):
        raise HTTPException(
            status_code=422,
            detail=f"Temporary access can last at most {max_hours} hours",
        )


def _require_user_target(session: Session, actor: User, user_id: int) -> User:
    target = session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=USER_NOT_FOUND)
    require_not_own_access(actor, target.id)
    require_user_within_authority(session, actor, target)
    require_not_peer_admin(actor, target)
    if not target.active:
        raise HTTPException(status_code=422, detail=INACTIVE_USER)
    return target


def _require_group_target(session: Session, actor: User, group_id: int) -> UserGroup:
    group = session.get(UserGroup, group_id)
    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=GROUP_NOT_FOUND)
    if not group_within_authority(session, actor, group):
        # As for an id that doesn't exist, so the group can't be found out.
        raise concealed(GROUP_NOT_FOUND, reason=GROUP_BEYOND_REASON, user=actor)
    if not actor.role.is_super_admin and is_member(session, group.id, actor.id):
        raise forbidden(OWN_ACCESS_REFUSED, reason="own_access", user=actor)
    require_no_peer_admin_member(session, actor, group)
    return group


def _active(session: Session, now: datetime) -> list[TemporaryGrant]:
    return list(
        session.exec(
            select(TemporaryGrant)
            .where(TemporaryGrant.expires_at > now)
            .order_by(TemporaryGrant.expires_at, TemporaryGrant.id)
        ).all()
    )


@router.get("", response_model=list[TemporaryAccessPublic])
def list_temporary_access(
    user: User = Depends(require_manage_users), session: Session = Depends(get_session)
):
    """Every temporary grant that hasn't expired, soonest to end first, that
    is within the reader's purview: its scope within their reach and its
    holder within their authority. A super admin sees them all."""
    grants = [
        grant for grant in _active(session, utcnow()) if not _outside_purview(session, user, grant)
    ]
    return [_public(session, grant) for grant in grants]


@router.post("", response_model=TemporaryAccessPublic, status_code=status.HTTP_201_CREATED)
def create_temporary_access(
    payload: TemporaryAccessCreate,
    user: User = Depends(require_manage_users),
    session: Session = Depends(get_session),
):
    _require_enabled(session, user)
    now = utcnow()
    _require_duration(session, payload.expires_at, now)
    target_user = group = None
    if payload.user_id is not None:
        target_user = _require_user_target(session, user, payload.user_id)
    else:
        group = _require_group_target(session, user, payload.group_id)
    validate_grant_scope(session, user, scope_type=payload.scope_type, scope_id=payload.scope_id)
    # A temporary grant is a principal of its own, with no narrower grant to
    # exempt: compared with what the actor holds at the scope and below it.
    require_grant_within_authority_of(
        session,
        user,
        target=None,
        scope_type=payload.scope_type,
        scope_id=payload.scope_id,
        capabilities=payload.capabilities,
    )
    grant = TemporaryGrant(
        user_id=payload.user_id,
        group_id=payload.group_id,
        scope_type=payload.scope_type,
        scope_id=payload.scope_id,
        capabilities=_capability_list(payload.capabilities),
        expires_at=payload.expires_at,
        reason=payload.reason,
        created_by_id=user.id,
        created_at=now,
    )
    session.add(grant)
    if target_user is not None:
        require_changed_user_within_authority(session, user, target_user)
    else:
        require_changed_group_within_authority(session, user, group)
    metadata = temporary_grant_metadata(grant)
    metadata["reason"] = metadata.pop("grant_reason")
    record_audit_event(
        session,
        user_id=user.id,
        action="access.temporary_granted",
        target_type="temporary_grant",
        target_id=grant.id,
        metadata=metadata,
    )
    session.commit()
    session.refresh(grant)
    return _public(session, grant)


@router.delete("/{temporary_grant_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_temporary_access(
    temporary_grant_id: int,
    user: User = Depends(require_manage_users),
    session: Session = Depends(get_session),
):
    """Ends a temporary grant before it expires (`access.revoked`, reason
    `revoked`). One that has expired already, or is outside the reader's
    purview, answers as if it didn't exist."""
    grant = session.get(TemporaryGrant, temporary_grant_id)
    if grant is None or grant.expires_at <= utcnow():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    hidden = _outside_purview(session, user, grant)
    if hidden:
        raise concealed(NOT_FOUND, reason=hidden, user=user)
    if grant.user_id is not None:
        require_not_own_access(user, grant.user_id)
        holder = session.get(User, grant.user_id)
        if holder is not None:
            require_not_peer_admin(user, holder)
    else:
        if not user.role.is_super_admin and is_member(session, grant.group_id, user.id):
            raise forbidden(OWN_ACCESS_REFUSED, reason="own_access", user=user)
        group = session.get(UserGroup, grant.group_id)
        if group is not None:
            require_no_peer_admin_member(session, user, group)
    record_temporary_revoked(session, actor_user_id=user.id, grant=grant, reason="revoked")
    session.delete(grant)
    session.commit()


# --- Expiry (scheduled job) ---------------------------------------------------


def expire_temporary_grants(session: Session, now: datetime | None = None) -> int:
    """Deletes every temporary grant whose time has passed, recording
    `access.expired` (no user) for each in the same transaction. They gave
    nothing already (the access checks ignore them); this only removes them
    and leaves the trace. Running it again finds nothing more to do."""
    now = now or utcnow()
    expired = session.exec(
        select(TemporaryGrant)
        .where(TemporaryGrant.expires_at <= now)
        .order_by(TemporaryGrant.expires_at, TemporaryGrant.id)
    ).all()
    for grant in expired:
        record_audit_event(
            session,
            user_id=None,
            action="access.expired",
            target_type="temporary_grant",
            target_id=grant.id,
            metadata=temporary_grant_metadata(grant),
        )
        session.delete(grant)
    session.commit()
    return len(expired)


def run_temporary_access_expiry() -> None:
    # Deferred like the other jobs: tests point app.db.engine elsewhere.
    from app.db import engine

    with Session(engine) as session:
        count = expire_temporary_grants(session)
    if count:
        logger.info("temporary_access.expired", count=count)


TEMPORARY_ACCESS_EXPIRY_INTERVAL = timedelta(minutes=1)


def register_expiry_job(scheduler) -> None:
    """Registered at startup (app/main.py)."""
    from app.jobs import register

    register(
        scheduler,
        "temporary_access_expiry",
        "Temporary access expiry",
        run_temporary_access_expiry,
        TEMPORARY_ACCESS_EXPIRY_INTERVAL,
    )
