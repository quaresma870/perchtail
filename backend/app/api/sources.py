import hashlib
import ntpath
import posixpath
import re
import secrets
from datetime import datetime
from typing import Literal

from cryptography import x509
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete as sa_delete
from sqlalchemy import func
from sqlmodel import Session, select

from app import source_roots, source_status, system_settings
from app.agent_registry import disconnect_after_commit, get_agent_registry
from app.agent_upgrades import delete_runs as delete_agent_upgrade_runs
from app.alerts import drop_scoped_alerts, forget_source
from app.api.archive import SOURCE_DISABLED
from app.api.auth import get_current_active_user
from app.api.routing import ReleasingRoute
from app.api.text_fields import MultiLineText, SingleLineText
from app.audit import record_audit_event
from app.auth.models import AuditLog, Capability, GlobalCapability, ScopeType, User
from app.auth.rbac import (
    AccessDecision,
    FolderVisibilityContext,
    build_folder_visibility_context,
    concealed,
    customer_in_reach,
    delete_scope_grants,
    folder_in_reach,
    folder_path_boundary,
    get_source_in_reach,
    holds_capability_at,
    move_keeps_access_within,
    record_access_denied,
    require_capability,
    require_global_capability,
    resolve_capability,
    resolve_source_access,
    visible_source_ids,
)
from app.collectors import local as local_collector
from app.collectors import smb as smb_collector
from app.collectors import smb_shares
from app.collectors import ssh as ssh_collector
from app.collectors import winrm as winrm_collector
from app.collectors.base import SourceError, SourceNotFoundError, SourceUnreachableError
from app.collectors.errors import translate_smb, translate_winrm, translated
from app.collectors.registry import CONNECTORS
from app.crypto import encrypt_credential
from app.db import all_detached, all_rows, end_transaction, get_session
from app.logging_config import get_logger
from app.models import (
    Customer,
    FileNameEntry,
    Folder,
    Protocol,
    Rule,
    SeverityPattern,
    Source,
)
from app.name_index import drop_source_names, index_in_background
from app.redaction_rules import delete_source_redaction
from app.source_pins import SourcePins, remove_unused_pins
from app.timeutils import utcnow
from app.version import APP_VERSION
from app.versions import is_newer

router = APIRouter(prefix="/sources", tags=["sources"], route_class=ReleasingRoute)
logger = get_logger(__name__)

require_manage = require_global_capability(GlobalCapability.create_source, get_current_active_user)

_CONNECTORS = CONNECTORS


class FolderPathEntry(BaseModel):
    id: int
    name: str


_MAX_CA_PEM = 64 * 1024


class SourceRootModel(BaseModel):
    label: SingleLineText
    path: SingleLineText


class AgentConnectionReplaced(BaseModel):
    previous_address: str | None
    address: str | None
    at: datetime


class SourcePublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    customer_id: int | None
    customer_name: str | None
    folder_id: int | None
    folder_name: str | None
    folder_path: list[FolderPathEntry]
    protocol: Protocol
    host: str
    port: int | None
    base_path: str
    roots: list[SourceRootModel] = []
    # WinRM (#169): the stored choice (null = inferred from the port) and
    # what is actually used.
    winrm_scheme: Literal["https", "http"] | None = None
    winrm_effective_scheme: Literal["https", "http"] | None = None
    # The JEA endpoint (#169), or null for the WinRS shell.
    winrm_configuration: str | None = None
    tls_ca_pem: str | None = None
    # SMB: require signed messages, ask for SMB 3 encryption.
    smb_require_signing: bool = True
    smb_encrypt: bool = False
    enabled: bool
    is_system: bool
    rule_count: int
    has_credential: bool
    # When the credential was last set (#248); null if unknown or none.
    credential_updated_at: datetime | None = None
    has_agent_token: bool
    agent_connected: bool
    agent_last_seen_at: datetime | None
    agent_os: str | None
    # The version the agent reported (#215), and whether it's older than this
    # server: the agent should then be upgraded (0.5.3+ agents stream large
    # files, for example).
    agent_version: str | None
    agent_outdated: bool
    # What the agent last announced it can do (#382, #249): "redaction/1"
    # when it redacts on its host; empty for an older agent, which leaves
    # redaction to the server.
    agent_features: list[str] = []
    # Reachability (#276): "ok", "failing" or "unknown"; for an agent source,
    # its live connection ("ok" connected, "failing" not). When it was last
    # known, and the public reason when failing.
    status: str
    status_checked_at: datetime | None
    status_message: str | None
    # File-name index (#304): on/off, when it last listed the source, how
    # many files it found, and why the last pass stopped short (None = it
    # reached every folder).
    name_index_enabled: bool
    name_indexed_at: datetime | None
    name_index_files: int | None
    name_index_message: str | None
    # Agent sources: set when the agent's connection was replaced by one
    # from another address (two agents may share the token), until the next
    # connection that replaces none. Only for users with manage_source.
    agent_connection_replaced: AgentConnectionReplaced | None = None
    # What the requesting user may do on this source (view, download,
    # manage_rules, run_now, manage_source), so the UI can hide actions it would refuse --
    # e.g. Download buttons for a view-only role (#174). Informational only:
    # every endpoint still checks on its own.
    my_capabilities: list[Capability] = []


class SourceCreate(BaseModel):
    name: SingleLineText
    customer_id: int | None = None
    folder_id: int | None = None
    protocol: Protocol
    host: SingleLineText
    port: int | None = None
    base_path: SingleLineText
    # Two or more folders read by one source (#161); see app/source_roots.py.
    # When given, base_path is ignored and the first root's path is used.
    roots: list[SourceRootModel] | None = None
    winrm_scheme: Literal["https", "http"] | None = None
    winrm_configuration: SingleLineText | None = None
    tls_ca_pem: MultiLineText | None = Field(default=None, max_length=_MAX_CA_PEM)
    # SMB only: signing required by default, encryption off.
    smb_require_signing: bool = True
    smb_encrypt: bool = False
    enabled: bool = True
    # Per-protocol JSON blob (SSH: username + private_key|password; SMB/WinRM:
    # username + password); omitted entirely for `local`, which needs none.
    credential: dict | None = None
    name_index_enabled: bool = True


class SourceUpdate(BaseModel):
    name: SingleLineText | None = None
    customer_id: int | None = None
    folder_id: int | None = None
    host: SingleLineText | None = None
    port: int | None = None
    base_path: SingleLineText | None = None
    # [] or a single entry turns a multi-root source back into a plain one.
    roots: list[SourceRootModel] | None = None
    winrm_scheme: Literal["https", "http"] | None = None
    # "" goes back to the WinRS shell.
    winrm_configuration: SingleLineText | None = None
    # "" removes the CA certificate.
    tls_ca_pem: MultiLineText | None = Field(default=None, max_length=_MAX_CA_PEM)
    smb_require_signing: bool | None = None
    smb_encrypt: bool | None = None
    enabled: bool | None = None
    credential: dict | None = None
    name_index_enabled: bool | None = None


