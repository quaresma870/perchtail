"""User groups: a group has members and grants of its own, and each
member holds the union of what their role, their groups and their own grants
give (app/auth/rbac.py, `resolve_user_access`).

Groups and their grants are managed with `manage_roles`, as roles are;
who is in a group with `manage_users`, as who holds a role. Both stay within
the actor's own authority (rbac.group_within_authority,
rbac.user_within_authority), checked again once a change is made and rolled
back when it goes beyond it. Groups and their members are read with either
capability. Short of a super admin, nobody changes a group they are in, adds
or removes themselves, or changes their own grants: each would widen their
own access; nor changes another account whose role manages users or roles
(app/api/users.py), adds it to or removes it from a group or changes its own
grants (`peer_admin`); nor, through app/api/roles.py, changes such a role
while an account holds it.

A group can name an identity provider group (`idp_group`): every SSO sign-in
then makes the user a member of it while the token's group claim names that
group, and takes them out when it no longer does (auth/providers/oidc.py,
`sync_idp_groups`). Setting, changing or clearing it also needs
`manage_sso`, as it decides who the identity provider puts in the group. A
membership a sign-in added (`source` `idp`) isn't removed on its own: it goes
at the member's next sign-in once the claim or the group no longer names that
IdP group, or at once with `remove-sso-members`, which removes every one of
them (those still in the IdP group come back at their next sign-in)."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.api.auth import get_current_active_user
from app.api.roles import _validate_scope_exists, manages_users_or_roles
from app.api.routing import ReleasingRoute
from app.api.text_fields import MultiLineText, SingleLineText
from app.audit import record_audit_event
from app.audit_labels import audit_labels
from app.auth.models import (
    Capability,
    GlobalCapability,
    GroupGrant,
    MembershipSource,
    ScopeType,
    User,
    UserGroup,
    UserGroupMember,
)
from app.auth.rbac import (
    PRINCIPAL_GROUP,
    ROLE_BEYOND_AUTHORITY,
    Principal,
    concealed,
    forbidden,
    grant_within_authority,
    group_within_authority,
    not_found,
    record_temporary_revoked,
    require_any_global_capability,
    require_global_capability,
    require_user_within_authority,
    user_within_authority,
)
from app.db import get_session
from app.models import Source
from app.timeutils import utcnow

router = APIRouter(prefix="/groups", tags=["groups"], route_class=ReleasingRoute)

require_manage_roles = require_global_capability(
    GlobalCapability.manage_roles, get_current_active_user
)
require_manage_users = require_global_capability(
    GlobalCapability.manage_users, get_current_active_user
)
# Reading groups and who is in them is also needed by whoever manages users
# (to pick the groups a user is added to), as roles.require_read: either
# capability reads, with the same filtering by authority.
require_read = require_any_global_capability(
    (GlobalCapability.manage_roles, GlobalCapability.manage_users), get_current_active_user
)

GROUP_NOT_FOUND = "Group not found"
GRANT_NOT_FOUND = "Grant not found"
USER_NOT_FOUND = "User not found"
GROUP_BEYOND_AUTHORITY = "Not permitted: that group has privileges beyond your own"
OWN_ACCESS_REFUSED = "You can't change your own access."
NAME_IN_USE = "Name already in use"
IDP_GROUP_IN_USE = "Another group already matches that identity provider group"
DUPLICATE_GRANT_REFUSED = "This group already has a grant for that scope; edit it instead"
IDP_MEMBER_REFUSED = (
    "This member was added by single sign-on and can't be removed on their own. Use Remove "
    "members added by SSO; those still in the identity provider group are added again at "
    "their next sign-in."
)

MAX_NAME_CHARS = 200
MAX_DESCRIPTION_CHARS = 1000
MAX_IDP_GROUP_CHARS = 1000


def _capability_list(capabilities) -> list[str]:
    """Capabilities in their declared order, as audit metadata."""
    held = {str(capability) for capability in capabilities or []}
    return [str(capability) for capability in Capability if str(capability) in held]


class GroupPublic(BaseModel):
    id: int
    name: str
    description: str | None
    idp_group: str | None
    created_at: datetime
    member_count: int
    grant_count: int


class _GroupFields(BaseModel):
    @field_validator("idp_group", check_fields=False)
    @classmethod
    def _idp_group_or_none(cls, value: str | None) -> str | None:
        """Blank clears it. Anything else is kept exactly as given: it is
        compared with the token's group names exactly, as an SSO group-to-
        role mapping's name is."""
        if value is None or not value.strip():
            return None
        return value

    @field_validator("name", check_fields=False)
    @classmethod
    def _name_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("description", check_fields=False)
    @classmethod
    def _description_or_none(cls, value: str | None) -> str | None:
        if value is None:
            return value
        return value.strip() or None


