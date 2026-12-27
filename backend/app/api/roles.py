from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.api.auth import get_current_active_user
from app.api.routing import ReleasingRoute
from app.api.text_fields import SingleLineText
from app.audit import record_audit_event
from app.audit_labels import audit_labels
from app.auth.models import (
    Capability,
    GlobalCapability,
    Role,
    RoleGrant,
    ScopeType,
    SSOGroupRoleMapping,
    User,
)
from app.auth.rbac import (
    ROLE_NOT_FOUND,
    concealed,
    create_role,
    create_role_grant,
    customer_in_reach,
    folder_in_reach,
    forbidden,
    not_found,
    record_role_created,
    record_role_grant_created,
    require_capabilities_within_authority,
    require_changed_role_within_authority,
    require_global_capability,
    require_grant_within_authority,
    require_not_own_role,
    require_role_within_authority,
    role_within_authority,
    source_in_reach,
)
from app.db import ends_read_transaction, get_session
from app.models import Customer, Folder, Source

router = APIRouter(prefix="/roles", tags=["roles"], route_class=ReleasingRoute)

require_manage = require_global_capability(GlobalCapability.manage_roles, get_current_active_user)


@ends_read_transaction
def require_read(user: User = Depends(get_current_active_user)) -> User:
    # Listing roles/reading one is also needed by the users admin surface
    # (to populate the role picker when assigning a role to a user) and the
    # SSO settings page (to populate the role picker for group-role
    # mappings), so manage_users/manage_sso are accepted here too — only
    # create/update/delete/grants below require manage_roles specifically.
    if (
        user.role.is_super_admin
        or GlobalCapability.manage_roles in user.role.global_capabilities
        or GlobalCapability.manage_users in user.role.global_capabilities
        or GlobalCapability.manage_sso in user.role.global_capabilities
    ):
        return user
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not permitted")


class RolePublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    is_builtin: bool
    is_super_admin: bool
    global_capabilities: list[GlobalCapability]


class RoleCreate(BaseModel):
    name: SingleLineText
    is_super_admin: bool = False
    global_capabilities: list[GlobalCapability] = []


class RoleUpdate(BaseModel):
    name: SingleLineText | None = None
    is_super_admin: bool | None = None
    global_capabilities: list[GlobalCapability] | None = None


class DuplicateRoleRequest(BaseModel):
    name: SingleLineText | None = None


class RoleGrantPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role_id: int
    scope_type: ScopeType
    scope_id: int
    capabilities: list[Capability]


class RoleGrantCreate(BaseModel):
    scope_type: ScopeType
    scope_id: int
    # A grant holds at least one capability: one holding nothing would pass
    # any authority check and widen what the role reaches (rbac.org_reach)
    # while giving nothing.
    capabilities: list[Capability] = Field(min_length=1)


class RoleGrantUpdate(BaseModel):
    capabilities: list[Capability] = Field(min_length=1)


def _require_super_admin_for_super_admin_flag(user: User, is_super_admin: bool) -> None:
    # Only a super-admin can mint or edit another super-admin role — a
    # manage_roles-only admin escalating a role to is_super_admin=True would
    # otherwise be a privilege-escalation path (they could later assign that
    # role to any user, including themselves, via the users API).
    if is_super_admin and not user.role.is_super_admin:
        raise forbidden(
            "Only a super-admin can create or edit a super-admin role",
            reason="super_admin_role",
            user=user,
        )


LAST_SUPER_ADMIN_ROLE_REFUSED = (
    "Cannot remove super-admin from the last role that active super-admins hold"
)


def _require_not_last_super_admin_role(session: Session, role: Role) -> None:
    """Refuses to take is_super_admin off a role while its active users are
    the only active super admins left: the deployment must always keep one."""
    holds_active = session.exec(
        select(User).where(User.role_id == role.id, User.active.is_(True))
    ).first()
    if holds_active is None:
        return
    others = session.exec(
        select(User)
        .join(Role)
        .where(Role.is_super_admin.is_(True), User.active.is_(True), Role.id != role.id)
    ).first()
    if others is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=LAST_SUPER_ADMIN_ROLE_REFUSED
        )


