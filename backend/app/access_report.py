"""The access report: who holds what, where, for periodic access
reviews.

Built from the same grant resolution every request goes through
(`app.auth.rbac.resolve_access`), run against a snapshot of roles, grants,
customers, folders, sources and active users loaded once, so the report is
what PerchTail actually enforces and its query count doesn't grow with the
number of sources. A user's access is the union of their role, their groups,
their own grants and their temporary grants not expired
(`rbac.resolve_user_access`), so it is resolved once per combination of
those principals and source, and listed for each user holding that
combination: users with only a role share their role's lines, as before.
Each line says which principals give the access (`ViaEntry`): the role, a
group, the user's own grants or a temporary grant, with its end and reason.
`explain_source_access` answers the same for one user and one source ("Why
can this user see X?", `GET /users/{id}/access/sources/{source_id}`).

What the generator sees (need-to-know):

- a super admin sees every active user and every source, the system log
  source included (scope `full`);
- anyone else holding `view_access_report` (scope `delegated`) sees only the
  sources where they hold a capability themselves, every active user who
  holds something on those sources (whatever their own privileges), and
  only that access. Folder names above the generator's own grant aren't
  shown (`rbac.folder_path_boundary`), nor the id or name of a grant scope
  above it, nor a temporary grant's reason there. A user's groups are named
  only when within the generator's authority (`rbac.group_within_authority`),
  and a role (the user's, or one an access comes from) only when within it
  (`rbac.role_within_authority`); beyond it, neither its id nor its name.
  Users with no access in that scope are listed only to a
  generator who also holds `manage_users`, who sees every user in the
  Users list anyway.

Only what a review needs is read: usernames, display names, roles, sign-in
method, the IdP group that gave the role, last sign-in, MFA state and
capabilities. Never emails, hashes, secrets, tokens or file content."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cached_property

from sqlmodel import Session, select

from app.auth.models import (
    AuthProviderType,
    Capability,
    GlobalCapability,
    GroupGrant,
    Role,
    RoleGrant,
    ScopeType,
    TemporaryGrant,
    User,
    UserGrant,
    UserGroup,
    UserGroupMember,
)
from app.auth.rbac import (
    PRINCIPAL_GROUP,
    PRINCIPAL_ROLE,
    PRINCIPAL_TEMPORARY,
    PRINCIPAL_USER,
    VIA_SUPER_ADMIN,
    AccessDecision,
    AccessVia,
    FolderVisibilityContext,
    Principal,
    UserPrincipals,
    folder_path_boundary,
    group_within_authority,
    resolve_user_access,
    role_principal,
    role_within_authority,
    temporary_principal,
)
from app.csv_safety import safe_cell
from app.models import Customer, Folder, Source
from app.timeutils import utcnow

DEFAULT_INACTIVE_DAYS = 90
MIN_INACTIVE_DAYS = 1
MAX_INACTIVE_DAYS = 3650

VIEW_USERS = "users"
VIEW_SOURCES = "sources"

SCOPE_FULL = "full"
SCOPE_DELEGATED = "delegated"

FLAG_SUPER_ADMIN = "super_admin"
FLAG_GLOBAL_CAPABILITIES = "global_capabilities"
FLAG_LOCAL_WITHOUT_MFA = "local_without_mfa"
FLAG_MUST_CHANGE_PASSWORD = "must_change_password"  # nosec B105 - a flag name
FLAG_INACTIVE = "inactive"
FLAG_REACHES_ALL_SOURCES = "reaches_all_sources"
FLAG_TEMPORARY_ACCESS = "temporary_access"

MFA_ENABLED = "enabled"
MFA_DISABLED = "disabled"
MFA_IDP = "idp"


# --- Snapshot --------------------------------------------------------------


@dataclass(frozen=True)
class _FolderRow:
    id: int
    name: str
    customer_id: int
    parent_folder_id: int | None


@dataclass(frozen=True)
class _SourceRow:
    id: int
    name: str
    customer_id: int | None
    folder_id: int | None
    is_system: bool


@dataclass(frozen=True)
class _UserRow:
    id: int
    username: str
    display_name: str | None
    role_id: int
    auth_provider: AuthProviderType
    sso_role_group: str | None
    last_login_at: datetime | None
    mfa_enabled: bool
    must_change_password: bool


@dataclass
class Snapshot:
    """Everything the report reads, loaded in a fixed number of queries.
    Also a `rbac.GrantLookup`, so `resolve_access` runs against it.
    `temporary_grants` holds only those that hadn't expired at `now`."""

    roles: dict[int, Role]
    grants: dict[tuple[int, str, int], RoleGrant]
    customers: dict[int, str]
    folders: dict[int, _FolderRow]
    sources: list[_SourceRow]
    users: list[_UserRow]
    groups: dict[int, str] = field(default_factory=dict)
    memberships: dict[int, tuple[int, ...]] = field(default_factory=dict)
    group_grants: dict[tuple[int, str, int], GroupGrant] = field(default_factory=dict)
    user_grants: dict[tuple[int, str, int], UserGrant] = field(default_factory=dict)
    temporary_grants: dict[int, TemporaryGrant] = field(default_factory=dict)
    now: datetime | None = None

    def find_grant(self, principal: Principal, scope_type: ScopeType, scope_id: int):
        key = (principal.principal_id, str(scope_type), scope_id)
        kind = principal.principal_type
        if kind == PRINCIPAL_ROLE:
            return self.grants.get(key)
        if kind == PRINCIPAL_GROUP:
            return self.group_grants.get(key)
        if kind == PRINCIPAL_USER:
            return self.user_grants.get(key)
        if kind == PRINCIPAL_TEMPORARY:
            grant = self.temporary_grants.get(principal.principal_id)
            if grant is not None and (str(grant.scope_type), grant.scope_id) == key[1:]:
                return grant
        return None

    def folder_parent(self, folder_id: int) -> int | None:
        folder = self.folders.get(folder_id)
        return folder.parent_folder_id if folder is not None else None

    def principals_of(self, user_id: int, role: Role) -> UserPrincipals:
        """A user's principals, as `rbac.UserAccessLookup` gathers them."""
        groups = self.memberships.get(user_id, ())
        held = set(groups)
        temporary = tuple(
            temporary_principal(grant)
            for grant_id, grant in sorted(self.temporary_grants.items())
            if grant.user_id == user_id or (grant.group_id is not None and grant.group_id in held)
        )
        return UserPrincipals(
            role=role_principal(role),
            groups=tuple(Principal(PRINCIPAL_GROUP, group_id) for group_id in groups),
            user=Principal(PRINCIPAL_USER, user_id),
            temporary=temporary,
        )

    def usernames(self) -> dict[int, str]:
        names = self.__dict__.get("_usernames")
        if names is None:
            names = self.__dict__["_usernames"] = {row.id: row.username for row in self.users}
        return names

    def has_own_grants(self, user_id: int) -> bool:
        holders = self.__dict__.get("_own_grant_holders")
        if holders is None:
            holders = self.__dict__["_own_grant_holders"] = {key[0] for key in self.user_grants}
        return user_id in holders