class ConnectionCheckResult(BaseModel):
    ok: bool
    detail: str


def _folder_path(
    ctx: FolderVisibilityContext, folder_id: int | None, boundary_folder_id: int | None
) -> list[FolderPathEntry]:
    """Ancestor chain for `folder_id`, root-to-leaf, excluding the customer
    itself -- lets a client reconstruct the nested customer/folder tree for
    whatever sources it's RBAC-visible for, without a separate admin-gated
    `/folders` call. Stops at `boundary_folder_id` (see
    `rbac.folder_path_boundary`) rather than always walking to the very
    top, so a narrow folder- or source-scoped grant doesn't leak the names
    of ancestor folders above its own scope. Reads from `ctx.folders_by_id`
    (built once per request) instead of each folder's lazy-loaded
    `parent_folder` relationship, so this doesn't cost a DB round trip per
    ancestor per source when serializing a whole source list."""
    chain: list[Folder] = []
    node_id = folder_id
    while node_id is not None:
        folder = ctx.folders_by_id.get(node_id)
        if folder is None:
            break
        chain.append(folder)
        if folder.id == boundary_folder_id:
            break
        node_id = folder.parent_folder_id
    chain.reverse()
    return [FolderPathEntry(id=f.id, name=f.name) for f in chain]


def _status_fields(source: Source) -> dict:
    if source.protocol == Protocol.agent:
        connected = get_agent_registry().is_connected(source.id)
        return {
            "status": "ok" if connected else "failing",
            "status_checked_at": source.agent_last_seen_at,
            "status_message": None if connected else "The agent isn't connected",
        }
    return {
        "status": source.status or "unknown",
        "status_checked_at": source.status_checked_at,
        "status_message": source.status_message,
    }


def _rule_counts(session: Session, source_ids: list[int]) -> dict[int, int]:
    """How many rules each source has, in one query (a source without
    rules is missing from the map)."""
    if not source_ids:
        return {}
    rows = all_rows(
        session,
        select(Rule.source_id, func.count())
        .where(Rule.source_id.in_(source_ids))
        .group_by(Rule.source_id),
    )
    return {source_id: count for source_id, count in rows}


def _to_public_list(
    session: Session,
    sources: list[Source],
    folder_ctx: FolderVisibilityContext,
    user: User,
    decisions: dict[int, AccessDecision] | None = None,
) -> list[SourcePublic]:
    """Several sources at once: their rule counts are read in one query,
    not one per source, and `decisions` (what the user holds on each
    source, when the caller already resolved it) is reused, so listing
    hundreds of sources stays cheap."""
    counts = _rule_counts(session, [s.id for s in sources])
    customer_names = dict(all_rows(session, select(Customer.id, Customer.name)))
    decisions = decisions or {}
    return [
        _to_public(
            session,
            s,
            folder_ctx,
            user,
            rule_count=counts.get(s.id, 0),
            decision=decisions.get(s.id),
            customer_names=customer_names,
        )
        for s in sources
    ]


def _to_public(
    session: Session,
    source: Source,
    folder_ctx: FolderVisibilityContext,
    user: User | None = None,
    *,
    rule_count: int | None = None,
    decision: AccessDecision | None = None,
    customer_names: dict[int, str] | None = None,
) -> SourcePublic:
    """`source` may be outside the session (`all_detached`, for a list):
    the names of its customer and folder are then taken from
    `customer_names` and `folder_ctx`, not from its relationships."""
    if rule_count is None:
        rule_count = _rule_counts(session, [source.id]).get(source.id, 0)
    # What the user holds on the source, resolved once (resolve_capability
    # resolves the same for each capability), in Capability's order.
    if decision is None and user is not None:
        decision = resolve_source_access(session, user, source)
    boundary = folder_path_boundary(folder_ctx, source, decision)
    held = decision.capabilities if decision is not None else frozenset()
    capabilities = [c for c in Capability if c in held]
    replaced = None
    if source.protocol == Protocol.agent and Capability.manage_source in capabilities:
        warning = get_agent_registry().connection_replaced(source.id)
        if warning is not None:
            replaced = AgentConnectionReplaced(
                previous_address=warning.previous_address,
                address=warning.address,
                at=warning.at,
            )
    if source.customer_id is None:
        customer_name = None
    elif customer_names is not None:
        customer_name = customer_names.get(source.customer_id)
    else:
        customer_name = source.customer.name if source.customer else None
    folder = folder_ctx.folders_by_id.get(source.folder_id) if source.folder_id else None
    return SourcePublic(
        id=source.id,
        name=source.name,
        customer_id=source.customer_id,
        customer_name=customer_name,
        folder_id=source.folder_id,
        folder_name=folder.name if folder else None,
        folder_path=_folder_path(folder_ctx, source.folder_id, boundary),
        protocol=source.protocol,
        host=source.host,
        port=source.port,
        base_path=source.base_path,
        roots=[SourceRootModel(**r) for r in source_roots.roots_of(source)],
        winrm_scheme=source.winrm_scheme,
        winrm_configuration=source.winrm_configuration,
        winrm_effective_scheme=(
            winrm_collector.endpoint(source)[0] if source.protocol == Protocol.winrm else None
        ),
        tls_ca_pem=source.tls_ca_pem,
        smb_require_signing=source.smb_require_signing,
        smb_encrypt=source.smb_encrypt,
        enabled=source.enabled,
        is_system=source.is_system,
        rule_count=rule_count,
        has_credential=source.credential_ref is not None,
        credential_updated_at=source.credential_updated_at,
        has_agent_token=source.agent_token_hash is not None,
        agent_connected=(
            source.protocol == Protocol.agent and get_agent_registry().is_connected(source.id)
        ),
        agent_last_seen_at=source.agent_last_seen_at,
        agent_os=source.agent_os,
        agent_version=source.agent_version,
        agent_outdated=is_newer(APP_VERSION, source.agent_version),
        agent_features=source.agent_features.split(",") if source.agent_features else [],
        **_status_fields(source),
        name_index_enabled=source.name_index_enabled,
        name_indexed_at=source.name_indexed_at,
        name_index_files=source.name_index_files,
        name_index_message=source.name_index_message,
        agent_connection_replaced=replaced,
        my_capabilities=capabilities,
    )


def _require_not_system(source: Source) -> None:
    # Per CLAUDE.md's "Built-in log viewer" section: the seeded system source
    # is non-editable, non-deletable, and its rules aren't user-configurable.
    if source.is_system:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="System sources cannot be modified"
        )


