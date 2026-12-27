import json
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, select

from app.api.auth import get_current_active_user
from app.api.routing import ReleasingRoute
from app.audit import record_audit_event
from app.auth.models import (
    GlobalCapability,
    Role,
    SSOGroupRoleMapping,
    SSOProtocol,
    SSOProviderConfig,
    User,
)
from app.auth.providers.oidc import (
    _LOOPBACK_HOSTS,
    DISCOVERY_ENDPOINTS,
    InsecureIdPURLError,
    IssuerMismatchError,
    clear_discovery_cache,
    fetch_discovery_document,
    fetch_jwks,
    parse_oidc_settings,
    read_provider_config,
    require_https,
)
from app.auth.rbac import (
    concealed,
    forbidden,
    not_found,
    require_global_capability,
    require_role_within_authority,
    role_within_authority,
)
from app.config import get_settings
from app.crypto import encrypt_secret
from app.db import end_transaction, get_session
from app.logging_config import get_logger
from app.webhook_safety import UnsafeWebhookURLError, assert_webhook_url_is_safe

logger = get_logger(__name__)

router = APIRouter(prefix="/sso", tags=["sso"], route_class=ReleasingRoute)

require_manage = require_global_capability(GlobalCapability.manage_sso, get_current_active_user)

# A message, not a secret.
UNREADABLE_SECRET_DETAIL = (
    "The saved client secret can't be decrypted with the current key; enter it again"  # nosec B105
)
SUPER_ADMIN_ONLY_DETAIL = "Only a super admin can delete or turn off the SSO provider"
IDP_CHECK_FAILED_DETAIL = (
    "Could not reach the identity provider, or its answer was refused. "
    "The application log says why."
)


class SSOProviderPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    protocol: SSOProtocol
    name: str
    enabled: bool
    issuer: str
    client_id: str
    scopes: str
    # Name of the ID token claim carrying group memberships, or null if
    # group-to-role auto-mapping isn't configured for this provider (see
    # SSOGroupRoleMapping).
    group_claim: str | None
    # client_secret is deliberately never returned once set.
    # True when the stored settings can't be decrypted with the current key
    # and salt. The issuer, client ID and scopes are stored encrypted with
    # the secret, so they come back empty and must be entered again with a
    # new secret.
    secret_unreadable: bool = False

    @classmethod
    def from_config(cls, config: SSOProviderConfig) -> "SSOProviderPublic":
        raw = read_provider_config(config.config)
        if raw is None:
            return cls(
                id=config.id,
                protocol=config.protocol,
                name=config.name,
                enabled=config.enabled,
                issuer="",
                client_id="",
                scopes="openid email profile",
                group_claim=None,
                secret_unreadable=True,
            )
        return cls(
            id=config.id,
            protocol=config.protocol,
            name=config.name,
            enabled=config.enabled,
            issuer=raw["issuer"],
            client_id=raw["client_id"],
            scopes=raw.get("scopes", "openid email profile"),
            group_claim=raw.get("group_claim") or None,
        )


class SSOProviderCreate(BaseModel):
    name: str
    issuer: str
    client_id: str
    client_secret: str
    scopes: str = "openid email profile"
    group_claim: str | None = None
    enabled: bool = False


class SSOProviderUpdate(BaseModel):
    name: str | None = None
    issuer: str | None = None
    client_id: str | None = None
    # Only overwrites the stored secret if provided — omitting it keeps the
    # existing one, so editing the issuer/name doesn't force re-entering it.
    client_secret: str | None = None
    scopes: str | None = None
    # Empty string clears it (disables group mapping); omit to leave
    # whatever's currently configured unchanged.
    group_claim: str | None = None
    enabled: bool | None = None


class ConnectionCheckResult(BaseModel):
    ok: bool
    detail: str


def _encrypt_config(
    *, issuer: str, client_id: str, client_secret: str, scopes: str, group_claim: str | None
) -> str:
    return encrypt_secret(
        json.dumps(
            {
                "issuer": issuer,
                "client_id": client_id,
                "client_secret": client_secret,
                "scopes": scopes,
                "group_claim": group_claim,
            }
        )
    )