@contextmanager
def _one_read_transaction(session: Session) -> Iterator[Session]:
    """Yields the session to run the reads with, in one database
    transaction, so they all see the same committed state: a grant or
    source committed by someone else halfway through can't end up half in
    the report.

    pysqlite only opens a transaction before a write, so each SELECT would
    otherwise see the latest commit. Here, and only here, a deferred `BEGIN`
    is sent on the session's own connection; SQLite in WAL mode then serves
    every read from the snapshot taken at the first one, without blocking
    writers. It is ended as soon as the reads are done, so the audit row the
    caller writes next starts a write transaction of its own instead of
    upgrading a stale snapshot. When the connection is already inside a
    transaction (the session wrote something), its reads already share one
    view and it is left alone.

    On PostgreSQL each statement of a READ COMMITTED transaction sees the
    latest commit, and the session's transaction has usually begun already
    (its isolation can no longer change). So, unless that transaction wrote
    something (it then keeps its own reads, which see its writes), the reads
    run on a connection of their own from the pool, in a REPEATABLE READ
    READ ONLY transaction: one snapshot for all of them, taken at the first,
    without blocking writers, rolled back once they are done
    (`_postgres_read_view`)."""
    session.flush()  # pending writes go out now, not inside the read transaction
    connection = session.connection()
    if connection.dialect.name == "postgresql":
        with _postgres_read_view(session, connection) as reader:
            yield reader
        return
    if connection.dialect.name != "sqlite":
        yield session
        return
    driver = connection.connection.driver_connection
    if driver.in_transaction:
        yield session
        return
    connection.exec_driver_sql("BEGIN")
    try:
        yield session
    finally:
        if driver.in_transaction:
            connection.exec_driver_sql("COMMIT")


@contextmanager
def _postgres_read_view(session: Session, connection) -> Iterator[Session]:
    """See _one_read_transaction. The rows come back detached from the
    reading session (closed, not committed, so their loaded columns stay
    as read); the report only reads their columns."""
    wrote = connection.exec_driver_sql(
        "SELECT pg_current_xact_id_if_assigned() IS NOT NULL"
    ).scalar()
    if wrote:
        yield session
        return
    with connection.engine.connect() as own:
        own = own.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
        with Session(bind=own) as reader:
            yield reader


def load_snapshot(session: Session, *, now: datetime | None = None) -> Snapshot:
    """Roles, grants, groups and their members and grants, users' own
    grants, temporary grants not expired at `now`, customers, folders,
    sources and active users, read in one read transaction (eleven queries,
    whatever their size), so the report is one consistent view of access.
    Only the columns the report needs are read."""
    now = now or utcnow()
    with _one_read_transaction(session) as reader:
        return _read_snapshot(reader, now)