def _require_allowed_local_base_path(base_path: str) -> None:
    """See Settings.local_source_roots: an admin-created local-disk source
    may only point under a directory the server operator has explicitly
    allowed via the environment -- never anywhere else on this host."""
    if not local_collector.base_path_allowed(base_path):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Local-disk sources must point under a directory the server operator "
                "has allowed via LOCAL_SOURCE_ROOTS"
            ),
        )


_DRIVE_PATH = winrm_collector.DRIVE_PATH
_ADMIN_SHARE = re.compile(r"^([A-Za-z]\$|ADMIN\$|IPC\$)$", re.IGNORECASE)


CREDENTIAL_REQUIRED_FOR_NEW_HOST = (
    "Enter the credential again to use a different host or port: the saved one is only "
    "sent to the host and port it was saved for"
)


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def _validate_base_path(protocol: Protocol, base_path: str) -> str:
    """Catches the base paths that can never work for a protocol, with a
    message that says what to enter instead (#159). Only checked when a
    path is set or changed, so existing sources keep loading."""
    path = base_path.strip()
    if any(ord(c) < 32 for c in path):
        raise _bad_request("Base path contains control characters")
    if protocol == Protocol.smb:
        if not path:
            raise _bad_request(
                "SMB Base path is the share name, optionally with a folder inside it "
                "(e.g. Logs or Logs\\App) -- use Browse to pick one"
            )
        if _DRIVE_PATH.match(path):
            raise _bad_request(
                "SMB Base path is a share name, not a drive path like C:\\Logs. Share the log "
                "folder on the server (see docs/source-setup.md), or use the push agent to read "
                "a drive path"
            )
        if path.startswith(("\\\\", "//")):
            raise _bad_request(
                "SMB Base path is the share name only -- the server goes in Host, not in the path"
            )
        share = re.split(r"[\\/]", path)[0]
        if _ADMIN_SHARE.match(share):
            raise _bad_request(
                f"{share} is an administrative share. Share exactly the log folder instead "
                "(see docs/source-setup.md) so the account can't read the whole disk"
            )
    elif protocol == Protocol.winrm:
        # A drive path only: a UNC path (\\server\share) or a device path
        # (\\?\..., \\.\...) would have the WinRM host reach out to another
        # machine with its own credentials.
        if not _DRIVE_PATH.match(path):
            raise _bad_request(
                "WinRM Base path must be an absolute Windows path on a drive, e.g. D:\\Logs\\App"
            )
    elif protocol == Protocol.local:
        _require_allowed_local_base_path(path)
    return source_roots.normalize_root_path(protocol, path)


def _validate_roots(
    protocol: Protocol,
    roots: list[SourceRootModel],
    max_roots: int = source_roots.HARD_MAX_ROOTS,
) -> list[dict] | None:
    """None for zero or one root (a plain single-folder source). `max_roots`
    is the configured limit (source_roots.max_roots); callers that check the
    count themselves leave it at the hard cap."""
    if len(roots) <= 1:
        return None
    if protocol == Protocol.agent:
        raise _bad_request("A push-agent source serves a single folder; it can't have several")
    if len(roots) > max_roots:
        raise _bad_request(source_roots.roots_limit_message(max_roots))
    seen: set[str] = set()
    out = []
    for root in roots:
        label = root.label.strip()
        if not source_roots.valid_label(label):
            raise _bad_request(
                f"Folder label {label!r} must be 1-64 letters, digits, spaces, dots, dashes "
                "or underscores, starting with a letter or digit"
            )
        if label.lower() in seen:
            raise _bad_request(f"Folder label {label!r} is used twice")
        seen.add(label.lower())
        out.append({"label": label, "path": _validate_base_path(protocol, root.path)})
    return out


def _reject_encrypted_private_key(credential: dict | None) -> None:
    """There's nowhere to keep a passphrase, so a passphrase-protected key
    would only fail on every connection: refused when it's saved."""
    private_key = (credential or {}).get("private_key")
    if not isinstance(private_key, str) or not private_key:
        return
    if ssh_collector.is_encrypted_private_key(private_key):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ssh_collector.ENCRYPTED_PRIVATE_KEY_DETAIL,
        )


def _validate_ca_pem(protocol: Protocol, pem: str | None) -> str | None:
    """None/"" clears it; anything else must be PEM certificates (#169)."""
    if not pem or not pem.strip():
        return None
    if protocol != Protocol.winrm:
        raise _bad_request("A CA certificate is only used by WinRM sources over HTTPS")
    try:
        certificates = x509.load_pem_x509_certificates(pem.strip().encode())
    except ValueError as exc:
        raise _bad_request(f"CA certificate isn't valid PEM: {exc}") from exc
    if not certificates:
        raise _bad_request("CA certificate contains no certificate")
    return pem.strip() + "\n"


_CONFIGURATION_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _validate_winrm_configuration(protocol: Protocol, name: str | None) -> str | None:
    """A PowerShell session configuration name (#169), or None for the WinRS
    shell. Only letters, digits, dot, dash and underscore: it goes into the
    WSMan resource URI."""
    name = (name or "").strip() or None
    if name is None:
        return None
    if protocol != Protocol.winrm:
        raise _bad_request("winrm_configuration only applies to WinRM sources")
    if not _CONFIGURATION_NAME.match(name):
        raise _bad_request("The JEA endpoint name can only have letters, digits, '.', '-' and '_'")
    return name


def _smb_options(protocol: Protocol, require_signing: bool, encrypt: bool) -> dict:
    """The SMB signing and encryption options, refused on another protocol
    when they differ from the defaults (signing required, no encryption)."""
    if protocol != Protocol.smb and (not require_signing or encrypt):
        raise _bad_request("SMB signing and encryption only apply to SMB sources")
    return {"smb_require_signing": require_signing, "smb_encrypt": encrypt}


def _validate_winrm_scheme(protocol: Protocol, scheme: str | None) -> str | None:
    if scheme is not None and protocol != Protocol.winrm:
        raise _bad_request("winrm_scheme only applies to WinRM sources")
    return scheme


def _location(source: Source) -> dict:
    return {
        "host": source.host,
        "port": source.port,
        "base_path": source.base_path,
        "roots": source.roots,
    }


FOLDER_CUSTOMER_MISMATCH = "folder_id must belong to customer_id"