class GroupCreate(_GroupFields):
    name: SingleLineText = Field(min_length=1, max_length=MAX_NAME_CHARS)
    description: MultiLineText | None = Field(default=None, max_length=MAX_DESCRIPTION_CHARS)
    idp_group: SingleLineText | None = Field(default=None, max_length=MAX_IDP_GROUP_CHARS)


class GroupUpdate(_GroupFields):
    name: SingleLineText | None = Field(default=None, min_length=1, max_length=MAX_NAME_CHARS)
    description: MultiLineText | None = Field(default=None, max_length=MAX_DESCRIPTION_CHARS)
    idp_group: SingleLineText | None = Field(default=None, max_length=MAX_IDP_GROUP_CHARS)


class DuplicateGroupRequest(_GroupFields):
    name: SingleLineText | None = Field(default=None, min_length=1, max_length=MAX_NAME_CHARS)


class GroupGrantPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    group_id: int
    scope_type: ScopeType
    scope_id: int
    capabilities: list[Capability]


class GrantCreate(BaseModel):
    scope_type: ScopeType
    scope_id: int
    # At least one capability, as for a role's grants: one holding nothing
    # would widen what its holder reaches (rbac.org_reach) while giving
    # nothing.
    capabilities: list[Capability] = Field(min_length=1)


class GrantUpdate(BaseModel):
    capabilities: list[Capability] = Field(min_length=1)


class GroupMemberPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str | None
    active: bool
    # `idp` when an SSO sign-in added them (removed only by a sign-in or by
    # remove-sso-members), `manual` when an admin did.
    source: MembershipSource


class RemovedSsoMembers(BaseModel):
    removed: int


# --- Shared checks ----------------------------------------------------------


def validate_grant_scope(
    session: Session, user: User, *, scope_type: ScopeType, scope_id: int
) -> None:
    """The scope of a group's or a user's grant must exist and be within the
    caller's reach (answered as if it didn't exist otherwise, audited), and
    is never the built-in system log source, which only a super admin
    reaches, through the super-admin role alone."""
    _validate_scope_exists(session, user, scope_type=scope_type, scope_id=scope_id)
    if scope_type == ScopeType.source:
        source = session.get(Source, scope_id)
        if source is not None and source.is_system:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"{scope_type.value} not found"
            )


def require_not_peer_admin(actor: User, target: User) -> None:
    """Only a super admin changes (name, email, role, active state), resets
    the password of, or changes the groups or own grants of an account whose role manages
    users or roles: otherwise one delegated admin could take over another (a
    peer whose role is within their authority) and act as them, or change
    what they hold. Refused with a neutral 403, audited as access.denied
    (app/api/errors.py)."""
    if actor.role.is_super_admin:
        return
    if _is_peer_admin(target):
        raise forbidden("Not permitted", reason="peer_admin", user=actor)


def _is_peer_admin(target: User) -> bool:
    return manages_users_or_roles(target.role)


def require_no_peer_admin_member(session: Session, actor: User, group: UserGroup) -> None:
    """The rule of require_not_peer_admin through a group: only a super admin
    changes the grants, temporary access or identity provider group of a
    group, removes its identity provider members or deletes it, when one of
    its members manages users or roles. Refused with the same neutral 403,
    audited as access.denied."""
    if actor.role.is_super_admin:
        return
    members = session.exec(
        select(User)
        .join(UserGroupMember, UserGroupMember.user_id == User.id)
        .where(UserGroupMember.group_id == group.id)
    ).all()
    if any(_is_peer_admin(member) for member in members):
        raise forbidden("Not permitted", reason="peer_admin", user=actor)


def require_not_own_access(actor: User, user_id: int) -> None:
    """Only a super admin changes their own groups or own grants: anyone
    else doing it would widen their own access."""
    if not actor.role.is_super_admin and actor.id == user_id:
        raise forbidden(OWN_ACCESS_REFUSED, reason="own_access", user=actor)