def _assert_single_enabled(session: Session, *, enabled: bool, exclude_id: int | None = None):
    # Only one SSO provider can be enabled at a time: the login flow needs to
    # unambiguously pick "the" active provider, so this is enforced here
    # rather than left as a documentation-only convention.
    if not enabled:
        return
    query = select(SSOProviderConfig).where(SSOProviderConfig.enabled.is_(True))
    if exclude_id is not None:
        query = query.where(SSOProviderConfig.id != exclude_id)
    if session.exec(query).first() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Another SSO provider is already enabled — disable it first",
        )


def _require_trust_change_within_authority(session: Session, user: User) -> None:
    """Which IdP is trusted (issuer, client id), which claim carries group
    names, and whether a provider is live decide who receives every group
    mapping's role. A delegated SSO admin could otherwise point them at an
    IdP (or a claim) they control and sign in with any mapped group --
    including one a super admin mapped to a role far above their own. So
    those changes require every existing mapping to be within the actor's
    authority, the same bar as creating such a mapping directly."""
    if user.role.is_super_admin:
        return
    for mapping in session.exec(select(SSOGroupRoleMapping)).all():
        role = session.get(Role, mapping.role_id)
        if role is not None and not role_within_authority(session, user, role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Not permitted: a group mapping grants a role with privileges beyond "
                    "your own, so only an admin holding them can change which IdP or "
                    "group claim is trusted"
                ),
            )


def _require_super_admin_to_remove_trust(user: User) -> None:
    """Deleting or turning off the provider changes every SSO account's
    access at once (and signs no one in until another is set up), so only
    a super admin does it."""
    if not user.role.is_super_admin:
        raise forbidden(SUPER_ADMIN_ONLY_DETAIL, reason="super_admin_required", user=user)


def _require_https_issuer(issuer: str) -> None:
    """The issuer must be https:// (app/auth/providers/oidc.py,
    require_https); the endpoints its discovery document names are checked
    before each request to the IdP."""
    try:
        require_https(issuer, "issuer URL")
    except InsecureIdPURLError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


ISSUER_NOT_PUBLIC_DETAIL = "The issuer URL must resolve to a public address."


def _require_public_issuer(issuer: str) -> None:
    """The issuer must resolve only to public addresses, the policy
    _idp_request (app/auth/providers/oidc.py) applies again before each
    request to the IdP, since DNS can change between saving and use. The
    same SSO_ALLOW_HTTP_LOCALHOST exception for a loopback host applies.
    The answer names neither the address nor the resolution error."""
    host = (urlsplit(issuer.strip()).hostname or "").lower()
    if host in _LOOPBACK_HOSTS and get_settings().sso_allow_http_localhost:
        return
    try:
        assert_webhook_url_is_safe(issuer.strip())
    except UnsafeWebhookURLError as exc:
        raise HTTPException(status_code=422, detail=ISSUER_NOT_PUBLIC_DETAIL) from exc


@router.get("", response_model=list[SSOProviderPublic])
def list_providers(user: User = Depends(require_manage), session: Session = Depends(get_session)):
    configs = session.exec(select(SSOProviderConfig)).all()
    return [SSOProviderPublic.from_config(c) for c in configs]