_PEER_ADMIN_CAPABILITIES = (GlobalCapability.manage_users, GlobalCapability.manage_roles)


def manages_users_or_roles(role: Role) -> bool:
    """Whether holding `role` makes an account an admin of others: one only a
    super admin acts on (app/api/groups.py, require_not_peer_admin)."""
    held = set(role.global_capabilities)
    return any(capability in held for capability in _PEER_ADMIN_CAPABILITIES)


def _require_no_peer_admin_holder(session: Session, actor: User, role: Role) -> None:
    """The rule of require_not_peer_admin through a role: only a super admin
    changes, deletes or changes the grants of a role that manages users or
    roles while an account holds it, deactivated ones included. Call with the
    role as it is, before changing it. Refused with the same neutral 403,
    audited as access.denied."""
    if actor.role.is_super_admin or not manages_users_or_roles(role):
        return
    if session.exec(select(User.id).where(User.role_id == role.id)).first() is not None:
        raise forbidden("Not permitted", reason="peer_admin", user=actor)


def _get_role_within_authority(session: Session, user: User, role_id: int) -> Role:
    """The role, if it exists and is within the caller's own authority (see
    rbac.role_within_authority); one beyond it answers exactly like one that
    doesn't exist, on every route, so its existence can't be found out."""
    role = session.get(Role, role_id)
    if role is None:
        raise not_found(ROLE_NOT_FOUND, user=user)
    require_role_within_authority(session, user, role)
    return role


def _get_editable_role(session: Session, user: User, role_id: int) -> Role:
    """The role must exist, be within the caller's own authority (see
    rbac.role_within_authority), not be the role the caller holds (short of
    super-admin), not manage users or roles while an account holds it (short
    of super-admin), and not be built-in. Built-in roles are immutable: "No
    Access" is what every newly SSO-provisioned user lands on, so quietly
    granting it anything would hand that to anyone with an IdP account, and
    "Super Admin" is the break-glass role."""
    role = _get_role_within_authority(session, user, role_id)
    if role.is_builtin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Built-in roles cannot be modified"
        )
    require_not_own_role(user, role)
    _require_no_peer_admin_holder(session, user, role)
    return role


def _get_role_grant(session: Session, user: User, role_id: int, grant_id: int) -> RoleGrant:
    """The role is checked (and hidden) before its grant is looked for, so a
    grant of a role beyond the caller's authority answers exactly like a
    role that doesn't exist."""
    role = _get_role_within_authority(session, user, role_id)
    grant = session.get(RoleGrant, grant_id)
    if grant is None or grant.role_id != role.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grant not found")
    return grant


def _validate_scope_exists(
    session: Session, user: User, *, scope_type: ScopeType, scope_id: int
) -> None:
    """The scope must exist; a customer, folder or source outside the
    caller's reach answers exactly like one that doesn't, so the answer
    can't tell which ids exist."""
    model = {
        ScopeType.customer: Customer,
        ScopeType.folder: Folder,
        ScopeType.source: Source,
    }[scope_type]
    detail = f"{scope_type.value} not found"
    target = session.get(model, scope_id)
    if target is None:
        raise not_found(detail, user=user)
    if scope_type == ScopeType.customer and not customer_in_reach(session, user, scope_id):
        raise concealed(detail, reason="customer_out_of_reach", user=user)
    if scope_type == ScopeType.folder and not folder_in_reach(session, user, scope_id):
        raise concealed(detail, reason="folder_out_of_reach", user=user)
    if scope_type == ScopeType.source and not source_in_reach(session, user, target):
        raise concealed(detail, reason="source_out_of_reach", user=user)


def _find_scope_grant(
    session: Session, *, role_id: int, scope_type: ScopeType, scope_id: int
) -> RoleGrant | None:
    return session.exec(
        select(RoleGrant).where(
            RoleGrant.role_id == role_id,
            RoleGrant.scope_type == scope_type,
            RoleGrant.scope_id == scope_id,
        )
    ).first()


@router.get("", response_model=list[RolePublic])
def list_roles(user: User = Depends(require_read), session: Session = Depends(get_session)):
    """A delegated admin only sees the roles within their own authority (the
    ones they could assign or edit); a super admin sees them all."""
    roles = session.exec(select(Role)).all()
    if user.role.is_super_admin:
        return roles
    return [role for role in roles if role_within_authority(session, user, role)]