def require_grant_within_authority_of(
    session: Session,
    actor: User,
    *,
    target: Principal,
    scope_type: ScopeType,
    scope_id: int,
    capabilities: list[Capability],
) -> None:
    """A grant for `target` (a group, a user's own grants) within what the
    actor holds there (rbac.grant_within_authority); 403 otherwise."""
    if not grant_within_authority(
        session,
        actor,
        scope_type=scope_type,
        scope_id=scope_id,
        capabilities=capabilities,
        target=target,
    ):
        raise forbidden(ROLE_BEYOND_AUTHORITY, reason="grant_beyond_authority", user=actor)


def require_changed_user_within_authority(session: Session, actor: User, user: User) -> None:
    """Checks `user` after a change to their groups or own grants, before it
    is committed: everything they now hold must still be within the actor's
    authority. On refusal the change is rolled back."""
    session.flush()
    if not user_within_authority(session, actor, user):
        session.rollback()
        raise forbidden(ROLE_BEYOND_AUTHORITY, reason="user_beyond_authority", user=actor)


def require_changed_group_within_authority(session: Session, actor: User, group: UserGroup) -> None:
    """As rbac.require_changed_role_within_authority, for a group: the whole
    group as it now stands, since removing or narrowing one grant can widen
    what another reaches. On refusal the change is rolled back."""
    session.flush()
    if not group_within_authority(session, actor, group):
        session.rollback()
        raise forbidden(GROUP_BEYOND_AUTHORITY, reason="group_beyond_authority", user=actor)


def is_member(session: Session, group_id: int, user_id: int) -> bool:
    return (
        session.exec(
            select(UserGroupMember.id).where(
                UserGroupMember.group_id == group_id, UserGroupMember.user_id == user_id
            )
        ).first()
        is not None
    )


def _get_group(session: Session, user: User, group_id: int) -> UserGroup:
    """The group, or a 404 audited as `not_found`: every route that names a
    group also hides one beyond the caller's authority (`concealed`)."""
    group = session.get(UserGroup, group_id)
    if group is None:
        raise not_found(GROUP_NOT_FOUND, user=user)
    return group


def _get_readable_group(session: Session, user: User, group_id: int) -> UserGroup:
    """A group beyond the reader's authority answers like one that doesn't
    exist: its grants name customers, folders and sources they can't see."""
    group = _get_group(session, user, group_id)
    if not group_within_authority(session, user, group):
        raise concealed(GROUP_NOT_FOUND, reason="group_beyond_authority", user=user)
    return group


def _require_group_within_authority(session: Session, actor: User, group: UserGroup) -> None:
    """A group beyond the actor's authority answers like one that doesn't
    exist, on every route, so its existence can't be found out."""
    if not group_within_authority(session, actor, group):
        raise concealed(GROUP_NOT_FOUND, reason="group_beyond_authority", user=actor)


def _get_editable_group(session: Session, actor: User, group_id: int) -> UserGroup:
    """The group must exist, be within the actor's authority and, short of a
    super admin, not be one the actor is in: changing it would change their
    own access."""
    group = _get_group(session, actor, group_id)
    _require_group_within_authority(session, actor, group)
    if not actor.role.is_super_admin and is_member(session, group.id, actor.id):
        raise forbidden(OWN_ACCESS_REFUSED, reason="own_access", user=actor)
    return group


def _name_taken(session: Session, name: str, *, other_than: int | None = None) -> bool:
    query = select(UserGroup.id).where(UserGroup.name == name)
    if other_than is not None:
        query = query.where(UserGroup.id != other_than)
    return session.exec(query).first() is not None


def _idp_group_taken(session: Session, idp_group: str, *, other_than: int | None = None) -> bool:
    query = select(UserGroup.id).where(UserGroup.idp_group == idp_group)
    if other_than is not None:
        query = query.where(UserGroup.id != other_than)
    return session.exec(query).first() is not None


def _require_manage_sso(actor: User) -> None:
    """Which identity provider group fills a group decides who the IdP puts
    in it, so it also takes manage_sso, on top of manage_roles; refused
    with a neutral 403, audited as access.denied."""
    if actor.role.is_super_admin or GlobalCapability.manage_sso in actor.role.global_capabilities:
        return
    reason = f"missing_global_capability:{GlobalCapability.manage_sso}"
    raise forbidden("Not permitted", reason=reason, user=actor)