def _read_snapshot(session: Session, now: datetime) -> Snapshot:
    roles = {role.id: role for role in session.exec(select(Role)).all()}
    grants = {
        (grant.role_id, str(grant.scope_type), grant.scope_id): grant
        for grant in session.exec(select(RoleGrant)).all()
    }
    groups = {
        row_id: name for row_id, name in session.exec(select(UserGroup.id, UserGroup.name)).all()
    }
    memberships: dict[int, list[int]] = {}
    for group_id, user_id in session.exec(
        select(UserGroupMember.group_id, UserGroupMember.user_id).order_by(UserGroupMember.group_id)
    ).all():
        memberships.setdefault(user_id, []).append(group_id)
    group_grants = {
        (grant.group_id, str(grant.scope_type), grant.scope_id): grant
        for grant in session.exec(select(GroupGrant)).all()
    }
    user_grants = {
        (grant.user_id, str(grant.scope_type), grant.scope_id): grant
        for grant in session.exec(select(UserGrant)).all()
    }
    temporary_grants = {
        grant.id: grant
        for grant in session.exec(
            select(TemporaryGrant).where(TemporaryGrant.expires_at > now)
        ).all()
    }
    customers = {
        row_id: name for row_id, name in session.exec(select(Customer.id, Customer.name)).all()
    }
    folders = {
        row[0]: _FolderRow(*row)
        for row in session.exec(
            select(Folder.id, Folder.name, Folder.customer_id, Folder.parent_folder_id)
        ).all()
    }
    sources = [
        _SourceRow(*row)
        for row in session.exec(
            select(Source.id, Source.name, Source.customer_id, Source.folder_id, Source.is_system)
        ).all()
    ]
    users = [
        _UserRow(*row)
        for row in session.exec(
            select(
                User.id,
                User.username,
                User.display_name,
                User.role_id,
                User.auth_provider,
                User.sso_role_group,
                User.last_login_at,
                User.mfa_enabled,
                User.must_change_password,
            ).where(User.active.is_(True))
        ).all()
    ]
    return Snapshot(
        roles=roles,
        grants=grants,
        customers=customers,
        folders=folders,
        sources=sources,
        users=users,
        groups=groups,
        memberships={user_id: tuple(ids) for user_id, ids in memberships.items()},
        group_grants=group_grants,
        user_grants=user_grants,
        temporary_grants=temporary_grants,
        now=now,
    )


# --- Report ----------------------------------------------------------------


@dataclass(frozen=True)
class ViaEntry:
    """What decided one access, as the generator may see it. `scope_type`
    is `customer`, `folder`, `source` or `super_admin`. A scope above the
    generator's own boundary keeps its type, with no id or name, and
    `above_your_scope` set.

    `principal_type` is `role`, `group`, `user` (the user's own grants) or
    `temporary` (one temporary grant, `principal_id` its id). The
    `principal_name` is the role's or group's name, the username for own
    grants, and for a temporary grant the name of whom it was given to:
    the user, or the group (`holder_type` says which). A temporary grant
    also carries when it ends and the reason it was given. `capabilities`
    is what this principal gives on the source.

    A group or role beyond a delegated generator's authority
    (`_Scope.shown_groups`, `_Scope.shown_roles`)
    is never named: for it, or a temporary grant given to it, both
    `principal_id` and `principal_name` are None; the rest is kept."""

    principal_type: str
    principal_id: int | None
    principal_name: str | None
    scope_type: str
    scope_id: int | None
    scope_name: str | None
    above_your_scope: bool = False
    capabilities: tuple[Capability, ...] = ()
    holder_type: str | None = None
    expires_at: datetime | None = None
    reason: str | None = None

    def as_dict(self) -> dict:
        return {
            "principal_type": self.principal_type,
            "principal_id": self.principal_id,
            "principal_name": self.principal_name,
            "scope_type": self.scope_type,
            "scope_id": self.scope_id,
            "scope_name": self.scope_name,
            "above_your_scope": self.above_your_scope,
            "capabilities": [str(c) for c in self.capabilities],
            "holder_type": self.holder_type,
            "expires_at": _iso(self.expires_at),
            "reason": self.reason,
        }

    def gives(self, capability: Capability) -> bool:
        """Whether this principal gives `capability` (a super admin's role
        gives every one)."""
        return self.scope_type == VIA_SUPER_ADMIN or capability in self.capabilities


@dataclass(frozen=True)
class SourcePlace:
    """A source and where it sits, cut at the generator's boundary."""

    source_id: int
    source_name: str
    is_system: bool
    customer_id: int | None
    customer_name: str | None
    folder_path: tuple[str, ...]
    folder_path_truncated: bool

    def path_text(self) -> str:
        parts: list[str] = []
        if self.customer_name is not None:
            parts.append(self.customer_name)
        if self.folder_path_truncated:
            parts.append("…")
        parts.extend(self.folder_path)
        return " / ".join(parts)


@dataclass(frozen=True)
class AccessEntry:
    place: SourcePlace
    capabilities: tuple[Capability, ...]
    via: tuple[ViaEntry, ...]


@dataclass
class UserEntry:
    id: int
    username: str
    display_name: str | None
    # None (both) when the role is beyond a delegated generator's
    # authority (`_Scope.role_shown`), as a hidden group is.
    role_id: int | None
    role_name: str | None
    auth_provider: str
    sso_role_group: str | None
    last_login_at: datetime | None
    mfa: str
    global_capabilities: tuple[str, ...]
    flags: tuple[str, ...]
    reaches_all_capabilities: tuple[Capability, ...]
    customer_grant_on_every_customer: bool
    access: list[AccessEntry] = field(default_factory=list)
    # The groups the user is in, (id, name), by name.
    groups: tuple[tuple[int, str], ...] = ()