def _validate_scope(
    session: Session, user: User, *, customer_id: int | None, folder_id: int | None
) -> None:
    """The customer or folder must exist; one outside the caller's reach
    answers exactly like one that doesn't, so the answer can't tell which
    ids exist. A source in a folder belongs to the folder's customer: any
    other customer_id, or none, is refused, so the source can't sit in a
    folder while escaping its customer's grants."""
    if folder_id is not None:
        folder = session.get(Folder, folder_id)
        if folder is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Folder not found")
        if not folder_in_reach(session, user, folder_id):
            raise concealed("Folder not found", reason="folder_out_of_reach", user=user)
        if folder.customer_id != customer_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=FOLDER_CUSTOMER_MISMATCH,
            )
    elif customer_id is not None:
        if session.get(Customer, customer_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found")
        if not customer_in_reach(session, user, customer_id):
            raise concealed("Customer not found", reason="customer_out_of_reach", user=user)


MANAGE_EXISTING_SOURCE_REFUSED = (
    "You need manage sources on this source (and where you're moving it) to change it."
)
CREATE_SOURCE_REFUSED = "You need manage sources where you're adding this source."


def can_manage_existing_source(session: Session, user: User, source: Source) -> bool:
    return resolve_capability(session, user, source, Capability.manage_source)


def require_manage_existing_source(session: Session, user: User, source: Source) -> None:
    """create_source lets a role add sources; changing an existing one
    (editing, moving, deleting it, its agent token or credential, upgrading
    its agent, or browsing with its saved credential) also needs
    manage_source on that source, by the usual grant resolution -- otherwise
    create_source alone would reach every source, including ones the role
    can't even see."""
    if not can_manage_existing_source(session, user, source):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=MANAGE_EXISTING_SOURCE_REFUSED
        )


def _require_manage_destination(
    session: Session, user: User, source: Source, *, customer_id: int | None, folder_id: int | None
) -> None:
    """Moving a source also needs manage_source where it goes: the grant
    resolution as if the source were already there (the destination folder,
    its ancestors, then the customer). Nor may the move give the mover more
    on the source than they have where it is now (see
    move_keeps_access_within)."""
    if not holds_capability_at(
        session,
        user,
        folder_id=folder_id,
        customer_id=customer_id,
        capability=Capability.manage_source,
    ) or not move_keeps_access_within(
        session,
        user,
        scope_type=ScopeType.source,
        scope_id=source.id,
        from_folder_id=source.folder_id,
        from_customer_id=source.customer_id,
        to_folder_id=folder_id,
        to_customer_id=customer_id,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=MANAGE_EXISTING_SOURCE_REFUSED
        )


@router.get("", response_model=list[SourcePublic])
def list_sources(
    user: User = Depends(get_current_active_user), session: Session = Depends(get_session)
):
    # The sources the user may view (all of them for a super admin, as
    # visible_source_ids decides), each resolved once for the whole answer.
    folder_ctx = build_folder_visibility_context(session, user)
    where = [] if folder_ctx.is_super_admin else [Source.is_system.is_(False)]
    candidates = sorted(all_detached(session, Source, *where), key=lambda s: s.id)
    decisions = {s.id: resolve_source_access(session, user, s) for s in candidates}
    sources = [s for s in candidates if Capability.view in decisions[s.id].capabilities]
    return _to_public_list(session, sources, folder_ctx, user, decisions)