def _conflict_detail(session: Session, idp_group: str | None, group_id: int | None) -> str:
    """After a unique constraint refused a group (a concurrent request took
    the name or the IdP group after the checks), which one it was."""
    if idp_group is not None and _idp_group_taken(session, idp_group, other_than=group_id):
        return IDP_GROUP_IN_USE
    return NAME_IN_USE


def _counts(session: Session, model, group_ids: list[int]) -> dict[int, int]:
    if not group_ids:
        return {}
    rows = session.exec(
        select(model.group_id, func.count())
        .where(model.group_id.in_(group_ids))
        .group_by(model.group_id)
    ).all()
    return {group_id: count for group_id, count in rows}


def groups_public(session: Session, groups: list[UserGroup]) -> list[GroupPublic]:
    ids = [group.id for group in groups]
    members = _counts(session, UserGroupMember, ids)
    grants = _counts(session, GroupGrant, ids)
    return [
        GroupPublic(
            id=group.id,
            name=group.name,
            description=group.description,
            idp_group=group.idp_group,
            created_at=group.created_at,
            member_count=members.get(group.id, 0),
            grant_count=grants.get(group.id, 0),
        )
        for group in groups
    ]


def _find_scope_grant(
    session: Session, *, group_id: int, scope_type: ScopeType, scope_id: int
) -> GroupGrant | None:
    return session.exec(
        select(GroupGrant).where(
            GroupGrant.group_id == group_id,
            GroupGrant.scope_type == scope_type,
            GroupGrant.scope_id == scope_id,
        )
    ).first()


def _grant_metadata(grant: GroupGrant) -> dict:
    return {
        "group_id": grant.group_id,
        "scope_type": str(grant.scope_type),
        "scope_id": grant.scope_id,
        "capabilities": _capability_list(grant.capabilities),
    }


def _record_group_created(session: Session, actor: User, group: UserGroup, **extra) -> None:
    record_audit_event(
        session,
        user_id=actor.id,
        action="group.create",
        target_type="group",
        target_id=group.id,
        metadata={"name": group.name, **extra},
    )


def _record_grant_created(session: Session, actor: User, grant: GroupGrant) -> None:
    record_audit_event(
        session,
        user_id=actor.id,
        action="group_grant.create",
        target_type="group_grant",
        target_id=grant.id,
        metadata=_grant_metadata(grant),
    )


# --- Groups (manage_roles) ----------------------------------------------------


@router.get("", response_model=list[GroupPublic])
def list_groups(user: User = Depends(require_read), session: Session = Depends(get_session)):
    """A delegated admin only sees the groups within their own authority."""
    groups = list(session.exec(select(UserGroup).order_by(UserGroup.name)).all())
    if not user.role.is_super_admin:
        groups = [group for group in groups if group_within_authority(session, user, group)]
    return groups_public(session, groups)


@router.post("", response_model=GroupPublic, status_code=status.HTTP_201_CREATED)
def create_group(
    payload: GroupCreate,
    user: User = Depends(require_manage_roles),
    session: Session = Depends(get_session),
):
    if payload.idp_group is not None:
        _require_manage_sso(user)
    if _name_taken(session, payload.name):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NAME_IN_USE)
    if payload.idp_group is not None and _idp_group_taken(session, payload.idp_group):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=IDP_GROUP_IN_USE)
    group = UserGroup(
        name=payload.name, description=payload.description, idp_group=payload.idp_group
    )
    extra = {"idp_group": payload.idp_group} if payload.idp_group is not None else {}
    try:
        session.add(group)
        session.flush()
        _record_group_created(session, user, group, **extra)
        session.commit()
    except IntegrityError:
        # The same name or IdP group taken by a concurrent request after the
        # checks above.
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_conflict_detail(session, payload.idp_group, None),
        ) from None
    session.refresh(group)
    return groups_public(session, [group])[0]


@router.get("/{group_id}", response_model=GroupPublic)
def get_group(
    group_id: int,
    user: User = Depends(require_read),
    session: Session = Depends(get_session),
):
    return groups_public(session, [_get_readable_group(session, user, group_id)])[0]