@router.get("/{role_id}", response_model=RolePublic)
def get_role(
    role_id: int,
    user: User = Depends(require_read),
    session: Session = Depends(get_session),
):
    return _get_role_within_authority(session, user, role_id)


@router.post("", response_model=RolePublic, status_code=status.HTTP_201_CREATED)
def create_role_endpoint(
    payload: RoleCreate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    _require_super_admin_for_super_admin_flag(user, payload.is_super_admin)
    require_capabilities_within_authority(user, payload.global_capabilities)
    if session.exec(select(Role).where(Role.name == payload.name)).first() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Name already in use")

    return create_role(
        session,
        actor_user_id=user.id,
        name=payload.name,
        is_super_admin=payload.is_super_admin,
        global_capabilities=payload.global_capabilities,
    )


@router.patch("/{role_id}", response_model=RolePublic)
def update_role(
    role_id: int,
    payload: RoleUpdate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    role = _get_editable_role(session, user, role_id)

    target_super_admin = (
        payload.is_super_admin if payload.is_super_admin is not None else role.is_super_admin
    )
    _require_super_admin_for_super_admin_flag(user, target_super_admin)
    if payload.global_capabilities is not None:
        require_capabilities_within_authority(user, payload.global_capabilities)
    if role.is_super_admin and payload.is_super_admin is False:
        _require_not_last_super_admin_role(session, role)

    if payload.name is not None:
        role.name = payload.name
    if payload.is_super_admin is not None:
        role.is_super_admin = payload.is_super_admin
    if payload.global_capabilities is not None:
        role.global_capabilities = payload.global_capabilities

    session.add(role)
    record_audit_event(
        session,
        user_id=user.id,
        action="role.update",
        target_type="role",
        target_id=role.id,
        metadata={
            "name": role.name,
            "is_super_admin": role.is_super_admin,
            "global_capabilities": list(role.global_capabilities),
        },
    )
    session.commit()
    session.refresh(role)
    return role


@router.delete("/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_role(
    role_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    role = _get_role_within_authority(session, user, role_id)
    if role.is_builtin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Cannot delete a built-in role"
        )
    require_not_own_role(user, role)
    _require_no_peer_admin_holder(session, user, role)

    if session.exec(select(User).where(User.role_id == role_id)).first() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Role still has users assigned; reassign them first",
        )
    mapped = session.exec(
        select(SSOGroupRoleMapping).where(SSOGroupRoleMapping.role_id == role_id)
    ).first()
    if mapped is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Role is still the target of an SSO group mapping; remove the mapping first",
        )

    session.delete(role)
    record_audit_event(
        session,
        user_id=user.id,
        action="role.delete",
        target_type="role",
        target_id=role_id,
        metadata={"name": role.name},
    )
    session.commit()


@router.post("/{role_id}/duplicate", response_model=RolePublic, status_code=status.HTTP_201_CREATED)
def duplicate_role(
    role_id: int,
    payload: DuplicateRoleRequest,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    source_role = _get_role_within_authority(session, user, role_id)

    new_name = payload.name or f"{source_role.name} (copy)"
    if session.exec(select(Role).where(Role.name == new_name)).first() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Name already in use; pass an explicit name",
        )

    new_role = create_role(
        session,
        actor_user_id=user.id,
        name=new_name,
        is_super_admin=source_role.is_super_admin,
        global_capabilities=list(source_role.global_capabilities),
        commit=False,
        audit=False,
    )
    copies = [
        create_role_grant(
            session,
            actor_user_id=user.id,
            role_id=new_role.id,
            scope_type=grant.scope_type,
            scope_id=grant.scope_id,
            capabilities=list(grant.capabilities),
            commit=False,
            audit=False,
        )
        for grant in session.exec(select(RoleGrant).where(RoleGrant.role_id == role_id)).all()
    ]
    # Checked before anything is recorded: a refused copy leaves no audit
    # row and no log line for a change that never happened.
    require_changed_role_within_authority(session, user, new_role)
    record_role_created(session, actor_user_id=user.id, role=new_role)
    for copy in copies:
        record_role_grant_created(session, actor_user_id=user.id, grant=copy)
    session.commit()
    session.refresh(new_role)
    return new_role