@dataclass
class AccessReport:
    generated_at: datetime
    generated_by_id: int
    generated_by_username: str
    scope: str
    inactive_days: int
    users: list[UserEntry]
    sources: list[SourcePlace]

    @property
    def row_count(self) -> int:
        return sum(len(user.access) for user in self.users)


def _ordered(capabilities) -> tuple[Capability, ...]:
    return tuple(c for c in Capability if c in capabilities)


def _effective_global_capabilities(role: Role) -> tuple[str, ...]:
    held = set(GlobalCapability) if role.is_super_admin else set(role.global_capabilities or [])
    return tuple(str(c) for c in GlobalCapability if c in held)


class _Scope:
    """The generator's view of the organization: which sources the report
    covers, and how much of each source's place it may show."""

    def __init__(
        self,
        snapshot: Snapshot,
        generator_principals: UserPrincipals,
        shown_groups: set[int] | None = None,
        shown_roles: set[int] | None = None,
    ) -> None:
        self.snapshot = snapshot
        self.full = generator_principals.is_super_admin
        self.principals = generator_principals
        # The groups a delegated generator may see by name (None: every one).
        self.shown_groups = None if self.full else (shown_groups or set())
        # The roles a delegated generator may see by name (None: every one).
        self.shown_roles = None if self.full else (shown_roles or set())
        self.ctx = FolderVisibilityContext(
            is_super_admin=self.full,
            folders_by_id=snapshot.folders,  # type: ignore[arg-type]
            lookup=snapshot,
            principals=generator_principals,
        )
        self._places: dict[int, SourcePlace] = {}
        # Names of the holders of own and temporary grants: the active users,
        # plus whoever an explanation is about (`explain_source_access`).
        self.usernames = dict(snapshot.usernames())

    @cached_property
    def sources(self) -> list[_SourceRow]:
        """The sources the report covers: every one for a super admin, else
        those the generator holds something on."""
        return [source for source in self.snapshot.sources if self.covers(source)]

    @cached_property
    def customer_ids(self) -> set[int]:
        """The customers whose whole tree the generator sees: all of them
        for a super admin, else those where their own customer grant
        decides."""
        return {
            customer_id
            for customer_id in self.snapshot.customers
            if self.full
            or resolve_user_access(
                self.snapshot, self.principals, folder_id=None, customer_id=customer_id
            ).capabilities
        }

    def covers(self, source: _SourceRow) -> bool:
        return self.full or bool(self._generator_access(source).capabilities)

    def _generator_access(self, source: _SourceRow) -> AccessDecision:
        return resolve_user_access(
            self.snapshot,
            self.principals,
            source_id=source.id,
            is_system=source.is_system,
            folder_id=source.folder_id,
            customer_id=source.customer_id,
        )

    def _boundary(self, source: _SourceRow) -> int | None:
        return folder_path_boundary(self.ctx, source)  # type: ignore[arg-type]

    def _chain(self, source: _SourceRow) -> list[_FolderRow]:
        """The source's folders up to the boundary, leaf first."""
        boundary = self._boundary(source)
        chain: list[_FolderRow] = []
        seen: set[int] = set()
        folder_id = source.folder_id
        while folder_id is not None and folder_id not in seen:
            seen.add(folder_id)
            folder = self.snapshot.folders.get(folder_id)
            if folder is None:
                break
            chain.append(folder)
            if folder.id == boundary:
                break
            folder_id = folder.parent_folder_id
        return chain

    def _place(self, source: _SourceRow) -> SourcePlace:
        chain = self._chain(source)
        truncated = bool(chain) and chain[-1].parent_folder_id is not None
        return SourcePlace(
            source_id=source.id,
            source_name=source.name,
            is_system=source.is_system,
            customer_id=source.customer_id,
            customer_name=self.snapshot.customers.get(source.customer_id),
            folder_path=tuple(folder.name for folder in reversed(chain)),
            folder_path_truncated=truncated,
        )

    def place(self, source: _SourceRow) -> SourcePlace:
        place = self._places.get(source.id)
        if place is None:
            place = self._places[source.id] = self._place(source)
        return place

    def group_shown(self, group_id: int) -> bool:
        return self.shown_groups is None or group_id in self.shown_groups

    def role_shown(self, role_id: int) -> bool:
        return self.shown_roles is None or role_id in self.shown_roles

    def via(self, source: _SourceRow, via: AccessVia) -> ViaEntry:
        principal_id: int | None = via.principal_id
        principal_name: str | None = ""
        holder_type: str | None = None
        reason: str | None = None
        if via.principal_type == PRINCIPAL_ROLE:
            if self.role_shown(via.principal_id):
                role = self.snapshot.roles.get(via.principal_id)
                principal_name = role.name if role is not None else ""
            else:
                principal_id = principal_name = None
        elif via.principal_type == PRINCIPAL_GROUP:
            if self.group_shown(via.principal_id):
                principal_name = self.snapshot.groups.get(via.principal_id, "")
            else:
                principal_id = principal_name = None
        elif via.principal_type == PRINCIPAL_USER:
            principal_name = self.usernames.get(via.principal_id, "")
        elif via.principal_type == PRINCIPAL_TEMPORARY:
            grant = self.snapshot.temporary_grants.get(via.principal_id)
            if grant is not None:
                reason = grant.reason
                if grant.group_id is not None:
                    holder_type = PRINCIPAL_GROUP
                    if self.group_shown(grant.group_id):
                        principal_name = self.snapshot.groups.get(grant.group_id, "")
                    else:
                        principal_id = principal_name = None
                else:
                    holder_type = PRINCIPAL_USER
                    principal_name = self.usernames.get(grant.user_id, "")
        scope_id: int | None = via.scope_id
        scope_name: str | None = None
        above = False
        if via.scope_type == VIA_SUPER_ADMIN:
            scope_id = None
        elif via.scope_type == ScopeType.source:
            scope_name = source.name
        elif via.scope_type == ScopeType.folder:
            visible = self.full or any(f.id == via.scope_id for f in self._chain(source))
            if visible:
                folder = self.snapshot.folders.get(via.scope_id)
                scope_name = folder.name if folder is not None else None
            else:
                scope_id, above = None, True
        elif via.scope_type == ScopeType.customer:
            if self.full or self._boundary(source) is None:
                scope_name = self.snapshot.customers.get(via.scope_id)
            else:
                scope_id, above = None, True
        if above:
            # The reason is free text that may name the hidden scope.
            reason = None
        return ViaEntry(
            principal_type=via.principal_type,
            principal_id=principal_id,
            principal_name=principal_name,
            scope_type=via.scope_type,
            scope_id=scope_id,
            scope_name=scope_name,
            above_your_scope=above,
            capabilities=_ordered(via.capabilities),
            holder_type=holder_type,
            expires_at=via.expires_at,
            reason=reason,
        )