@router.patch("/{group_id}", response_model=GroupPublic)
def update_group(
    group_id: int,
    payload: GroupUpdate,
    user: User = Depends(require_manage_roles),
    session: Session = Depends(get_session),
):
    group = _get_editable_group(session, user, group_id)
    changes = payload.model_dump(exclude_unset=True)
    if changes.get("name") is None:
        changes.pop("name", None)
    changed = [field for field, value in changes.items() if getattr(group, field) != value]
    if not changed:
        return groups_public(session, [group])[0]
    if "idp_group" in changed:
        _require_manage_sso(user)
        # Its identity provider members leave at their next sign-in.
        require_no_peer_admin_member(session, user, group)
    if "name" in changed and _name_taken(session, changes["name"], other_than=group.id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NAME_IN_USE)
    if (
        "idp_group" in changed
        and changes["idp_group"] is not None
        and _idp_group_taken(session, changes["idp_group"], other_than=group.id)
    ):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=IDP_GROUP_IN_USE)
    metadata: dict = {"changed": sorted(changed)}
    if "idp_group" in changed:
        # Changing or clearing it leaves the memberships it added: they go
        # at each member's next sign-in, or at once with remove-sso-members.
        metadata["idp_group_before"] = group.idp_group
        metadata["idp_group_after"] = changes["idp_group"]
    for field in changed:
        setattr(group, field, changes[field])
    session.add(group)
    try:
        record_audit_event(
            session,
            user_id=user.id,
            action="group.update",
            target_type="group",
            target_id=group.id,
            metadata={"name": group.name, **metadata},
        )
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_conflict_detail(session, changes.get("idp_group"), group_id),
        ) from None
    session.refresh(group)
    return groups_public(session, [group])[0]


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_group(
    group_id: int,
    user: User = Depends(require_manage_roles),
    session: Session = Depends(get_session),
):
    """Deletes the group with its memberships, its grants and its temporary
    grants; each temporary grant that hadn't expired is recorded as revoked
    (`access.revoked`, reason `group_deleted`)."""
    group = _get_editable_group(session, user, group_id)
    require_no_peer_admin_member(session, user, group)
    members = len(group.members)
    grants = len(group.grants)
    now = utcnow()
    for temporary in sorted(group.temporary_grants, key=lambda row: row.id):
        if temporary.expires_at > now:
            record_temporary_revoked(
                session, actor_user_id=user.id, grant=temporary, reason="group_deleted"
            )
    labels = audit_labels(session, "group", group.id, None)
    session.delete(group)
    record_audit_event(
        session,
        user_id=user.id,
        action="group.delete",
        target_type="group",
        target_id=group_id,
        metadata={**labels, "name": group.name, "members": members, "grants": grants},
    )
    session.commit()


@router.post(
    "/{group_id}/duplicate", response_model=GroupPublic, status_code=status.HTTP_201_CREATED
)
def duplicate_group(
    group_id: int,
    payload: DuplicateGroupRequest,
    user: User = Depends(require_manage_roles),
    session: Session = Depends(get_session),
):
    """A new group with the same description and grants, and no members. Its
    IdP group isn't copied: only one group matches each IdP group."""
    source_group = _get_group(session, user, group_id)
    _require_group_within_authority(session, user, source_group)
    new_name = payload.name or f"{source_group.name} (copy)"
    if len(new_name) > MAX_NAME_CHARS or _name_taken(session, new_name):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Name already in use; pass an explicit name",
        )
    try:
        new_group = UserGroup(name=new_name, description=source_group.description)
        session.add(new_group)
        session.flush()
        copies = []
        for grant in sorted(source_group.grants, key=lambda row: row.id):
            copy = GroupGrant(
                group_id=new_group.id,
                scope_type=grant.scope_type,
                scope_id=grant.scope_id,
                capabilities=list(grant.capabilities),
            )
            session.add(copy)
            copies.append(copy)
        # Checked before anything is recorded: a refused copy leaves no audit
        # row behind.
        require_changed_group_within_authority(session, user, new_group)
        _record_group_created(session, user, new_group, duplicated_from=source_group.id)
        for copy in copies:
            _record_grant_created(session, user, copy)
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Name already in use; pass an explicit name",
        ) from None
    session.refresh(new_group)
    return groups_public(session, [new_group])[0]


# --- A group's grants (manage_roles) ------------------------------------------


