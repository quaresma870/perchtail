from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app import access_report, password_policy, profile
from app.api.auth import (
    get_current_active_user,
    password_policy_error,
    profile_error,
    session_cookie,
)
from app.api.groups import (
    GRANT_NOT_FOUND,
    GrantCreate,
    GrantUpdate,
    GroupPublic,
    groups_public,
    require_changed_user_within_authority,
    require_grant_within_authority_of,
    require_not_own_access,
    require_not_peer_admin,
    validate_grant_scope,
)
from app.api.routing import ReleasingRoute
from app.api.text_fields import SingleLineText
from app.audit import record_audit_event
from app.audit_labels import audit_labels
from app.auth.models import (
    AuthProviderType,
    AuthSession,
    Capability,
    GlobalCapability,
    Role,
    ScopeType,
    User,
    UserGrant,
    UserGroup,
    UserGroupMember,
)
from app.auth.providers.local import create_local_user, set_password
from app.auth.rbac import (
    OWN_ROLE_REFUSED,
    PRINCIPAL_USER,
    SOURCE_NOT_FOUND,
    Principal,
    concealed,
    forbidden,
    require_any_global_capability,
    require_global_capability,
    require_role_within_authority,
    require_user_within_authority,
    user_within_authority,
)
from app.auth.sessions import hash_token, revoke_all_sessions
from app.db import get_session
from app.initial_admin_password import remove_initial_admin_password
from app.models import Source

router = APIRouter(prefix="/users", tags=["users"], route_class=ReleasingRoute)

require_manage = require_global_capability(GlobalCapability.manage_users, get_current_active_user)


class UserPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    # #243: shown in the Users list; set by an admin or the user (local
    # accounts), or from the IdP (SSO accounts).
    display_name: str | None
    email: str | None
    role_id: int
    active: bool
    must_change_password: bool
    # For sorting and filtering the Users list (#238).
    auth_provider: AuthProviderType
    last_login_at: datetime | None


class UserCreate(BaseModel):
    username: SingleLineText
    password: SingleLineText
    role_id: int
    display_name: SingleLineText | None = None
    email: SingleLineText | None = None


class UserUpdate(BaseModel):
    role_id: int | None = None
    active: bool | None = None
    # Local accounts only: an SSO account's come from the IdP. An empty
    # string clears the field.
    display_name: SingleLineText | None = None
    email: SingleLineText | None = None


class ResetPasswordResponse(BaseModel):
    temporary_password: str


def _get_manageable_user(session: Session, actor: User, user_id: int) -> User:
    """A delegated admin can't act on an account more privileged than
    themselves -- resetting a super-admin's password, for example, would
    otherwise hand the account (and its role) to whoever holds
    manage_users. The whole account counts: its role, its groups, its own
    grants and its temporary grants. See rbac.user_within_authority."""
    target = session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    require_user_within_authority(session, actor, target)
    return target


def _require_not_last_super_admin(session: Session, target: User) -> None:
    """Refuses to deactivate or demote the only remaining active
    super-admin -- the break-glass account must always exist."""
    if not target.role.is_super_admin:
        return
    others = session.exec(
        select(User)
        .join(Role)
        .where(Role.is_super_admin.is_(True), User.active.is_(True), User.id != target.id)
    ).first()
    if others is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot remove the last active super-admin",
        )


def _end_sessions_of_deactivated(session: Session, *, actor: User, target: User) -> None:
    """A deactivated account's sessions are deleted at once, so reactivating
    it later never brings an old session back. Doesn't commit: the caller
    commits it with the deactivation."""
    revoked = revoke_all_sessions(session, target.id)
    if revoked:
        record_audit_event(
            session,
            user_id=actor.id,
            action="session.revoke",
            target_type="user",
            target_id=target.id,
            metadata={"count": revoked, "reason": "deactivated"},
        )


class RevokedSessions(BaseModel):
    count: int