def _shown_groups(
    session: Session, generator: User, snapshot: Snapshot, generator_role
) -> set[int] | None:
    """The groups a delegated generator sees by name, those within their
    authority (as the Groups page); None for a super admin, who sees every
    one."""
    if generator_role.is_super_admin:
        return None
    return {
        group.id
        for group in session.exec(select(UserGroup)).all()
        if group.id in snapshot.groups and group_within_authority(session, generator, group)
    }


def _shown_roles(
    session: Session, generator: User, snapshot: Snapshot, generator_role
) -> set[int] | None:
    """The roles a delegated generator sees by name, those within their
    authority (`role_within_authority`, as every route naming a role
    decides); None for a super admin, who sees every one."""
    if generator_role.is_super_admin:
        return None
    return {
        role.id
        for role in snapshot.roles.values()
        if role_within_authority(session, generator, role)
    }


def _scope_of(session: Session, generator: User, snapshot: Snapshot) -> _Scope:
    """The generator's view (`_Scope`), with the groups and roles they may
    see by name."""
    generator_role = snapshot.roles[generator.role_id]
    return _Scope(
        snapshot,
        snapshot.principals_of(generator.id, generator_role),
        _shown_groups(session, generator, snapshot, generator_role),
        _shown_roles(session, generator, snapshot, generator_role),
    )