@router.get("/recent", response_model=list[SourcePublic])
def list_recent_sources(
    limit: int = 8,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """Sources this user has opened recently (browsed to the root of),
    most-recent-first and deduped to one entry per source -- powers the
    connections home page's "Recent" column (see archive.py's browse(),
    which is what records the underlying `source.open` AuditLog events).
    Re-checks current visibility so a revoked grant can't leak a source
    through here even if it was opened before the grant was pulled. Must be
    registered before GET /{source_id} so "recent" isn't swallowed as a
    source_id path param.
    """
    visible = visible_source_ids(session, user)
    if visible is not None and not visible:
        return []

    # A generous but bounded window, not the user's whole history -- same
    # "safety valve, not a design goal" spirit as the scratch size guard.
    events = session.exec(
        select(AuditLog)
        .where(AuditLog.user_id == user.id, AuditLog.action == "source.open")
        .order_by(AuditLog.timestamp.desc())
        .limit(max(limit * 20, 100))
    ).all()

    ordered_ids: list[int] = []
    seen: set[int] = set()
    for event in events:
        source_id = event.target_id
        if source_id is None or source_id in seen:
            continue
        if visible is not None and source_id not in visible:
            continue
        seen.add(source_id)
        ordered_ids.append(source_id)
        if len(ordered_ids) >= limit:
            break

    if not ordered_ids:
        return []
    sources_by_id = {
        s.id: s for s in session.exec(select(Source).where(Source.id.in_(ordered_ids))).all()
    }
    folder_ctx = build_folder_visibility_context(session, user)
    recent = [sources_by_id[sid] for sid in ordered_ids if sid in sources_by_id]
    return _to_public_list(session, recent, folder_ctx, user)


@router.get("/{source_id}", response_model=SourcePublic)
def get_source(
    source: Source = Depends(require_capability(Capability.view, get_current_active_user)),
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    return _to_public(session, source, build_folder_visibility_context(session, user), user)


@router.post("", response_model=SourcePublic, status_code=status.HTTP_201_CREATED)
def create_source(
    payload: SourceCreate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    _validate_scope(session, user, customer_id=payload.customer_id, folder_id=payload.folder_id)
    # Adding a source also needs manage_source where it lands, by the grant
    # resolution it will get there: create_source alone would otherwise put
    # a source under any customer. With no customer and no folder there is
    # no scope to hold it at, so only a super admin adds one.
    if not holds_capability_at(
        session,
        user,
        folder_id=payload.folder_id,
        customer_id=payload.customer_id,
        capability=Capability.manage_source,
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=CREATE_SOURCE_REFUSED)
    _reject_encrypted_private_key(payload.credential)
    roots = _validate_roots(payload.protocol, payload.roots or [], source_roots.max_roots(session))
    if roots:
        base_path = roots[0]["path"]
    elif payload.roots:
        base_path = _validate_base_path(payload.protocol, payload.roots[0].path)
    else:
        # An agent's too, as the import checks it (config_transfer): what
        # the editor saves can be exported and imported again.
        base_path = _validate_base_path(payload.protocol, payload.base_path)

    source = Source(
        name=payload.name,
        customer_id=payload.customer_id,
        folder_id=payload.folder_id,
        protocol=payload.protocol,
        host=payload.host,
        port=payload.port,
        base_path=base_path,
        roots=roots,
        winrm_configuration=_validate_winrm_configuration(
            payload.protocol, payload.winrm_configuration
        ),
        winrm_scheme=_validate_winrm_scheme(payload.protocol, payload.winrm_scheme)
        # New WinRM sources always store a scheme: the one asked for, or the
        # one the port implied before 0.5.0.
        or (
            winrm_collector.endpoint(
                Source(name="", protocol=Protocol.winrm, host="", base_path="", port=payload.port)
            )[0]
            if payload.protocol == Protocol.winrm
            else None
        ),
        tls_ca_pem=_validate_ca_pem(payload.protocol, payload.tls_ca_pem),
        **_smb_options(payload.protocol, payload.smb_require_signing, payload.smb_encrypt),
        enabled=payload.enabled,
        credential_ref=encrypt_credential(payload.credential) if payload.credential else None,
        credential_updated_at=utcnow() if payload.credential else None,
        name_index_enabled=payload.name_index_enabled,
    )
    session.add(source)
    session.flush()
    record_audit_event(
        session,
        user_id=user.id,
        action="source.create",
        target_type="source",
        target_id=source.id,
        metadata={
            "name": source.name,
            "protocol": source.protocol,
            "host": source.host,
            "base_path": source.base_path,
            **({"roots": roots} if roots else {}),
            **(
                {
                    "smb_require_signing": source.smb_require_signing,
                    "smb_encrypt": source.smb_encrypt,
                }
                if source.protocol == Protocol.smb
                else {}
            ),
        },
    )
    session.commit()
    session.refresh(source)
    return _to_public(session, source, build_folder_visibility_context(session, user), user)


@router.patch("/{source_id}", response_model=SourcePublic)
def update_source(
    source_id: int,
    payload: SourceUpdate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    source = get_source_in_reach(session, user, source_id)
    _require_not_system(source)
    require_manage_existing_source(session, user, source)
    _reject_encrypted_private_key(payload.credential)

    fields_set = payload.model_fields_set
    old_pins = SourcePins.of(source)
    before = {
        "name": source.name,
        "enabled": source.enabled,
        "winrm_scheme": source.winrm_scheme,
        "winrm_configuration": source.winrm_configuration,
        "smb_require_signing": source.smb_require_signing,
        "smb_encrypt": source.smb_encrypt,
        **_location(source),
    }
    new_customer_id = payload.customer_id if "customer_id" in fields_set else source.customer_id
    new_folder_id = payload.folder_id if "folder_id" in fields_set else source.folder_id
    if "customer_id" in fields_set or "folder_id" in fields_set:
        _validate_scope(session, user, customer_id=new_customer_id, folder_id=new_folder_id)
        if (new_customer_id, new_folder_id) != (source.customer_id, source.folder_id):
            _require_manage_destination(
                session, user, source, customer_id=new_customer_id, folder_id=new_folder_id
            )
        source.customer_id = new_customer_id
        source.folder_id = new_folder_id

    if payload.name is not None:
        source.name = payload.name
    new_host = payload.host if payload.host is not None else source.host
    new_port = payload.port if "port" in fields_set else source.port
    if (
        (new_host, new_port) != (source.host, source.port)
        and source.credential_ref is not None
        and payload.credential is None
    ):
        # The saved credential is only ever sent to the host and port it was
        # saved for: repointing a source would otherwise hand it (an NTLM
        # exchange, a password) to whatever answers at the new address.
        raise _bad_request(CREDENTIAL_REQUIRED_FOR_NEW_HOST)
    source.host = new_host
    source.port = new_port
    if payload.roots is not None:
        # Lowering the limit never locks a source out of editing: it can
        # keep the folders it has, just not add more.
        limit = max(source_roots.max_roots(session), len(source_roots.roots_of(source)))
        roots = _validate_roots(source.protocol, payload.roots, limit)
        source.roots = roots
        if roots:
            source.base_path = roots[0]["path"]
        elif payload.roots:
            source.base_path = _validate_base_path(source.protocol, payload.roots[0].path)
    if payload.base_path is not None and not source_roots.is_multi_root(source):
        if not source_roots.same_path(source.protocol, payload.base_path, source.base_path):
            source.base_path = _validate_base_path(source.protocol, payload.base_path)
    if "winrm_scheme" in fields_set:
        source.winrm_scheme = _validate_winrm_scheme(source.protocol, payload.winrm_scheme)
    configuration_changed = False
    if "winrm_configuration" in fields_set:
        new_configuration = _validate_winrm_configuration(
            source.protocol, payload.winrm_configuration
        )
        configuration_changed = new_configuration != source.winrm_configuration
        source.winrm_configuration = new_configuration
    tls_ca_changed = False
    if "tls_ca_pem" in fields_set:
        new_ca = _validate_ca_pem(source.protocol, payload.tls_ca_pem)
        tls_ca_changed = new_ca != source.tls_ca_pem
        source.tls_ca_pem = new_ca
    smb_changed = False
    if payload.smb_require_signing is not None or payload.smb_encrypt is not None:
        options = _smb_options(
            source.protocol,
            (
                payload.smb_require_signing
                if payload.smb_require_signing is not None
                else source.smb_require_signing
            ),
            payload.smb_encrypt if payload.smb_encrypt is not None else source.smb_encrypt,
        )
        smb_changed = (options["smb_require_signing"], options["smb_encrypt"]) != (
            source.smb_require_signing,
            source.smb_encrypt,
        )
        source.smb_require_signing = options["smb_require_signing"]
        source.smb_encrypt = options["smb_encrypt"]
    if payload.enabled is not None:
        source.enabled = payload.enabled
    if source.protocol == Protocol.agent and not source.enabled:
        disconnect_after_commit(session, source.id, "source disabled")
    if payload.credential is not None:
        source.credential_ref = encrypt_credential(payload.credential)
        source.credential_updated_at = utcnow()
    if payload.name_index_enabled is not None:
        source.name_index_enabled = payload.name_index_enabled
    after = {
        "name": source.name,
        "enabled": source.enabled,
        "winrm_scheme": source.winrm_scheme,
        "winrm_configuration": source.winrm_configuration,
        "smb_require_signing": source.smb_require_signing,
        "smb_encrypt": source.smb_encrypt,
        **_location(source),
    }
    location_changed = any(before[k] != after[k] for k in _location(source))
    if location_changed:
        # A new host or path is a different set of files (#159): how far
        # alerts got into each file no longer applies.
        forget_source(session, source.id)
    if location_changed or not (source.enabled and source.name_index_enabled):
        # The file-name index (#304) follows the same rule: off means its
        # names are dropped now, and another host or path is other files.
        drop_source_names(session, source.id)

    changes = {k: {"from": before[k], "to": after[k]} for k in before if before[k] != after[k]}
    if payload.credential is not None:
        changes["credential"] = "replaced"
    if tls_ca_changed:
        changes["tls_ca_pem"] = "replaced" if source.tls_ca_pem else "removed"
    if (
        location_changed
        or payload.credential is not None
        or tls_ca_changed
        or configuration_changed
        or smb_changed
    ):
        # How the source is reached changed: the old status says nothing
        # about the new settings (#276).
        source.status = source.status_checked_at = source.status_message = None
        source.check_failures = 0
        source.check_backoff_until = None
        source_status.forget(source.id)
    session.add(source)
    record_audit_event(
        session,
        user_id=user.id,
        action="source.update",
        target_type="source",
        target_id=source.id,
        metadata={"changes": changes} if changes else None,
    )
    session.commit()
    if (old_pins.host, old_pins.port) != (source.host, source.port) or tls_ca_changed:
        # The old host's key and the old CA file are no longer this
        # source's; they go unless another source uses them.
        _remove_unused_pins(session, user, source_id, old_pins)
    session.refresh(source)
    return _to_public(session, source, build_folder_visibility_context(session, user), user)


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_source(
    source_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    source = get_source_in_reach(session, user, source_id)
    _require_not_system(source)
    require_manage_existing_source(session, user, source)

    # Everything that points at this source by id goes with it -- nothing may
    # outlive it and resurface under a later source (see app.models.NO_ID_REUSE).
    delete_scope_grants(session, ScopeType.source, source_id, actor_user_id=user.id)
    forget_source(session, source_id)
    session.execute(sa_delete(FileNameEntry).where(FileNameEntry.source_id == source_id))
    drop_scoped_alerts(session, source_id=source_id)
    delete_agent_upgrade_runs(session, source_id)
    for row in session.exec(
        select(SeverityPattern).where(SeverityPattern.source_id == source_id)
    ).all():
        session.delete(row)
    delete_source_redaction(session, source_id)
    if source.protocol == Protocol.agent:
        disconnect_after_commit(session, source_id, "source deleted")
    pins = SourcePins.of(source)
    session.delete(source)
    record_audit_event(
        session,
        user_id=user.id,
        action="source.delete",
        target_type="source",
        target_id=source_id,
    )
    session.commit()
    # Its SSH host key and WinRM CA file go too, unless another source uses
    # them (app/source_pins.py); only after the delete is committed.
    _remove_unused_pins(session, user, source_id, pins)


def _remove_unused_pins(session: Session, user: User, source_id: int, pins: SourcePins) -> None:
    """Removes the host key and CA file a source no longer uses (deleted, or
    pointed at another host, port or CA) when no source uses them, and
    audits what was removed. Call it after the change is committed."""
    removed = remove_unused_pins(session, pins)
    if removed:
        record_audit_event(
            session,
            user_id=user.id,
            action="source.pins_removed",
            target_type="source",
            target_id=source_id,
            metadata={"removed": removed},
        )
        session.commit()


class NameIndexStart(BaseModel):
    started: bool


@router.post(
    "/{source_id}/name-index", response_model=NameIndexStart, status_code=status.HTTP_202_ACCEPTED
)
def index_names_now(
    source: Source = Depends(require_capability(Capability.run_now, get_current_active_user)),
    session: Session = Depends(get_session),
):
    """'Index now' for the file-name index (#304): lists the source's files
    again in the background, without waiting for the next pass. `started`
    is false when a pass for this source is already running."""
    if not system_settings.get_bool(session, "name_index_enabled"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The file-name index is off (Settings → Source defaults)",
        )
    if not (source.enabled and source.name_index_enabled):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The file-name index is off for this source",
        )
    return NameIndexStart(started=index_in_background(source.id))


@router.post("/{source_id}/check", response_model=ConnectionCheckResult)
def check_connection(
    source: Source = Depends(require_capability(Capability.manage_source, get_current_active_user)),
    session: Session = Depends(get_session),
):
    """On-demand reachability check — lists the source's base path through
    its connector. Replaces the pre-pivot "run-now"/"last run" concept from
    CLAUDE.md's original Web UI wording: there is no scheduled sync anymore,
    so there is nothing to run, only a live connection to test (see
    docs/design-decisions.md, "Scope and principles").

    It needs manage_source on the source. The answer is the mapped,
    actionable message (SourceError.public_message) plus the effective base
    path; a closed port, a refused connection and a timeout all get the same
    neutral message, and the raw library error, which can carry UNC paths,
    host keys or internals, only goes to the server log (#170). A disabled
    source is off, so it isn't contacted (409)."""
    if not source.enabled:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=SOURCE_DISABLED)
    connector = _CONNECTORS.get(source.protocol)
    if connector is None:
        return ConnectionCheckResult(ok=False, detail=f"protocol {source.protocol} not supported")

    # Each root of a multi-root source is checked on its own (#161), so the
    # answer names the folder that fails rather than just "failed". The
    # result is also the source's status for everyone (#276).
    roots = source_roots.roots_of(source) or [{"label": None, "path": source.base_path}]
    # The check may take as long as the source does: not on a connection.
    end_transaction(session)
    failed = source_status.check(source, connector)
    source_status.record_check(source.id, failed)
    if failed:
        # source_status.check logged each failure with its raw error.
        failures = [_check_failure_message(source, root, exc) for root, exc in failed]
        return ConnectionCheckResult(ok=False, detail="; ".join(failures))
    if len(roots) > 1:
        return ConnectionCheckResult(ok=True, detail=f"Connected ({len(roots)} folders)")
    return ConnectionCheckResult(ok=True, detail="Connected")


# What a caller is told when a connection couldn't be made, whatever the
# reason (a closed port, a refused connection, a timeout, an error the
# connector doesn't map): the same words, so the answer can't be used to
# probe which ports answer. The reason goes to the server log.
CONNECTION_FAILED = SourceUnreachableError.public_message


def _check_failure_message(source: Source, root: dict, exc: Exception) -> str:
    where = f"base path: {root['path'] or '/'}"
    if root["label"]:
        where = f"folder {root['label']}: {root['path']}"
    if isinstance(exc, SourceError):
        message = f"{exc.public_message} ({where})"
        if source.protocol == Protocol.ssh and isinstance(exc, SourceNotFoundError):
            message += (
                ". If this account has a ChrootDirectory, Base path is relative to the "
                "chroot (usually /)."
            )
    else:
        message = f"{CONNECTION_FAILED} ({where})"
    return message


def _connection_failed(exc: Exception) -> SourceUnreachableError:
    """The neutral error for a connection the folder picker couldn't make
    (see CONNECTION_FAILED); what really happened is kept as its detail,
    which app/api/errors.py logs and never sends."""
    return SourceUnreachableError(f"{type(exc).__name__}: {exc}")


class AgentTokenResult(BaseModel):
    token: str


@router.post("/{source_id}/agent-token", response_model=AgentTokenResult)
def regenerate_agent_token(
    source_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    """Issues a fresh enrollment token for an agent-protocol source (see
    Protocol.agent's docstring in app/models.py). Only the hash is stored —
    same pattern as auth/sessions.py's session tokens — so the plaintext is
    returned here once and never again; regenerating invalidates whatever
    token the agent config was using before, same UX as an admin resetting a
    user's password."""
    source = get_source_in_reach(session, user, source_id)
    require_manage_existing_source(session, user, source)
    if source.protocol != Protocol.agent:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only agent-protocol sources have an enrollment token",
        )

    token = secrets.token_urlsafe(32)
    source.agent_token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    # The agent connected with the old token checked it only then: close
    # that connection, so it has to come back with the new one.
    disconnect_after_commit(session, source.id, "agent token regenerated")
    session.add(source)
    record_audit_event(
        session,
        user_id=user.id,
        action="source.agent_token_regenerate",
        target_type="source",
        target_id=source.id,
    )
    session.commit()
    return AgentTokenResult(token=token)


# --- Base path picker (#159) ---------------------------------------------

_PICKER_PROTOCOLS = (Protocol.ssh, Protocol.smb, Protocol.winrm)
_PICKER_MAX_ENTRIES = 1000


class FolderPickRequest(BaseModel):
    """What to connect to. Either a saved source (`source_id`, whose host,
    port and credential are used unless overridden) or everything needed
    for one that isn't saved yet. `path` is where to list: "" is the top
    (`/` over SSH, the drives over WinRM, the shares over SMB)."""

    source_id: int | None = None
    protocol: Protocol | None = None
    host: str | None = None
    port: int | None = None
    credential: dict | None = None
    winrm_scheme: Literal["https", "http"] | None = None
    winrm_configuration: str | None = None
    tls_ca_pem: str | None = Field(default=None, max_length=_MAX_CA_PEM)
    smb_require_signing: bool | None = None
    smb_encrypt: bool | None = None
    path: str = ""


class FolderPickEntry(BaseModel):
    name: str
    path: str


class FolderPickResult(BaseModel):
    protocol: Protocol
    path: str
    parent: str | None
    # "shares" and "drives" are the SMB and WinRM top levels; everything
    # else is "folders".
    kind: Literal["folders", "shares", "drives"]
    entries: list[FolderPickEntry]
    truncated: bool


def _picker_source(session: Session, user: User, payload: FolderPickRequest) -> Source:
    """The draft source to browse. With `source_id`, that source must be
    within the caller's reach and they must hold manage_source on it,
    whatever credential is used, and its host and port are always the
    saved ones: the request's are ignored, so a saved source can't be used
    to reach another host. Without it, the request says where to connect
    (create_source, checked by the endpoint, is enough for that)."""
    saved = None
    if payload.source_id is not None:
        saved = get_source_in_reach(session, user, payload.source_id)
        _require_not_system(saved)
        require_manage_existing_source(session, user, saved)
    protocol = saved.protocol if saved is not None else payload.protocol
    if protocol not in _PICKER_PROTOCOLS:
        raise _bad_request("Browsing for a folder works with SSH, SMB and WinRM sources")
    if saved is not None:
        host, port = saved.host, saved.port
    else:
        host = (payload.host or "").strip()
        port = payload.port
    if not host:
        raise _bad_request("Enter the host first")

    if payload.credential is not None:
        credential_ref = encrypt_credential(payload.credential)
    elif saved is not None and saved.credential_ref is not None:
        credential_ref = saved.credential_ref
    else:
        raise _bad_request("Enter the credential first")

    scheme = (
        payload.winrm_scheme
        if "winrm_scheme" in payload.model_fields_set
        else (saved.winrm_scheme if saved else None)
    )
    configuration = (
        _validate_winrm_configuration(protocol, payload.winrm_configuration)
        if "winrm_configuration" in payload.model_fields_set
        else (saved.winrm_configuration if saved else None)
    )
    ca_pem = (
        _validate_ca_pem(protocol, payload.tls_ca_pem)
        if "tls_ca_pem" in payload.model_fields_set
        else (saved.tls_ca_pem if saved else None)
    )
    return Source(
        # No id: this is a draft of the settings, so what it finds mustn't be
        # recorded as the saved source's status (#276).
        id=None,
        name=saved.name if saved else "picker",
        protocol=protocol,
        host=host,
        port=port,
        credential_ref=credential_ref,
        base_path="",
        winrm_scheme=scheme if protocol == Protocol.winrm else None,
        winrm_configuration=configuration if protocol == Protocol.winrm else None,
        tls_ca_pem=ca_pem if protocol == Protocol.winrm else None,
        smb_require_signing=(
            payload.smb_require_signing
            if payload.smb_require_signing is not None
            else (saved.smb_require_signing if saved else True)
        ),
        smb_encrypt=(
            payload.smb_encrypt
            if payload.smb_encrypt is not None
            else (saved.smb_encrypt if saved else False)
        ),
    )


def _list_folders(connector, source: Source, path: str) -> list[str]:
    target = source_roots.with_base_path(source, path)
    return sorted(
        (e.name for e in connector.list_directory(target, source_roots.ALLOW_ALL, "") if e.is_dir),
        key=str.lower,
    )


def _pick(source: Source, path: str) -> tuple[str, str | None, str, list[FolderPickEntry]]:
    connector = _CONNECTORS[source.protocol]
    if source.protocol == Protocol.ssh:
        path = posixpath.normpath(path) if path else "/"
        if not path.startswith("/"):
            path = "/" + path
        names = _list_folders(connector, source, path)
        parent = None if path == "/" else posixpath.dirname(path)
        return (
            path,
            parent,
            "folders",
            [FolderPickEntry(name=n, path=posixpath.join(path, n)) for n in names],
        )

    path = path.strip().replace("/", "\\").rstrip("\\")
    if source.protocol == Protocol.winrm:
        if not path:
            with translated(translate_winrm):
                drives = connector.list_drives(source)
            return (
                "",
                None,
                "drives",
                [FolderPickEntry(name=d, path=d.rstrip("\\") + "\\") for d in drives],
            )
        # A drive only, as for the Base path: never a UNC or device path.
        if not _DRIVE_PATH.match(path):
            raise _bad_request("Pick a drive first, e.g. D:\\")
        listed = path + "\\" if re.fullmatch(r"[A-Za-z]:", path) else path
        names = _list_folders(connector, source, listed)
        parent = "" if re.fullmatch(r"[A-Za-z]:", path) else ntpath.dirname(path)
        if re.fullmatch(r"[A-Za-z]:", parent):
            parent += "\\"
        return (
            listed,
            parent,
            "folders",
            [FolderPickEntry(name=n, path=f"{path}\\{n}") for n in names],
        )

    # SMB: the top level is the server's shares; a path is inside one of them,
    # never a UNC or device path of its own.
    if path.startswith("\\\\"):
        raise _bad_request("Pick a share first")
    if not path:
        with translated(translate_smb), smb_collector._connection(source) as kwargs:
            shares = smb_shares.list_shares(source.host, kwargs)
        return "", None, "shares", [FolderPickEntry(name=s.name, path=s.name) for s in shares]
    names = _list_folders(connector, source, path)
    parent = path.rsplit("\\", 1)[0] if "\\" in path else ""
    return path, parent, "folders", [FolderPickEntry(name=n, path=f"{path}\\{n}") for n in names]


@router.post("/pick-folder", response_model=FolderPickResult)
def pick_folder(
    payload: FolderPickRequest,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    """Lists the folders at `path` on a source's host so the Base path can
    be picked instead of typed (#159). Folders only, never file names, and
    only for users who can create sources (and manage the saved source,
    when there is one); each listing is audited, since it reaches outside
    any configured base path. A connection that can't be made is answered
    with the same neutral error whatever the reason (CONNECTION_FAILED)."""
    source = _picker_source(session, user, payload)
    # Listing the host may take as long as it does: not on a connection.
    end_transaction(session)
    try:
        path, parent, kind, entries = _pick(source, payload.path)
    except HTTPException:
        raise
    except SourceError as exc:
        if not isinstance(exc, SourceUnreachableError):
            raise
        raise _connection_failed(exc) from None
    except Exception as exc:  # noqa: BLE001 - whatever it was, the caller gets the neutral error
        raise _connection_failed(exc) from None
    record_audit_event(
        session,
        user_id=user.id,
        action="source.pick_folder",
        target_type="source" if source.id is not None else None,
        target_id=source.id,
        metadata={"protocol": source.protocol, "host": source.host, "path": path},
    )
    session.commit()
    return FolderPickResult(
        protocol=source.protocol,
        path=path,
        parent=parent,
        kind=kind,
        entries=entries[:_PICKER_MAX_ENTRIES],
        truncated=len(entries) > _PICKER_MAX_ENTRIES,
    )


# --- Bulk credential update (#248) ----------------------------------------

_CREDENTIAL_PROTOCOLS = (Protocol.ssh, Protocol.smb, Protocol.winrm)
_MAX_BULK_SOURCES = 200
# A batch item the caller can't act on, whether it doesn't exist or isn't
# theirs: the same words, so the answer doesn't say which ids exist.
BULK_NOT_FOUND = "Not found"


class BulkCredentialRequest(BaseModel):
    source_ids: list[int] = Field(min_length=1, max_length=_MAX_BULK_SOURCES)
    credential: dict
    # Test the new credential against each source first and update only the
    # ones where it works.
    test_first: bool = True


class BulkCredentialResult(BaseModel):
    source_id: int
    name: str | None
    status: Literal["updated", "failed", "skipped"]
    detail: str | None = None


@router.post("/credentials", response_model=list[BulkCredentialResult])
def update_credentials(
    payload: BulkCredentialRequest,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    """Sets one new credential on many sources at once (#248) -- e.g. a
    service account's new password. Each source still stores its own
    encrypted copy; nothing is shared between them. With test_first, a
    source is only updated if the new credential reaches it. Audited per
    source, without the secret."""
    credential = {k: v for k, v in payload.credential.items() if v}
    if set(credential) - {"username", "password", "private_key"} or not credential.get("username"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A credential is a username plus a password or a private_key",
        )
    if not (credential.get("password") or credential.get("private_key")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A credential needs a password or a private_key",
        )
    _reject_encrypted_private_key(credential)
    user_id = user.id
    results: list[BulkCredentialResult] = []
    for source_id in dict.fromkeys(payload.source_ids):
        # Saved source by source: each one, with its audit entry, goes in
        # before the next is tested, so no connection is held while a source
        # is reached, and one that fails doesn't undo the others.
        attempt = _BulkCredentialAttempt(source_id)
        try:
            results.append(
                _update_one_credential(session, user, attempt, credential, payload.test_first)
            )
            end_transaction(session)
        except Exception as exc:
            # Only what this source left pending is undone. Its result says
            # it failed, without the exception's message.
            session.rollback()
            logger.warning(
                "sources.credential_update_failed",
                source_id=source_id,
                user_id=user_id,
                error_type=type(exc).__name__,
            )
            results.append(
                BulkCredentialResult(
                    source_id=source_id,
                    name=attempt.name,
                    status="failed",
                    detail=BULK_CREDENTIAL_NOT_SAVED,
                )
            )
    return results


BULK_CREDENTIAL_NOT_SAVED = "The new credential couldn't be saved on this source"


class _BulkCredentialAttempt:
    """What a bulk credential update knows of one source so far, kept for
    its result if saving it fails."""

    def __init__(self, source_id: int):
        self.source_id = source_id
        self.name: str | None = None


def _update_one_credential(
    session: Session,
    user: User,
    attempt: _BulkCredentialAttempt,
    credential: dict,
    test_first: bool,
) -> BulkCredentialResult:
    """One source of POST /sources/credentials, left pending in `session`
    for the caller to commit."""
    source_id = attempt.source_id
    source = session.get(Source, source_id)
    if source is None or not can_manage_existing_source(session, user, source):
        # Same rule as editing it one by one. A source the role can't change
        # is answered like one that doesn't exist, without its name, since
        # the role may not even see it; the refusal is audited.
        if source is not None:
            record_access_denied(
                session,
                user,
                attempted="POST /sources/credentials",
                target_type="source",
                target_id=source_id,
                reason=f"missing_capability:{Capability.manage_source}",
            )
        return BulkCredentialResult(
            source_id=source_id, name=None, status="skipped", detail=BULK_NOT_FOUND
        )
    attempt.name = source.name
    if source.is_system or source.protocol not in _CREDENTIAL_PROTOCOLS:
        return BulkCredentialResult(
            source_id=source_id,
            name=source.name,
            status="skipped",
            detail="This source doesn't use a credential",
        )
    encrypted = encrypt_credential(credential)
    if test_first:
        trial = source_roots.with_base_path(source, source.base_path)
        trial.roots = source.roots
        trial.credential_ref = encrypted
        # Not the real source: a wrong new credential mustn't mark the
        # source failing (connectors record status by id).
        trial.id = None
        connector = _CONNECTORS.get(source.protocol)
        # The connection goes back to the pool before the trial reaches the
        # source.
        end_transaction(session)
        failures = source_status.check(trial, connector) if connector else []
        reaching = [exc for _root, exc in failures if source_status.is_connectivity_error(exc)]
        if reaching:
            return BulkCredentialResult(
                source_id=source_id,
                name=source.name,
                status="failed",
                detail=source_status.failure_message(reaching[0]),
            )
    source.credential_ref = encrypted
    source.credential_updated_at = utcnow()
    session.add(source)
    record_audit_event(
        session,
        user_id=user.id,
        action="source.credential_update",
        target_type="source",
        target_id=source.id,
        metadata={"via": "bulk", "tested": test_first},
    )
    return BulkCredentialResult(source_id=source_id, name=source.name, status="updated")