@router.post("/sessions/revoke-all", response_model=RevokedSessions)
def revoke_every_session(
    request: Request,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """Super admins only: ends every session of every account but the
    caller's own, audited as session.revoke with `reason: admin_all` and how
    many ended. The caller's cookie is read under the name it really has
    (`__Host-` prefixed when cookies are Secure)."""
    if not user.role.is_super_admin:
        raise forbidden("Not permitted", reason="not_super_admin", user=user)
    session_token = session_cookie(request)
    keep = hash_token(session_token) if session_token else None
    rows = session.exec(select(AuthSession)).all()
    revoked = 0
    for row in rows:
        if row.token_hash != keep:
            session.delete(row)
            revoked += 1
    record_audit_event(
        session,
        user_id=user.id,
        action="session.revoke",
        target_type="system",
        metadata={"count": revoked, "reason": "admin_all"},
    )
    session.commit()
    return RevokedSessions(count=revoked)


@router.post("/{user_id}/sessions/revoke", response_model=RevokedSessions)
def revoke_user_sessions(
    user_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    """Ends every session of an account, audited as session.revoke with
    `reason: admin` and how many ended. As for a password reset, a delegated
    admin can't do it to a peer admin."""
    target = _get_manageable_user(session, user, user_id)
    require_not_peer_admin(user, target)
    revoked = revoke_all_sessions(session, target.id)
    record_audit_event(
        session,
        user_id=user.id,
        action="session.revoke",
        target_type="user",
        target_id=target.id,
        metadata={"count": revoked, "reason": "admin"},
    )
    session.commit()
    return RevokedSessions(count=revoked)


@router.get("", response_model=list[UserPublic])
def list_users(user: User = Depends(require_manage), session: Session = Depends(get_session)):
    return session.exec(select(User)).all()


@router.post("", response_model=UserPublic, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    role = session.get(Role, payload.role_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
    require_role_within_authority(session, user, role)
    if session.exec(select(User).where(User.username == payload.username)).first() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already in use")
    try:
        display_name = profile.normalize_display_name(payload.display_name)
        email = profile.normalize_email(payload.email)
        profile.check_email_available(session, email, user_id=None)
    except profile.ProfileError as exc:
        raise profile_error(exc) from exc
    # The temporary password the admin picks follows the policy too (#245).
    try:
        password_policy.check_password(
            payload.password,
            password_policy.get_policy(session),
            user_identifiers=[value for value in (payload.username, email, display_name) if value],
        )
    except password_policy.PasswordPolicyError as exc:
        raise password_policy_error(exc) from exc

    return create_local_user(
        session,
        actor_user_id=user.id,
        username=payload.username,
        password=payload.password,
        role_id=payload.role_id,
        display_name=display_name,
        email=email,
    )


@router.patch("/{user_id}", response_model=UserPublic)
def update_user(
    user_id: int,
    payload: UserUpdate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    target = _get_manageable_user(session, user, user_id)
    # Changing one's own role is refused below with its own message.
    changes_role = payload.role_id is not None and payload.role_id != target.role_id
    if (changes_role and target.id != user.id) or (payload.active is False and target.active):
        require_not_peer_admin(user, target)

    if payload.role_id is not None:
        new_role = session.get(Role, payload.role_id)
        if new_role is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
        if target.id == user.id and new_role.id != target.role_id and not user.role.is_super_admin:
            # Only a super admin changes their own role: for anyone else it
            # would be a way to widen their own access.
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=OWN_ROLE_REFUSED)
        require_role_within_authority(session, user, new_role)
        if not new_role.is_super_admin:
            _require_not_last_super_admin(session, target)
        if new_role.id != target.role_id:
            # Set by hand now, not by an IdP group mapping.
            target.sso_role_group = None
        target.role_id = payload.role_id
    if payload.active is False:
        _require_not_last_super_admin(session, target)
    deactivating = payload.active is False and target.active
    if payload.active is not None:
        target.active = payload.active
    profile_changes = payload.model_dump(exclude_unset=True, include={"display_name", "email"})
    if profile_changes:
        if target.auth_provider != AuthProviderType.local:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An SSO account's name and email come from the identity provider",
            )
        try:
            profile.apply_profile(session, target, actor_id=user.id, changes=profile_changes)
        except profile.ProfileError as exc:
            raise profile_error(exc) from exc

    session.add(target)
    # Name and email changes have their own events (user.profile_update,
    # user.email_change); this one is for the role and active flag.
    if payload.role_id is not None or payload.active is not None:
        record_audit_event(
            session,
            user_id=user.id,
            action="user.update",
            target_type="user",
            target_id=target.id,
            metadata={"role_id": target.role_id, "active": target.active},
        )
    if deactivating:
        _end_sessions_of_deactivated(session, actor=user, target=target)
    session.commit()
    session.refresh(target)
    return target


@router.post("/{user_id}/reset-password", response_model=ResetPasswordResponse)
def reset_password(
    user_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    """Admin-triggered reset: issues a random temporary password (shown once,
    same as account creation) and forces a change on next login — same
    Security-notes rule as admin-created accounts."""
    target = _get_manageable_user(session, user, user_id)
    require_not_peer_admin(user, target)
    if target.auth_provider != AuthProviderType.local:
        # A password would give an SSO account a way in that skips the
        # identity provider and its MFA. Audited like any other refusal.
        record_audit_event(
            session,
            user_id=user.id,
            action="access.denied",
            target_type="user",
            target_id=target.id,
            metadata={
                "attempted": "POST /users/{user_id}/reset-password",
                "reason": "sso_account",
            },
        )
        session.commit()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This account signs in through the identity provider and has no password here",
        )

    # Random, but within the policy (#245): long enough, every character class.
    policy = password_policy.get_policy(session)
    temporary_password = password_policy.generate_password(
        policy, user_identifiers=password_policy.user_identifiers(target)
    )
    set_password(session, target, temporary_password, policy)
    target.must_change_password = True
    session.add(target)
    revoked = revoke_all_sessions(session, target.id)
    record_audit_event(
        session,
        user_id=user.id,
        action="user.reset_password",
        target_type="user",
        target_id=target.id,
    )
    if revoked:
        record_audit_event(
            session,
            user_id=user.id,
            action="session.revoke",
            target_type="user",
            target_id=target.id,
            metadata={"count": revoked, "reason": "password_reset"},
        )
    session.commit()
    remove_initial_admin_password(target)
    return ResetPasswordResponse(temporary_password=temporary_password)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def deactivate_user(
    user_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    """Deactivate, not hard-delete — CLAUDE.md's Security notes: soft
    deactivation is the default way to remove access, keeping audit
    history intact."""
    target = _get_manageable_user(session, user, user_id)
    require_not_peer_admin(user, target)
    _require_not_last_super_admin(session, target)

    target.active = False
    session.add(target)
    record_audit_event(
        session,
        user_id=user.id,
        action="user.deactivate",
        target_type="user",
        target_id=target.id,
    )
    _end_sessions_of_deactivated(session, actor=user, target=target)
    session.commit()


# --- A user's groups and own grants (#246) -----------------------------------


class UserGrantPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    scope_type: ScopeType
    scope_id: int
    capabilities: list[Capability]


DUPLICATE_USER_GRANT_REFUSED = "This user already has a grant for that scope; edit it instead"


@router.get("/{user_id}/groups", response_model=list[GroupPublic])
def list_user_groups(
    user_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    """The groups a user is in. A user within the reader's authority is only
    in groups within it (rbac.user_within_authority)."""
    target = _get_manageable_user(session, user, user_id)
    groups = session.exec(
        select(UserGroup)
        .join(UserGroupMember, UserGroupMember.group_id == UserGroup.id)
        .where(UserGroupMember.user_id == target.id)
        .order_by(UserGroup.name)
    ).all()
    return groups_public(session, list(groups))


def _user_grant_metadata(grant: UserGrant) -> dict:
    held = {str(capability) for capability in grant.capabilities or []}
    return {
        "user_id": grant.user_id,
        "scope_type": str(grant.scope_type),
        "scope_id": grant.scope_id,
        "capabilities": [str(c) for c in Capability if str(c) in held],
    }


def _find_user_scope_grant(
    session: Session, *, user_id: int, scope_type: ScopeType, scope_id: int
) -> UserGrant | None:
    return session.exec(
        select(UserGrant).where(
            UserGrant.user_id == user_id,
            UserGrant.scope_type == scope_type,
            UserGrant.scope_id == scope_id,
        )
    ).first()


def _get_user_grant(session: Session, user_id: int, user_grant_id: int) -> UserGrant:
    grant = session.get(UserGrant, user_grant_id)
    if grant is None or grant.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=GRANT_NOT_FOUND)
    return grant


def _get_user_for_grants(session: Session, actor: User, user_id: int) -> User:
    """The user within the actor's authority and, short of a super admin,
    not the actor (changing their own grants would widen their own access)
    nor a peer admin."""
    target = _get_manageable_user(session, actor, user_id)
    require_not_own_access(actor, target.id)
    require_not_peer_admin(actor, target)
    return target


@router.get("/{user_id}/grants", response_model=list[UserGrantPublic])
def list_user_grants(
    user_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    target = _get_manageable_user(session, user, user_id)
    return session.exec(
        select(UserGrant).where(UserGrant.user_id == target.id).order_by(UserGrant.id)
    ).all()


@router.post(
    "/{user_id}/grants", response_model=UserGrantPublic, status_code=status.HTTP_201_CREATED
)
def create_user_grant(
    user_id: int,
    payload: GrantCreate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    target = _get_user_for_grants(session, user, user_id)
    validate_grant_scope(session, user, scope_type=payload.scope_type, scope_id=payload.scope_id)
    scope = {"user_id": target.id, "scope_type": payload.scope_type, "scope_id": payload.scope_id}
    if _find_user_scope_grant(session, **scope) is not None:
        # One grant per user and scope (uq_usergrant_scope).
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_USER_GRANT_REFUSED
        )
    require_grant_within_authority_of(
        session,
        user,
        target=Principal(PRINCIPAL_USER, target.id),
        scope_type=payload.scope_type,
        scope_id=payload.scope_id,
        capabilities=payload.capabilities,
    )
    try:
        grant = UserGrant(capabilities=list(payload.capabilities), **scope)
        session.add(grant)
        require_changed_user_within_authority(session, user, target)
        record_audit_event(
            session,
            user_id=user.id,
            action="user_grant.create",
            target_type="user_grant",
            target_id=grant.id,
            metadata=_user_grant_metadata(grant),
        )
        session.commit()
    except IntegrityError:
        # The same grant added by a concurrent request after the check above:
        # uq_usergrant_scope refuses this one, answered the same way.
        session.rollback()
        if _find_user_scope_grant(session, **scope) is None:
            raise
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_USER_GRANT_REFUSED
        ) from None
    session.refresh(grant)
    return grant


@router.patch("/{user_id}/grants/{user_grant_id}", response_model=UserGrantPublic)
def update_user_grant(
    user_id: int,
    user_grant_id: int,
    payload: GrantUpdate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    grant = _get_user_grant(session, user_id, user_grant_id)
    target = _get_user_for_grants(session, user, user_id)
    require_grant_within_authority_of(
        session,
        user,
        target=Principal(PRINCIPAL_USER, target.id),
        scope_type=grant.scope_type,
        scope_id=grant.scope_id,
        capabilities=payload.capabilities,
    )
    grant.capabilities = list(payload.capabilities)
    session.add(grant)
    require_changed_user_within_authority(session, user, target)
    record_audit_event(
        session,
        user_id=user.id,
        action="user_grant.update",
        target_type="user_grant",
        target_id=grant.id,
        metadata=_user_grant_metadata(grant),
    )
    session.commit()
    session.refresh(grant)
    return grant


@router.delete("/{user_id}/grants/{user_grant_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user_grant(
    user_id: int,
    user_grant_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    grant = _get_user_grant(session, user_id, user_grant_id)
    target = _get_user_for_grants(session, user, user_id)
    metadata = _user_grant_metadata(grant)
    # Named while the grant is still there: the check below flushes the delete.
    labels = audit_labels(session, "user_grant", grant.id, metadata)
    session.delete(grant)
    require_changed_user_within_authority(session, user, target)
    record_audit_event(
        session,
        user_id=user.id,
        action="user_grant.delete",
        target_type="user_grant",
        target_id=user_grant_id,
        metadata={**labels, **metadata},
    )
    session.commit()


# --- "Why can this user see X?" ---------------------------------------------

require_explain = require_any_global_capability(
    (GlobalCapability.manage_users, GlobalCapability.view_access_report),
    get_current_active_user,
)

USER_NOT_FOUND = "User not found"


@router.get("/{user_id}/access/sources/{source_id}")
def explain_user_source_access(
    user_id: int,
    source_id: int,
    user: User = Depends(require_explain),
    session: Session = Depends(get_session),
):
    """What a user holds on one source and which principal (role, group,
    own grant, temporary grant) gives each capability, decided as the access
    report decides it (app/access_report.py, `explain_source_access`), with
    the same scopes above the caller's own hidden.

    Only for a source the caller reaches, and a user they may see: with
    `manage_users`, one within their authority (as the Users page); with
    `view_access_report`, an active user holding something on that source
    (as the report). Anything else answers the same 404 as a user or source
    that doesn't exist, audited (`concealed`). The source is decided before
    the user, so a source outside the caller's reach answers the same
    whether the user exists or not. Each answer given is audited as
    `access_report.explain`, without its content."""
    if session.get(Source, source_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=SOURCE_NOT_FOUND)
    explainer = access_report.source_explainer(session, user, source_id)
    if explainer is None:
        raise concealed(SOURCE_NOT_FOUND, reason="source_out_of_reach", user=user)
    target = session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=USER_NOT_FOUND)
    explanation = explainer.explain(target)
    if not _may_explain(session, user, target, explanation):
        raise concealed(USER_NOT_FOUND, reason="user_beyond_authority", user=user)
    body = access_report.explanation_to_json(explanation, target)
    record_audit_event(
        session,
        user_id=user.id,
        action="access_report.explain",
        target_type="user",
        target_id=target.id,
        metadata={"source_id": source_id},
    )
    session.commit()
    return body


def _may_explain(
    session: Session, actor: User, target: User, explanation: access_report.SourceExplanation
) -> bool:
    if actor.role.is_super_admin:
        return True
    held = actor.role.global_capabilities or []
    if GlobalCapability.manage_users in held and user_within_authority(session, actor, target):
        return True
    return (
        GlobalCapability.view_access_report in held
        and target.active
        and bool(explanation.capabilities)
    )