def build_report(
    session: Session,
    generator: User,
    *,
    inactive_days: int = DEFAULT_INACTIVE_DAYS,
    now: datetime | None = None,
) -> AccessReport:
    """The access report as `generator` may see it (see the module
    docstring). Reads a snapshot (`load_snapshot`); doesn't write."""
    now = now or utcnow()
    snapshot = load_snapshot(session, now=now)
    generator_role = snapshot.roles[generator.role_id]
    scope = _scope_of(session, generator, snapshot)
    shown_groups = scope.shown_groups

    access_cache: dict[tuple[tuple, int], AccessDecision] = {}

    def access_of(holder: _Holder, source: _SourceRow) -> AccessDecision:
        key = (holder.key, source.id)
        decision = access_cache.get(key)
        if decision is None:
            decision = resolve_user_access(
                snapshot,
                holder.principals,
                source_id=source.id,
                is_system=source.is_system,
                folder_id=source.folder_id,
                customer_id=source.customer_id,
            )
            access_cache[key] = decision
        return decision

    entry_cache: dict[tuple[tuple, int], AccessEntry | None] = {}

    def entry_of(holder: _Holder, source: _SourceRow) -> AccessEntry | None:
        """The report line of one combination of principals on one source,
        None when it holds nothing there. The same for every user holding
        that combination."""
        key = (holder.key, source.id)
        if key not in entry_cache:
            decision = access_of(holder, source)
            entry_cache[key] = (
                AccessEntry(
                    place=scope.place(source),
                    capabilities=_ordered(decision.capabilities),
                    via=tuple(scope.via(source, via) for via in decision.via),
                )
                if decision.capabilities
                else None
            )
        return entry_cache[key]

    ordered_sources = sorted(scope.sources, key=lambda source: _place_key(scope.place(source)))
    non_system = [source for source in ordered_sources if not source.is_system]
    lists_everyone = scope.full or (
        GlobalCapability.manage_users in (generator_role.global_capabilities or [])
    )
    inactive_before = now - timedelta(days=inactive_days)

    summary_cache: dict[tuple, tuple[list[AccessEntry], set[Capability], bool]] = {}

    def summary_of(holder: _Holder) -> tuple[list[AccessEntry], set[Capability], bool]:
        """A combination of principals' report lines, the capabilities it
        holds on every source in the report, and whether a customer grant
        of it covers every customer the generator sees whole."""
        if holder.key not in summary_cache:
            access = [
                entry
                for source in ordered_sources
                if (entry := entry_of(holder, source)) is not None
            ]
            everywhere: set[Capability] = set(Capability) if non_system else set()
            for source in non_system:
                everywhere &= access_of(holder, source).capabilities
                if not everywhere:
                    break
            structural = bool(scope.customer_ids) and (
                holder.principals.is_super_admin
                or all(
                    _customer_grant_holds(snapshot, holder.principals, customer_id)
                    for customer_id in scope.customer_ids
                )
            )
            summary_cache[holder.key] = (access, everywhere, structural)
        return summary_cache[holder.key]

    users: list[UserEntry] = []
    for row in snapshot.users:
        role = snapshot.roles.get(row.role_id)
        if role is None:
            continue
        access, everywhere, structural = summary_of(_holder(snapshot, row.id, role))
        if not access and not lists_everyone:
            continue

        global_capabilities = _effective_global_capabilities(role)
        is_local = row.auth_provider == AuthProviderType.local
        flags = []
        if role.is_super_admin:
            flags.append(FLAG_SUPER_ADMIN)
        if global_capabilities:
            flags.append(FLAG_GLOBAL_CAPABILITIES)
        if is_local and not row.mfa_enabled:
            flags.append(FLAG_LOCAL_WITHOUT_MFA)
        if row.must_change_password:
            flags.append(FLAG_MUST_CHANGE_PASSWORD)
        if row.last_login_at is None or row.last_login_at < inactive_before:
            flags.append(FLAG_INACTIVE)
        if everywhere:
            flags.append(FLAG_REACHES_ALL_SOURCES)
        # Only temporary access the report shows: one outside the
        # generator's scope isn't revealed by the flag either.
        if any(via.principal_type == PRINCIPAL_TEMPORARY for entry in access for via in entry.via):
            flags.append(FLAG_TEMPORARY_ACCESS)

        if is_local:
            mfa = MFA_ENABLED if row.mfa_enabled else MFA_DISABLED
        else:
            mfa = MFA_IDP

        users.append(
            UserEntry(
                id=row.id,
                username=row.username,
                display_name=row.display_name,
                role_id=role.id if scope.role_shown(role.id) else None,
                role_name=role.name if scope.role_shown(role.id) else None,
                auth_provider=str(row.auth_provider),
                # The group that gave the role names it as well: hidden with it.
                sso_role_group=(
                    None if is_local or not scope.role_shown(role.id) else row.sso_role_group
                ),
                last_login_at=row.last_login_at,
                mfa=mfa,
                global_capabilities=global_capabilities,
                flags=tuple(flags),
                reaches_all_capabilities=_ordered(everywhere),
                customer_grant_on_every_customer=structural,
                access=list(access),
                groups=_groups_of(snapshot, row.id, shown_groups),
            )
        )

    users.sort(key=lambda user: (user.username.casefold(), user.id))
    places = [scope.place(source) for source in ordered_sources]

    return AccessReport(
        generated_at=now,
        generated_by_id=generator.id,
        generated_by_username=generator.username,
        scope=SCOPE_FULL if scope.full else SCOPE_DELEGATED,
        inactive_days=inactive_days,
        users=users,
        sources=places,
    )


@dataclass(frozen=True)
class SourceExplanation:
    """Why a user holds what they hold on one source ("Why can this user
    see X?"), as `generator` may see it. `in_scope` is False when the source
    is outside the generator's own reach; nothing else is filled then."""

    in_scope: bool
    place: SourcePlace | None = None
    capabilities: tuple[Capability, ...] = ()
    via: tuple[ViaEntry, ...] = ()
    generated_at: datetime | None = None

    def by_capability(self) -> list[tuple[Capability, tuple[ViaEntry, ...]]]:
        """Each capability held, with the principals that give it."""
        return [
            (capability, tuple(via for via in self.via if via.gives(capability)))
            for capability in self.capabilities
        ]


@dataclass(frozen=True)
class SourceExplainer:
    """One source in the generator's reach, ready to explain any user's
    access to it (`explain`). Made by `source_explainer`, which decides the
    reach before any user is looked at, so a source outside it answers the
    same whether the user asked about exists or not."""

    scope: _Scope
    source: _SourceRow
    now: datetime

    def explain(self, target: User) -> SourceExplanation:
        snapshot = self.scope.snapshot
        source = self.source
        self.scope.usernames.setdefault(target.id, target.username)
        role = snapshot.roles[target.role_id]
        decision = resolve_user_access(
            snapshot,
            snapshot.principals_of(target.id, role),
            source_id=source.id,
            is_system=source.is_system,
            folder_id=source.folder_id,
            customer_id=source.customer_id,
        )
        return SourceExplanation(
            in_scope=True,
            place=self.scope.place(source),
            capabilities=_ordered(decision.capabilities),
            via=tuple(self.scope.via(source, via) for via in decision.via),
            generated_at=self.now,
        )