@router.get("/{group_id}/grants", response_model=list[GroupGrantPublic])
def list_group_grants(
    group_id: int,
    user: User = Depends(require_manage_roles),
    session: Session = Depends(get_session),
):
    group = _get_readable_group(session, user, group_id)
    return session.exec(
        select(GroupGrant).where(GroupGrant.group_id == group.id).order_by(GroupGrant.id)
    ).all()


@router.post(
    "/{group_id}/grants", response_model=GroupGrantPublic, status_code=status.HTTP_201_CREATED
)
def create_group_grant(
    group_id: int,
    payload: GrantCreate,
    user: User = Depends(require_manage_roles),
    session: Session = Depends(get_session),
):
    group = _get_editable_group(session, user, group_id)
    require_no_peer_admin_member(session, user, group)
    validate_grant_scope(session, user, scope_type=payload.scope_type, scope_id=payload.scope_id)
    scope = {"group_id": group.id, "scope_type": payload.scope_type, "scope_id": payload.scope_id}
    if _find_scope_grant(session, **scope) is not None:
        # One grant per group and scope (uq_groupgrant_scope).
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_GRANT_REFUSED)
    require_grant_within_authority_of(
        session,
        user,
        target=Principal(PRINCIPAL_GROUP, group.id),
        scope_type=payload.scope_type,
        scope_id=payload.scope_id,
        capabilities=payload.capabilities,
    )
    try:
        grant = GroupGrant(capabilities=list(payload.capabilities), **scope)
        session.add(grant)
        require_changed_group_within_authority(session, user, group)
        _record_grant_created(session, user, grant)
        session.commit()
    except IntegrityError:
        # The same grant added by a concurrent request after the check above:
        # uq_groupgrant_scope refuses this one, answered the same way.
        session.rollback()
        if _find_scope_grant(session, **scope) is None:
            raise
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_GRANT_REFUSED
        ) from None
    session.refresh(grant)
    return grant


def _get_group_grant(session: Session, group_id: int, group_grant_id: int) -> GroupGrant:
    """Called once the group has been checked (and, beyond the caller's
    authority, hidden), so a grant of a hidden group answers exactly like a
    group that doesn't exist."""
    grant = session.get(GroupGrant, group_grant_id)
    if grant is None or grant.group_id != group_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=GRANT_NOT_FOUND)
    return grant


@router.patch("/{group_id}/grants/{group_grant_id}", response_model=GroupGrantPublic)
def update_group_grant(
    group_id: int,
    group_grant_id: int,
    payload: GrantUpdate,
    user: User = Depends(require_manage_roles),
    session: Session = Depends(get_session),
):
    group = _get_editable_group(session, user, group_id)
    grant = _get_group_grant(session, group_id, group_grant_id)
    require_no_peer_admin_member(session, user, group)
    require_grant_within_authority_of(
        session,
        user,
        target=Principal(PRINCIPAL_GROUP, group.id),
        scope_type=grant.scope_type,
        scope_id=grant.scope_id,
        capabilities=payload.capabilities,
    )
    grant.capabilities = list(payload.capabilities)
    session.add(grant)
    require_changed_group_within_authority(session, user, group)
    record_audit_event(
        session,
        user_id=user.id,
        action="group_grant.update",
        target_type="group_grant",
        target_id=grant.id,
        metadata=_grant_metadata(grant),
    )
    session.commit()
    session.refresh(grant)
    return grant


@router.delete("/{group_id}/grants/{group_grant_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_group_grant(
    group_id: int,
    group_grant_id: int,
    user: User = Depends(require_manage_roles),
    session: Session = Depends(get_session),
):
    group = _get_editable_group(session, user, group_id)
    grant = _get_group_grant(session, group_id, group_grant_id)
    require_no_peer_admin_member(session, user, group)
    metadata = _grant_metadata(grant)
    # The grant's names are read while it's still there: the check below
    # flushes the delete.
    labels = audit_labels(session, "group_grant", grant.id, metadata)
    session.delete(grant)
    require_changed_group_within_authority(session, user, group)
    record_audit_event(
        session,
        user_id=user.id,
        action="group_grant.delete",
        target_type="group_grant",
        target_id=group_grant_id,
        metadata={**labels, **metadata},
    )
    session.commit()


# --- Members (manage_users) -------------------------------------------------