@router.post("", response_model=SSOProviderPublic, status_code=status.HTTP_201_CREATED)
def create_provider(
    payload: SSOProviderCreate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    _assert_single_enabled(session, enabled=payload.enabled)
    _require_trust_change_within_authority(session, user)
    _require_https_issuer(payload.issuer)
    # Resolving the issuer waits on DNS: nothing is written yet, so the read
    # transaction ends here and holds no connection during the wait.
    end_transaction(session)
    _require_public_issuer(payload.issuer)

    config = SSOProviderConfig(
        protocol=SSOProtocol.oidc,
        name=payload.name,
        config=_encrypt_config(
            issuer=payload.issuer,
            client_id=payload.client_id,
            client_secret=payload.client_secret,
            scopes=payload.scopes,
            group_claim=payload.group_claim,
        ),
        enabled=payload.enabled,
    )
    session.add(config)
    session.flush()

    record_audit_event(
        session,
        user_id=user.id,
        action="sso_provider.create",
        target_type="sso_provider",
        target_id=config.id,
        metadata={"name": payload.name, "enabled": payload.enabled},
    )
    session.commit()
    clear_discovery_cache()
    session.refresh(config)
    return SSOProviderPublic.from_config(config)


class GroupRoleMappingPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order: int
    group_name: str
    role_id: int
    # None when the role is beyond the caller's authority (a delegated admin
    # doesn't see it in the roles list either): role_outside_authority.
    role_name: str | None
    role_outside_authority: bool = False


class GroupRoleMappingCreate(BaseModel):
    order: int
    group_name: str
    role_id: int


class GroupRoleMappingUpdate(BaseModel):
    order: int | None = None
    group_name: str | None = None
    role_id: int | None = None


def _mapping_public(
    mapping: SSOGroupRoleMapping, role_name: str | None, *, outside_authority: bool = False
) -> GroupRoleMappingPublic:
    return GroupRoleMappingPublic(
        id=mapping.id,
        order=mapping.order,
        group_name=mapping.group_name,
        role_id=mapping.role_id,
        role_name=None if outside_authority else role_name,
        role_outside_authority=outside_authority,
    )


def _require_role_exists(session: Session, role_id: int) -> Role:
    role = session.get(Role, role_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
    return role


def _require_mappable_role(session: Session, user: User, role_id: int) -> Role:
    """A group mapping hands its role to everyone in that IdP group on their
    next login, so it's held to the same rule as assigning a role directly
    (see rbac.role_within_authority) -- otherwise manage_sso alone could
    map a group to Super Admin."""
    role = session.get(Role, role_id)
    if role is None:
        raise not_found("Role not found", user=user)
    require_role_within_authority(session, user, role)
    return role


MAPPING_ORDER_BEYOND_AUTHORITY = (
    "Not permitted: a mapping to a role beyond your own comes at or before this position"
)


def _require_order_within_authority(
    session: Session, user: User, *, orders: list[int], mapping_id: int | None = None
) -> None:
    """The last matching mapping wins, so a mapping overrides every mapping
    at or before its position for whoever is in both groups, and removing or
    moving it uncovers them. Checking only the touched mapping's own role
    would let a delegated admin take a super-admin role away (a catch-all
    group mapped to a lesser role at the end) or hand one out (deleting the
    lesser mapping that overrode it). So, short of super admin, a mapping
    can only be created, changed or deleted when every other mapping at or
    before the highest of its old and new positions is within the actor's
    authority."""
    if user.role.is_super_admin:
        return
    bound = max(orders)
    query = select(SSOGroupRoleMapping).where(SSOGroupRoleMapping.order <= bound)
    if mapping_id is not None:
        query = query.where(SSOGroupRoleMapping.id != mapping_id)
    checked: dict[int, bool] = {}
    for other in session.exec(query).all():
        if other.role_id not in checked:
            role = session.get(Role, other.role_id)
            checked[other.role_id] = role is None or role_within_authority(session, user, role)
        if not checked[other.role_id]:
            raise forbidden(
                MAPPING_ORDER_BEYOND_AUTHORITY,
                reason="mapping_order_beyond_authority",
                user=user,
            )


# Registered before "/{provider_id}" below -- FastAPI/Starlette match routes
# in registration order, and "/{provider_id}" would otherwise shadow
# "/group-mappings" (a single path segment matches the dynamic param too),
# turning every request here into a 422 from trying to parse
# "group-mappings" as an int.
@router.get("/group-mappings", response_model=list[GroupRoleMappingPublic])
def list_group_mappings(
    user: User = Depends(require_manage), session: Session = Depends(get_session)
):
    """Every mapping, in order. Short of super admin, a mapping whose role
    the roles list hides from the caller (beyond their authority, see
    rbac.role_within_authority) doesn't name it: role_name is null and
    role_outside_authority is true."""
    mappings = session.exec(select(SSOGroupRoleMapping).order_by(SSOGroupRoleMapping.order)).all()
    roles_by_id = {r.id: r for r in session.exec(select(Role)).all()}
    outside: dict[int, bool] = {}
    if not user.role.is_super_admin:
        for role_id in {m.role_id for m in mappings} & roles_by_id.keys():
            outside[role_id] = not role_within_authority(session, user, roles_by_id[role_id])
    return [
        _mapping_public(
            m,
            roles_by_id[m.role_id].name if m.role_id in roles_by_id else f"#{m.role_id}",
            outside_authority=outside.get(m.role_id, False),
        )
        for m in mappings
    ]


@router.post(
    "/group-mappings", response_model=GroupRoleMappingPublic, status_code=status.HTTP_201_CREATED
)
def create_group_mapping(
    payload: GroupRoleMappingCreate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    role = _require_mappable_role(session, user, payload.role_id)
    _require_order_within_authority(session, user, orders=[payload.order])
    mapping = SSOGroupRoleMapping(
        order=payload.order, group_name=payload.group_name, role_id=payload.role_id
    )
    session.add(mapping)
    session.flush()

    record_audit_event(
        session,
        user_id=user.id,
        action="sso_group_mapping.create",
        target_type="sso_group_mapping",
        target_id=mapping.id,
        metadata={"group_name": payload.group_name, "role_id": payload.role_id},
    )
    session.commit()
    session.refresh(mapping)
    return _mapping_public(mapping, role.name)


MAPPING_NOT_FOUND = "Mapping not found"


def _get_mapping_or_404(session: Session, user: User, mapping_id: int) -> SSOGroupRoleMapping:
    mapping = session.get(SSOGroupRoleMapping, mapping_id)
    if mapping is None:
        raise not_found(MAPPING_NOT_FOUND, user=user)
    return mapping


def _require_mapping_role_within_authority(
    session: Session, user: User, mapping: SSOGroupRoleMapping
) -> None:
    """A mapping whose role is beyond the actor's authority can't be changed
    or deleted, and is refused with the same 404 as a mapping that doesn't
    exist (audited as `role_beyond_authority`), as every route naming such
    a role answers."""
    role = session.get(Role, mapping.role_id)
    if role is not None and not role_within_authority(session, user, role):
        raise concealed(MAPPING_NOT_FOUND, reason="role_beyond_authority", user=user)


@router.patch("/group-mappings/{mapping_id}", response_model=GroupRoleMappingPublic)
def update_group_mapping(
    mapping_id: int,
    payload: GroupRoleMappingUpdate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    mapping = _get_mapping_or_404(session, user, mapping_id)
    _require_mapping_role_within_authority(session, user, mapping)
    _require_order_within_authority(
        session,
        user,
        orders=[mapping.order, payload.order if payload.order is not None else mapping.order],
        mapping_id=mapping.id,
    )
    if payload.order is not None:
        mapping.order = payload.order
    if payload.group_name is not None:
        mapping.group_name = payload.group_name
    if payload.role_id is not None:
        _require_mappable_role(session, user, payload.role_id)
        mapping.role_id = payload.role_id
    session.add(mapping)

    record_audit_event(
        session,
        user_id=user.id,
        action="sso_group_mapping.update",
        target_type="sso_group_mapping",
        target_id=mapping.id,
    )
    session.commit()
    session.refresh(mapping)
    role = _require_role_exists(session, mapping.role_id)
    return _mapping_public(mapping, role.name)


@router.delete("/group-mappings/{mapping_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_group_mapping(
    mapping_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    mapping = _get_mapping_or_404(session, user, mapping_id)
    # Deleting a mapping takes its role away from the group's members at
    # their next sign-in (they drop to No Access without another match), so
    # it's held to the same rule as creating it: within the actor's
    # authority, which a super-admin role never is for a delegated admin.
    _require_mapping_role_within_authority(session, user, mapping)
    _require_order_within_authority(session, user, orders=[mapping.order], mapping_id=mapping.id)
    session.delete(mapping)

    record_audit_event(
        session,
        user_id=user.id,
        action="sso_group_mapping.delete",
        target_type="sso_group_mapping",
        target_id=mapping_id,
    )
    session.commit()


def _get_or_404(session: Session, provider_id: int) -> SSOProviderConfig:
    config = session.get(SSOProviderConfig, provider_id)
    if config is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SSO provider not found")
    return config


@router.get("/{provider_id}", response_model=SSOProviderPublic)
def get_provider(
    provider_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    return SSOProviderPublic.from_config(_get_or_404(session, provider_id))


@router.patch("/{provider_id}", response_model=SSOProviderPublic)
def update_provider(
    provider_id: int,
    payload: SSOProviderUpdate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    config = _get_or_404(session, provider_id)
    raw = read_provider_config(config.config)
    if raw is None:
        # The stored settings are lost with the old key: everything that was
        # encrypted with them has to come in again before anything is saved.
        if not (payload.issuer and payload.client_id and payload.client_secret):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=UNREADABLE_SECRET_DETAIL,
            )
        raw = {"scopes": "openid email profile", "group_claim": None}

    changes_trust = (
        payload.enabled is True
        or (payload.issuer is not None and payload.issuer != raw.get("issuer"))
        or (payload.client_id is not None and payload.client_id != raw.get("client_id"))
        or (
            payload.group_claim is not None
            and (payload.group_claim or None) != raw.get("group_claim")
        )
    )
    if changes_trust:
        _require_trust_change_within_authority(session, user)
    if payload.enabled is False and config.enabled:
        _require_super_admin_to_remove_trust(user)

    if payload.enabled is not None:
        _assert_single_enabled(session, enabled=payload.enabled, exclude_id=provider_id)
    if payload.issuer is not None:
        _require_https_issuer(payload.issuer)
        if payload.issuer != raw.get("issuer"):
            # Resolving the issuer waits on DNS: every check that reads is
            # done and nothing is changed yet, so the read transaction ends
            # here and holds no connection during the wait.
            end_transaction(session)
            _require_public_issuer(payload.issuer)

    if payload.enabled is not None:
        config.enabled = payload.enabled
    if payload.name is not None:
        config.name = payload.name
    if payload.issuer is not None:
        raw["issuer"] = payload.issuer
    if payload.client_id is not None:
        raw["client_id"] = payload.client_id
    if payload.client_secret is not None:
        raw["client_secret"] = payload.client_secret
    if payload.scopes is not None:
        raw["scopes"] = payload.scopes
    if payload.group_claim is not None:
        raw["group_claim"] = payload.group_claim or None

    config.config = encrypt_secret(json.dumps(raw))
    session.add(config)

    record_audit_event(
        session,
        user_id=user.id,
        action="sso_provider.update",
        target_type="sso_provider",
        target_id=config.id,
    )
    session.commit()
    clear_discovery_cache()
    session.refresh(config)
    return SSOProviderPublic.from_config(config)


@router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_provider(
    provider_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    config = _get_or_404(session, provider_id)
    _require_super_admin_to_remove_trust(user)
    session.delete(config)

    record_audit_event(
        session,
        user_id=user.id,
        action="sso_provider.delete",
        target_type="sso_provider",
        target_id=provider_id,
    )
    session.commit()
    clear_discovery_cache()


@router.post("/{provider_id}/test", response_model=ConnectionCheckResult)
def test_provider(
    provider_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    """Mirrors sources.py's `/check` endpoint: fetches the issuer's discovery
    document and JWKS, the same two requests a real login would make, without
    running the actual auth-code exchange."""
    config = _get_or_404(session, provider_id)
    raw = read_provider_config(config.config)
    if raw is None:
        return ConnectionCheckResult(ok=False, detail=UNREADABLE_SECRET_DETAIL)
    settings = parse_oidc_settings(raw)
    # What went wrong goes to the log, for the admin; the answer is the same
    # whatever it was, so the check can't be used to probe other hosts.
    try:
        discovery = fetch_discovery_document(settings.issuer)
        missing = [name for name in DISCOVERY_ENDPOINTS if name not in discovery]
        if missing:
            logger.warning("sso.test.discovery_incomplete", provider_id=config.id, missing=missing)
            return ConnectionCheckResult(ok=False, detail=IDP_CHECK_FAILED_DETAIL)
        fetch_jwks(discovery["jwks_uri"])
    except IssuerMismatchError:
        # Sign-ins through this provider are refused the same way
        # (api/auth.py); recorded here too, since it can mean the issuer URL
        # points at someone else's discovery document.
        record_audit_event(
            session,
            user_id=user.id,
            action="sso_provider.issuer_mismatch",
            target_type="sso_provider",
            target_id=config.id,
        )
        session.commit()
        logger.warning("sso.test.issuer_mismatch", provider_id=config.id)
        return ConnectionCheckResult(ok=False, detail=IDP_CHECK_FAILED_DETAIL)
    except Exception as exc:  # noqa: BLE001 - logged, answered neutrally
        logger.warning(
            "sso.test.failed", provider_id=config.id, error=type(exc).__name__, detail=str(exc)
        )
        return ConnectionCheckResult(ok=False, detail=IDP_CHECK_FAILED_DETAIL)

    return ConnectionCheckResult(ok=True, detail="Connected")