def source_explainer(
    session: Session,
    generator: User,
    source_id: int,
    *,
    now: datetime | None = None,
) -> SourceExplainer | None:
    """The explainer of the source `source_id` as `generator` may see it,
    or None when the source isn't there or is outside the generator's own
    reach (`_Scope.covers`). Doesn't write."""
    now = now or utcnow()
    snapshot = load_snapshot(session, now=now)
    scope = _scope_of(session, generator, snapshot)
    source = next((row for row in snapshot.sources if row.id == source_id), None)
    if source is None or not scope.covers(source):
        return None
    return SourceExplainer(scope=scope, source=source, now=now)


def explain_source_access(
    session: Session,
    generator: User,
    target: User,
    source_id: int,
    *,
    now: datetime | None = None,
) -> SourceExplanation:
    """What `target` holds on the source `source_id` and which principal
    gives each capability, decided exactly as the report decides it (the
    same snapshot, resolution and hiding of scopes above the generator's
    boundary, `_Scope.via`). Whether the generator may ask about `target`
    at all is the caller's to check. Doesn't write."""
    explainer = source_explainer(session, generator, source_id, now=now)
    if explainer is None:
        return SourceExplanation(in_scope=False)
    return explainer.explain(target)


def explanation_to_json(explanation: SourceExplanation, target: User) -> dict:
    assert explanation.place is not None  # nosec B101 - only called in scope
    return {
        "generated_at": _iso(explanation.generated_at),
        "user": {
            "id": target.id,
            "username": target.username,
            "display_name": target.display_name,
        },
        "source": _place_dict(explanation.place),
        "capabilities": [
            {"capability": str(capability), "via": [via.as_dict() for via in vias]}
            for capability, vias in explanation.by_capability()
        ],
        "via": [via.as_dict() for via in explanation.via],
    }


@dataclass(frozen=True)
class _Holder:
    """A user's principals, with the key users holding exactly the same
    access share: their role, their groups, and their own grants and
    temporary grants (which no one else holds) when they have any."""

    principals: UserPrincipals
    key: tuple


def _holder(snapshot: Snapshot, user_id: int, role: Role) -> _Holder:
    principals = snapshot.principals_of(user_id, role)
    if principals.is_super_admin:
        return _Holder(principals, (role.id,))
    own = user_id if snapshot.has_own_grants(user_id) else None
    temporary = tuple(p.principal_id for p in principals.temporary)
    groups = tuple(sorted(p.principal_id for p in principals.groups))
    return _Holder(principals, (role.id, groups, own, temporary))


def _groups_of(
    snapshot: Snapshot, user_id: int, shown: set[int] | None
) -> tuple[tuple[int, str], ...]:
    """The user's groups, by name; only those in `shown` unless it is None."""
    named = [
        (group_id, snapshot.groups[group_id])
        for group_id in snapshot.memberships.get(user_id, ())
        if group_id in snapshot.groups and (shown is None or group_id in shown)
    ]
    return tuple(sorted(named, key=lambda group: (group[1].casefold(), group[0])))


def _customer_grant_holds(snapshot: Snapshot, principals: UserPrincipals, customer_id: int) -> bool:
    """Whether one of `principals` has a grant holding something on the
    customer itself, which also reaches the sources added there later."""
    for principal in principals.all():
        grant = snapshot.find_grant(principal, ScopeType.customer, customer_id)
        if grant is not None and grant.capabilities:
            return True
    return False


def _place_key(place: SourcePlace) -> tuple:
    return (
        not place.is_system,
        (place.customer_name or "").casefold(),
        tuple(name.casefold() for name in place.folder_path),
        place.source_name.casefold(),
        place.source_id,
    )


# --- Serialization ---------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    """Naive UTC (app.timeutils) as ISO 8601 with a `Z`."""
    if value is None:
        return None
    return value.replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


def _header(report: AccessReport, view: str) -> dict:
    return {
        "generated_at": _iso(report.generated_at),
        "generated_by": {"id": report.generated_by_id, "username": report.generated_by_username},
        "scope": report.scope,
        "view": view,
        "parameters": {"inactive_days": report.inactive_days},
    }


def _place_dict(place: SourcePlace) -> dict:
    return {
        "source_id": place.source_id,
        "source_name": place.source_name,
        "is_system": place.is_system,
        "customer_id": place.customer_id,
        "customer_name": place.customer_name,
        "folder_path": list(place.folder_path),
        "folder_path_truncated": place.folder_path_truncated,
    }


def _role_dict(user: UserEntry) -> dict:
    """The user's role; one beyond the generator's authority unnamed."""
    if user.role_id is None:
        return {"id": None, "name": None, "outside_authority": True}
    return {"id": user.role_id, "name": user.role_name}


def _user_dict(user: UserEntry) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "role": _role_dict(user),
        "groups": [{"id": group_id, "name": name} for group_id, name in user.groups],
        "auth_provider": user.auth_provider,
        "sso_role_group": user.sso_role_group,
        "last_login_at": _iso(user.last_login_at),
        "mfa": user.mfa,
        "global_capabilities": list(user.global_capabilities),
        "flags": list(user.flags),
        "reaches_all_sources": {
            "capabilities": [str(c) for c in user.reaches_all_capabilities],
            "customer_grant_on_every_customer": user.customer_grant_on_every_customer,
        },
    }