@router.get("/{group_id}/members", response_model=list[GroupMemberPublic])
def list_group_members(
    group_id: int,
    user: User = Depends(require_read),
    session: Session = Depends(get_session),
):
    group = _get_readable_group(session, user, group_id)
    rows = session.exec(
        select(User, UserGroupMember.source)
        .join(UserGroupMember, UserGroupMember.user_id == User.id)
        .where(UserGroupMember.group_id == group.id)
        .order_by(User.username)
    ).all()
    return [
        GroupMemberPublic(
            id=member.id,
            username=member.username,
            display_name=member.display_name,
            active=member.active,
            source=source,
        )
        for member, source in rows
    ]


def _get_member_change(
    session: Session, actor: User, group_id: int, user_id: int
) -> tuple[UserGroup, User]:
    """The group within the actor's authority, the user within it too, not
    the actor themselves and not a peer admin (short of a super admin)."""
    group = _get_group(session, actor, group_id)
    _require_group_within_authority(session, actor, group)
    target = session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=USER_NOT_FOUND)
    require_not_own_access(actor, target.id)
    require_user_within_authority(session, actor, target)
    require_not_peer_admin(actor, target)
    return group, target


def _record_member(
    session: Session, actor: User, action: str, group: UserGroup, target: User, **extra
):
    record_audit_event(
        session,
        user_id=actor.id,
        action=action,
        target_type="user",
        target_id=target.id,
        metadata={"group_id": group.id, "user_id": target.id, **extra},
    )


@router.put("/{group_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def add_group_member(
    group_id: int,
    user_id: int,
    user: User = Depends(require_manage_users),
    session: Session = Depends(get_session),
):
    """Adds the user to the group; nothing changes (and nothing is recorded)
    when they are in it already, also when a sign-in added them."""
    group, target = _get_member_change(session, user, group_id, user_id)
    if is_member(session, group.id, target.id):
        return
    try:
        session.add(UserGroupMember(group_id=group.id, user_id=target.id))
        require_changed_user_within_authority(session, user, target)
        _record_member(session, user, "group_member.add", group, target)
        session.commit()
    except IntegrityError:
        # Added by a concurrent request after the check above
        # (uq_groupmember): the outcome asked for is there.
        session.rollback()
        if not is_member(session, group.id, target.id):
            raise


@router.delete("/{group_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_group_member(
    group_id: int,
    user_id: int,
    user: User = Depends(require_manage_users),
    session: Session = Depends(get_session),
):
    group, target = _get_member_change(session, user, group_id, user_id)
    membership = session.exec(
        select(UserGroupMember).where(
            UserGroupMember.group_id == group.id, UserGroupMember.user_id == target.id
        )
    ).first()
    if membership is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not a member")
    if membership.source == MembershipSource.idp:
        # The next sign-in would add it again; see remove_sso_members.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=IDP_MEMBER_REFUSED)
    session.delete(membership)
    _record_member(session, user, "group_member.remove", group, target)
    session.commit()


@router.post("/{group_id}/remove-sso-members", response_model=RemovedSsoMembers)
def remove_sso_members(
    group_id: int,
    user: User = Depends(require_manage_users),
    session: Session = Depends(get_session),
):
    """Removes every member an SSO sign-in added (`source` `idp`), whether or
    not the group still names an identity provider group, so access ends at
    once (after the IdP group was changed, say); those the claim still puts in
    the group come back at their next sign-in. Members added by hand stay.
    Each member is checked as for removing them one by one (not the actor,
    within the actor's authority, not a peer admin); if any of them isn't,
    nothing is removed. Each removal is audited as group_member.remove."""
    group = _get_group(session, user, group_id)
    _require_group_within_authority(session, user, group)
    require_no_peer_admin_member(session, user, group)
    rows = session.exec(
        select(UserGroupMember, User)
        .join(User, User.id == UserGroupMember.user_id)
        .where(
            UserGroupMember.group_id == group.id,
            UserGroupMember.source == MembershipSource.idp,
        )
        .order_by(UserGroupMember.id)
    ).all()
    for _membership, target in rows:
        require_not_own_access(user, target.id)
        require_user_within_authority(session, user, target)
        require_not_peer_admin(user, target)
    for membership, target in rows:
        session.delete(membership)
        _record_member(
            session,
            user,
            "group_member.remove",
            group,
            target,
            source=MembershipSource.idp.value,
        )
    session.commit()
    return RemovedSsoMembers(removed=len(rows))