@router.get("/{role_id}/grants", response_model=list[RoleGrantPublic])
def list_role_grants(
    role_id: int, user: User = Depends(require_manage), session: Session = Depends(get_session)
):
    """A role's grants name the customers, folders and sources it reaches,
    so a delegated admin only reads those of a role within their own
    authority (the rule that decides who may edit it); any other answers
    like a role that doesn't exist."""
    _get_role_within_authority(session, user, role_id)
    return session.exec(select(RoleGrant).where(RoleGrant.role_id == role_id)).all()


DUPLICATE_GRANT_REFUSED = "This role already has a grant for that scope; edit it instead"


@router.post(
    "/{role_id}/grants", response_model=RoleGrantPublic, status_code=status.HTTP_201_CREATED
)
def create_grant(
    role_id: int,
    payload: RoleGrantCreate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    role = _get_editable_role(session, user, role_id)
    _validate_scope_exists(session, user, scope_type=payload.scope_type, scope_id=payload.scope_id)
    scope = {"role_id": role_id, "scope_type": payload.scope_type, "scope_id": payload.scope_id}
    if _find_scope_grant(session, **scope) is not None:
        # One grant per scope (uq_rolegrant_scope): with two, which one
        # resolution used would be undefined.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_GRANT_REFUSED)
    require_grant_within_authority(
        session,
        user,
        scope_type=payload.scope_type,
        scope_id=payload.scope_id,
        capabilities=payload.capabilities,
        role_id=role_id,
    )

    try:
        grant = create_role_grant(
            session,
            actor_user_id=user.id,
            capabilities=payload.capabilities,
            commit=False,
            audit=False,
            **scope,
        )
        require_changed_role_within_authority(session, user, role)
        record_role_grant_created(session, actor_user_id=user.id, grant=grant)
        session.commit()
    except IntegrityError:
        # The same grant added by a concurrent request after the check
        # above: uq_rolegrant_scope refuses this one, answered the same way.
        session.rollback()
        if _find_scope_grant(session, **scope) is None:
            raise
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_GRANT_REFUSED
        ) from None
    session.refresh(grant)
    return grant


@router.patch("/{role_id}/grants/{grant_id}", response_model=RoleGrantPublic)
def update_grant(
    role_id: int,
    grant_id: int,
    payload: RoleGrantUpdate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    grant = _get_role_grant(session, user, role_id, grant_id)
    role = _get_editable_role(session, user, role_id)
    require_grant_within_authority(
        session,
        user,
        scope_type=grant.scope_type,
        scope_id=grant.scope_id,
        capabilities=payload.capabilities,
        role_id=role_id,
    )

    grant.capabilities = payload.capabilities
    session.add(grant)
    require_changed_role_within_authority(session, user, role)
    record_audit_event(
        session,
        user_id=user.id,
        action="role_grant.update",
        target_type="role_grant",
        target_id=grant.id,
        metadata={"role_id": role_id, "capabilities": list(grant.capabilities)},
    )
    session.commit()
    session.refresh(grant)
    return grant


@router.delete("/{role_id}/grants/{grant_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_grant(
    role_id: int,
    grant_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    grant = _get_role_grant(session, user, role_id, grant_id)
    role = _get_editable_role(session, user, role_id)

    metadata = {"role_id": role_id, "scope_type": grant.scope_type, "scope_id": grant.scope_id}
    # The grant's names are read while it's still there: the check below
    # flushes the delete, after which they can't be found anymore.
    labels = audit_labels(session, "role_grant", grant_id, metadata)
    session.delete(grant)
    # Checked before anything is recorded: a refused delete leaves no audit
    # row and no log line for a change that never happened.
    require_changed_role_within_authority(session, user, role)
    record_audit_event(
        session,
        user_id=user.id,
        action="role_grant.delete",
        target_type="role_grant",
        target_id=grant_id,
        metadata={**labels, **metadata},
    )
    session.commit()