def to_json(report: AccessReport, view: str) -> dict:
    body = _header(report, view)
    if view == VIEW_USERS:
        body["users"] = [
            {
                **_user_dict(user),
                "access": [
                    {
                        **_place_dict(entry.place),
                        "capabilities": [str(c) for c in entry.capabilities],
                        "via": [via.as_dict() for via in entry.via],
                    }
                    for entry in user.access
                ],
            }
            for user in report.users
        ]
    else:
        body["sources"] = [
            {
                **_place_dict(place),
                "users": [
                    {
                        "id": user.id,
                        "username": user.username,
                        "display_name": user.display_name,
                        "role": _role_dict(user),
                        "capabilities": [str(c) for c in entry.capabilities],
                        "via": [via.as_dict() for via in entry.via],
                    }
                    for user, entry in users
                ],
            }
            for place, users in by_source(report)
        ]
    return body


_Holders = list[tuple[UserEntry, AccessEntry]]


def by_source(report: AccessReport) -> list[tuple[SourcePlace, _Holders]]:
    """Each source in the report with the users holding something on it."""
    holders: dict[int, _Holders] = {place.source_id: [] for place in report.sources}
    for user in report.users:
        for entry in user.access:
            holders[entry.place.source_id].append((user, entry))
    return [(place, holders[place.source_id]) for place in report.sources]


USERS_CSV_COLUMNS = (
    "generated_at",
    "generated_by",
    "username",
    "display_name",
    "role",
    "groups",
    "auth_provider",
    "sso_role_group",
    "last_login_at",
    "mfa",
    "global_capabilities",
    "flags",
    "source_id",
    "source",
    "path",
    "capabilities",
    "via",
)

SOURCES_CSV_COLUMNS = (
    "generated_at",
    "generated_by",
    "source_id",
    "source",
    "path",
    "username",
    "display_name",
    "role",
    "capabilities",
    "via",
)


def _via_text(via: ViaEntry) -> str:
    if via.scope_type == VIA_SUPER_ADMIN:
        where = "super admin"
    elif via.above_your_scope:
        where = f"{via.scope_type} above your scope"
    else:
        where = f"{via.scope_type} {via.scope_name or via.scope_id}"
    name = via.principal_name
    if name is None:
        name = HIDDEN_ROLE_TEXT if via.principal_type == PRINCIPAL_ROLE else HIDDEN_GROUP_TEXT
    if via.principal_type == PRINCIPAL_TEMPORARY:
        holder = f"{via.holder_type} {name}" if via.holder_type else "unknown"
        # Above the generator's scope the reason is hidden (`_Scope.via`).
        reason = "" if via.above_your_scope else f" (reason: {via.reason or ''})"
        return f"temporary ({holder}) until {_iso(via.expires_at)}: {where}{reason}"
    return f"{via.principal_type} {name}: {where}"


# How a group beyond the generator's authority is shown, unnamed.
HIDDEN_GROUP_TEXT = "(a group you can't manage)"
# How a role beyond the generator's authority is shown, unnamed.
HIDDEN_ROLE_TEXT = "(a role outside your authority)"


def _role_text(user: UserEntry) -> str:
    return HIDDEN_ROLE_TEXT if user.role_id is None else (user.role_name or "")


def _joined(values) -> str:
    return "; ".join(str(v) for v in values)


def _csv_line(cells) -> str:
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\r\n").writerow([safe_cell(cell) for cell in cells])
    return buffer.getvalue()


def iter_csv(report: AccessReport, view: str) -> Iterator[str]:
    """The report as CSV, one line at a time: one row per user and source
    (`users`) or per source and user (`sources`). A user without access, or
    a source nobody holds anything on, still gets one row with the other
    side empty. Every row carries when and by whom it was generated."""
    stamp = (_iso(report.generated_at), report.generated_by_username)
    if view == VIEW_USERS:
        yield _csv_line(USERS_CSV_COLUMNS)
        for user in report.users:
            person = (
                user.username,
                user.display_name,
                _role_text(user),
                _joined(name for _group_id, name in user.groups),
                user.auth_provider,
                user.sso_role_group,
                _iso(user.last_login_at),
                user.mfa,
                _joined(user.global_capabilities),
                _joined(user.flags),
            )
            if not user.access:
                yield _csv_line((*stamp, *person, "", "", "", "", ""))
            for entry in user.access:
                yield _csv_line(
                    (
                        *stamp,
                        *person,
                        entry.place.source_id,
                        entry.place.source_name,
                        entry.place.path_text(),
                        _joined(entry.capabilities),
                        _joined(_via_text(via) for via in entry.via),
                    )
                )
        return

    yield _csv_line(SOURCES_CSV_COLUMNS)
    for place, holders in by_source(report):
        where = (place.source_id, place.source_name, place.path_text())
        if not holders:
            yield _csv_line((*stamp, *where, "", "", "", "", ""))
        for user, entry in holders:
            yield _csv_line(
                (
                    *stamp,
                    *where,
                    user.username,
                    user.display_name,
                    _role_text(user),
                    _joined(entry.capabilities),
                    _joined(_via_text(via) for via in entry.via),
                )
            )
