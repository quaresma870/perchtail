from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Protocol

from fastapi import Depends, HTTPException, status
from sqlalchemy import event, or_
from sqlalchemy.orm import Session as OrmSession
from sqlmodel import Session, select

from app import request_context
from app.audit import record_audit_event
from app.auth import access_cache
from app.auth.models import (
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
from app.db import (
    all_detached,
    all_rows,
    ends_read_transaction,
    get_session,
    wrote_in_transaction,
)
from app.models import Folder, Source
from app.timeutils import utcnow


class PermissionDenied(HTTPException):
    """A 403 that also says, for the audit log only, why it was refused
    (app/api/errors.py records every 403 as `access.denied`). The detail
    the caller sees stays neutral."""

    def __init__(self, detail, *, reason: str) -> None:
        super().__init__(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
        self.reason = reason


def forbidden(detail, *, reason: str, user: User | None = None) -> PermissionDenied:
    """The 403 to raise for a refused permission. `user`, when given, is
    who was refused, for the access.denied entry: needed when the check
    runs before (or without) the session cookie check that normally names
    them."""
    if user is not None:
        context = request_context.current()
        if context is not None and context.user_id is None:
            context.user_id = user.id
    return PermissionDenied(detail, reason=reason)


class ConcealedDenial(HTTPException):
    """A refusal answered as 404, as if the target didn't exist, so the
    answer doesn't reveal that it does (a customer or folder outside the
    caller's reach, a role beyond their authority, the audit log while it
    is turned off). Audited like a 403 (app/api/errors.py), with the
    reason; the caller only sees the neutral detail."""

    def __init__(self, detail, *, reason: str) -> None:
        super().__init__(status_code=status.HTTP_404_NOT_FOUND, detail=detail)
        self.reason = reason


def concealed(detail, *, reason: str, user: User | None = None) -> ConcealedDenial:
    """The 404 to raise for a refusal that mustn't reveal its target; `user`
    as in `forbidden`."""
    if user is not None:
        context = request_context.current()
        if context is not None and context.user_id is None:
            context.user_id = user.id
    return ConcealedDenial(detail, reason=reason)


NOT_FOUND_REASON = "not_found"


def not_found(detail, *, user: User | None = None) -> ConcealedDenial:
    """The 404 of an id that doesn't exist, on a route that answers 404 to
    conceal one that does (`concealed`): audited the same way, with the
    reason `not_found`, so both answers do the same work before they go out
    and their timing can't tell them apart. `user` as in `forbidden`."""
    return concealed(detail, reason=NOT_FOUND_REASON, user=user)


# --- Grant resolution ------------------------------------------------------
#
# A user's access is the union of what each of their principals gives: their
# role, each group they are in, their own grants and each of their temporary
# grants that hasn't expired (`resolve_user_access`). What one principal
# gives is decided by `resolve_access`, today's rule: its most specific grant
# decides alone, even when that grant holds less than a broader one of the
# same principal. No principal ever takes away what another gives.
#
# Grants and the folder tree are read through a `GrantLookup`, so the same
# decision runs against the database (`UserAccessLookup`, loaded once per
# request in a fixed number of queries; `DbGrantLookup`, one query per step)
# or against a snapshot loaded once (the access report's). Every decision
# says where it came from (`AccessVia`) along with the capabilities.

PRINCIPAL_ROLE = "role"
PRINCIPAL_GROUP = "group"
PRINCIPAL_USER = "user"
PRINCIPAL_TEMPORARY = "temporary"
# `AccessVia.scope_type` of a super admin's access, which no grant decides.
VIA_SUPER_ADMIN = "super_admin"


@dataclass(frozen=True)
class Principal:
    """Who holds grants: a role, a group, a user's own grants (`principal_id`
    is the user's id) or one temporary grant (its id). Only a role can be a
    super admin."""

    principal_type: str
    principal_id: int
    is_super_admin: bool = False
    # A temporary grant's expiry, naive UTC.
    expires_at: datetime | None = None


@dataclass(frozen=True)
class AccessVia:
    """What decided an access: the principal, the scope of its grant that
    decided it (or `VIA_SUPER_ADMIN` with no scope id), what that principal
    gives there and, for a temporary grant, when it expires."""

    principal_type: str
    principal_id: int
    scope_type: str
    scope_id: int | None
    capabilities: frozenset[Capability] = frozenset()
    expires_at: datetime | None = None


@dataclass(frozen=True)
class AccessDecision:
    capabilities: frozenset[Capability]
    via: tuple[AccessVia, ...] = ()


NO_ACCESS = AccessDecision(capabilities=frozenset())


def role_principal(role: Role) -> Principal:
    return Principal(PRINCIPAL_ROLE, role.id, is_super_admin=role.is_super_admin)


def temporary_principal(grant: TemporaryGrant) -> Principal:
    return Principal(PRINCIPAL_TEMPORARY, grant.id, expires_at=grant.expires_at)


@dataclass(frozen=True)
class UserPrincipals:
    """Every principal of one user: their role, their groups, their own
    grants and their temporary grants (the user's and their groups') that
    hadn't expired when these were gathered."""

    role: Principal
    groups: tuple[Principal, ...] = ()
    user: Principal | None = None
    temporary: tuple[Principal, ...] = ()

    @property
    def is_super_admin(self) -> bool:
        return self.role.is_super_admin

    def all(self, *, temporary: bool = True) -> tuple[Principal, ...]:
        own = (self.user,) if self.user is not None else ()
        return (self.role, *self.groups, *own, *(self.temporary if temporary else ()))

    def permanent(self) -> "UserPrincipals":
        """The same without the temporary grants: what delegated authority
        is measured by, so access given for a few hours can't be used to
        give access to others."""
        return UserPrincipals(role=self.role, groups=self.groups, user=self.user)

    def ordinary(self) -> "UserPrincipals":
        """The same with the role resolved by its grants alone, never as a
        super admin."""
        return UserPrincipals(
            role=Principal(PRINCIPAL_ROLE, self.role.principal_id),
            groups=self.groups,
            user=self.user,
            temporary=self.temporary,
        )


class GrantLookup(Protocol):
    def find_grant(self, principal: Principal, scope_type: ScopeType, scope_id: int): ...

    def folder_parent(self, folder_id: int) -> int | None: ...


def _scope_key(scope_type, scope_id: int) -> tuple[str, int]:
    return (str(scope_type), scope_id)


def _temporary_matches(grant, scope_type, scope_id: int) -> bool:
    return grant is not None and _scope_key(grant.scope_type, grant.scope_id) == _scope_key(
        scope_type, scope_id
    )


class DbGrantLookup:
    """`GrantLookup` over the database, one query per step. A temporary
    grant is found only while it hasn't expired at `now`."""

    def __init__(self, session: Session, *, now: datetime | None = None) -> None:
        self.session = session
        self.now = now or utcnow()

    def find_grant(self, principal: Principal, scope_type: ScopeType, scope_id: int):
        kind = principal.principal_type
        if kind == PRINCIPAL_TEMPORARY:
            grant = self.session.get(TemporaryGrant, principal.principal_id)
            if grant is None or grant.expires_at <= self.now:
                return None
            return grant if _temporary_matches(grant, scope_type, scope_id) else None
        model, column = _GRANT_TABLES[kind]
        return self.session.exec(
            select(model).where(
                getattr(model, column) == principal.principal_id,
                model.scope_type == scope_type,
                model.scope_id == scope_id,
            )
        ).first()

    def folder_parent(self, folder_id: int) -> int | None:
        folder = self.session.get(Folder, folder_id)
        return folder.parent_folder_id if folder is not None else None


# The permanent grant tables, by principal type, with the column naming the
# principal.
_GRANT_TABLES = {
    PRINCIPAL_ROLE: (RoleGrant, "role_id"),
    PRINCIPAL_GROUP: (GroupGrant, "group_id"),
    PRINCIPAL_USER: (UserGrant, "user_id"),
}


def principal_grants(
    session: Session, principal: Principal, *, now: datetime | None = None
) -> list:
    """Every grant of one principal, read from the database: none for a
    temporary grant that has expired at `now`."""
    if principal.principal_type == PRINCIPAL_TEMPORARY:
        grant = session.get(TemporaryGrant, principal.principal_id)
        if grant is None or grant.expires_at <= (now or utcnow()):
            return []
        return [grant]
    model, column = _GRANT_TABLES[principal.principal_type]
    return list(
        session.exec(select(model).where(getattr(model, column) == principal.principal_id)).all()
    )


class UserAccessLookup:
    """One user's principals and every grant they hold, with the folder
    tree, loaded at once in a fixed number of queries whatever the number of
    groups, grants or sources; a `GrantLookup` over them. Temporary grants
    are those that hadn't expired at `now`, fixed when it is built, so one
    request decides with one clock. Get it with `user_access_lookup`, which
    keeps one per user and session until the session writes, commits or
    rolls back, and shares it between requests through the access cache
    (`app/auth/access_cache.py`).

    Immutable once built, so one lookup can be used by several threads: the
    grants are rows read outside the session (`all_detached`), never loaded
    or expired by it, and the mappings are read-only."""

    # What a lookup reads, by model: None for every column, or the columns.
    # Each of these is in access_cache.ACCESS_TABLES (with those columns among
    # its access columns), so a change to any of them invalidates the cache.
    READS: dict[type, tuple[str, ...] | None] = {
        Role: None,
        UserGroupMember: None,
        RoleGrant: None,
        GroupGrant: None,
        UserGrant: None,
        TemporaryGrant: None,
        Folder: ("id", "parent_folder_id"),
        User: ("id", "role_id"),
    }

    def __init__(self, session: Session, user: User, *, now: datetime | None = None) -> None:
        self.now = now or utcnow()
        role = user.role
        role_p = role_principal(role)
        grants: dict[tuple[str, int], dict[tuple[str, int], object]] = {}
        self._grants: Mapping[tuple[str, int], Mapping[tuple[str, int], object]] = MappingProxyType(
            {}
        )
        self._parents: Mapping[int, int | None] = MappingProxyType({})
        if role.is_super_admin:
            self.principals = UserPrincipals(role=role_p)
            return

        def add(principal: Principal, rows) -> None:
            held = grants.setdefault((principal.principal_type, principal.principal_id), {})
            for grant in rows:
                held[_scope_key(grant.scope_type, grant.scope_id)] = grant

        group_ids = sorted(
            session.exec(
                select(UserGroupMember.group_id).where(UserGroupMember.user_id == user.id)
            ).all()
        )
        add(role_p, all_detached(session, RoleGrant, RoleGrant.role_id == role.id))
        groups = tuple(Principal(PRINCIPAL_GROUP, group_id) for group_id in group_ids)
        if group_ids:
            for grant in all_detached(session, GroupGrant, GroupGrant.group_id.in_(group_ids)):
                add(Principal(PRINCIPAL_GROUP, grant.group_id), [grant])
        user_p = Principal(PRINCIPAL_USER, user.id)
        add(user_p, all_detached(session, UserGrant, UserGrant.user_id == user.id))

        held_by = TemporaryGrant.user_id == user.id
        if group_ids:
            held_by = or_(held_by, TemporaryGrant.group_id.in_(group_ids))
        temporary = []
        for grant in sorted(
            all_detached(session, TemporaryGrant, held_by, TemporaryGrant.expires_at > self.now),
            key=lambda grant: grant.id,
        ):
            principal = temporary_principal(grant)
            temporary.append(principal)
            add(principal, [grant])

        self._grants = MappingProxyType(
            {key: MappingProxyType(held) for key, held in grants.items()}
        )
        self._parents = MappingProxyType(
            {
                folder_id: parent_id
                for folder_id, parent_id in session.exec(
                    select(Folder.id, Folder.parent_folder_id)
                ).all()
            }
        )
        self.principals = UserPrincipals(
            role=role_p, groups=groups, user=user_p, temporary=tuple(temporary)
        )

    def still_current(self, now: datetime) -> bool:
        """Whether this may still be used at `now`: none of its temporary
        grants has expired since, and it is younger than `LOOKUP_MAX_AGE`
        (a session kept open longer than a request, by a scheduled job,
        then sees changes others commit)."""
        if now - self.now >= LOOKUP_MAX_AGE:
            return False
        return all(p.expires_at is None or p.expires_at > now for p in self.principals.temporary)

    def find_grant(self, principal: Principal, scope_type: ScopeType, scope_id: int):
        held = self._grants.get((principal.principal_type, principal.principal_id))
        if not held:
            return None
        return held.get(_scope_key(scope_type, scope_id))

    def grants_of(self, principal: Principal) -> list:
        held = self._grants.get((principal.principal_type, principal.principal_id), {})
        return list(held.values())

    def folder_parent(self, folder_id: int) -> int | None:
        return self._parents.get(folder_id)


_LOOKUPS_KEY = "perchtail_user_access_lookups"
LOOKUP_MAX_AGE = timedelta(seconds=5)


def user_access_lookup(session: Session, user: User) -> UserAccessLookup:
    """The `UserAccessLookup` of `user` for this session (one request).
    Forgotten whenever the session flushes, commits a transaction that
    wrote, or rolls back, so a change made in the request is always seen;
    pending changes are flushed first, as a query would autoflush them. A
    commit that wrote nothing (the end of a read transaction between a
    request's steps, `end_read_transaction`) keeps it, so the request's steps
    load it once.

    Between requests it comes from the access cache (`access_cache`), which
    serves a lookup only while nothing that decides access has been
    committed since its reads; a session that wrote to an access table in
    its current transaction builds its own, so it sees its own change. Either
    way a lookup is used for at most `LOOKUP_MAX_AGE`, and not once one of
    its temporary grants has expired (`still_current`)."""
    if session.autoflush and (session.new or session.dirty or session.deleted):
        session.flush()
    lookups = session.info.setdefault(_LOOKUPS_KEY, {})
    key = (user.id, user.role_id)
    now = utcnow()
    lookup = lookups.get(key)
    if lookup is not None and not lookup.still_current(now):
        lookup = None
    if lookup is None:
        lookup = _shared_lookup(session, user, now)
        if session.autoflush:
            lookups[key] = lookup
    return lookup


def _shared_lookup(session: Session, user: User, now: datetime) -> UserAccessLookup:
    if not access_cache.enabled() or access_cache.wrote_access(session):
        return UserAccessLookup(session, user)
    cache = access_cache.get_access_cache()
    # The database is part of the key: the ids of another database (a test
    # suite's) are other users.
    key = (id(session.get_bind()), user.id, user.role_id)
    cached = cache.get(key, lambda lookup: lookup.still_current(now))
    if cached is not None:
        return cached
    generation = access_cache.generation_for_build(session)
    lookup = UserAccessLookup(session, user)
    if generation is not None and session.autoflush and not access_cache.wrote_access(session):
        cache.put(key, generation, lookup, lambda old: old.still_current(now))
    return lookup


def _forget_lookups(session, *_args) -> None:
    session.info.pop(_LOOKUPS_KEY, None)


def _forget_lookups_if_wrote(session) -> None:
    # after_commit runs before after_transaction_end, where app.db forgets
    # the transaction's write mark, so the mark is still there to read.
    if wrote_in_transaction(session):
        _forget_lookups(session)


for _event in ("after_flush", "after_rollback", "after_soft_rollback"):
    event.listen(OrmSession, _event, _forget_lookups)
event.listen(OrmSession, "after_commit", _forget_lookups_if_wrote)


def resolve_access(
    lookup: GrantLookup,
    principal: Principal,
    *,
    source_id: int | None = None,
    is_system: bool = False,
    folder_id: int | None,
    customer_id: int | None,
) -> AccessDecision:
    """What `principal` holds on a source (`source_id`, placed at `folder_id`
    and `customer_id`), or, with no `source_id`, at a folder or at the
    customer's root:

    - no grant reaches a system source; only a super admin does;
    - a super admin holds everything;
    - otherwise the most specific grant of the principal decides alone: on
      the source, then its folder and each folder above it, nearest first,
      then the customer. A grant decides even when it holds nothing, so a
      narrower grant can take away what a broader one gives;
    - with no grant, nothing.

    A folder chain that loops back on itself (which the folders API never
    creates) holds nothing, rather than walking forever."""
    if principal.is_super_admin:
        return _super_admin_access(principal)
    if is_system:
        return NO_ACCESS

    def decided(grant) -> AccessDecision:
        held = grant.capabilities or []
        capabilities = frozenset(c for c in Capability if c in held)
        return AccessDecision(
            capabilities=capabilities,
            via=(
                AccessVia(
                    principal.principal_type,
                    principal.principal_id,
                    str(grant.scope_type),
                    grant.scope_id,
                    capabilities=capabilities,
                    expires_at=principal.expires_at,
                ),
            ),
        )

    if source_id is not None:
        grant = lookup.find_grant(principal, ScopeType.source, source_id)
        if grant is not None:
            return decided(grant)

    walked: set[int] = set()
    while folder_id is not None:
        if folder_id in walked:
            return NO_ACCESS
        walked.add(folder_id)
        grant = lookup.find_grant(principal, ScopeType.folder, folder_id)
        if grant is not None:
            return decided(grant)
        folder_id = lookup.folder_parent(folder_id)

    if customer_id is not None:
        grant = lookup.find_grant(principal, ScopeType.customer, customer_id)
        if grant is not None:
            return decided(grant)

    return NO_ACCESS


def _super_admin_access(principal: Principal) -> AccessDecision:
    return AccessDecision(
        capabilities=frozenset(Capability),
        via=(AccessVia(principal.principal_type, principal.principal_id, VIA_SUPER_ADMIN, None),),
    )


def resolve_user_access(
    lookup: GrantLookup,
    principals: UserPrincipals,
    *,
    source_id: int | None = None,
    is_system: bool = False,
    folder_id: int | None,
    customer_id: int | None,
    temporary: bool = True,
) -> AccessDecision:
    """What a user (`principals`) holds on a source, or at a folder or a
    customer's root:

    - a super admin (by role) holds everything;
    - no group, own grant or temporary grant reaches a system source, nor
      does a role short of super admin;
    - otherwise the union of what each principal gives, each decided by
      `resolve_access` (its most specific grant decides for it alone): the
      role, each group, the user's own grants and, unless `temporary` is
      False, each temporary grant the principals hold (only those that
      hadn't expired when they were gathered). `via` lists each principal
      that gave something, with what it gave.

    A grant never takes away what another principal gives: a role's
    narrower grant only narrows what the role itself gives."""
    if principals.is_super_admin:
        return _super_admin_access(principals.role)
    if is_system:
        return NO_ACCESS
    capabilities: set[Capability] = set()
    via: list[AccessVia] = []
    for principal in principals.all(temporary=temporary):
        decision = resolve_access(
            lookup,
            principal,
            source_id=source_id,
            folder_id=folder_id,
            customer_id=customer_id,
        )
        if decision.capabilities:
            capabilities |= decision.capabilities
            via.extend(decision.via)
    if not capabilities:
        return NO_ACCESS
    return AccessDecision(capabilities=frozenset(capabilities), via=tuple(via))


def _user_access_at(
    session: Session,
    user: User,
    *,
    folder_id: int | None,
    customer_id: int | None,
    temporary: bool = True,
) -> AccessDecision:
    lookup = user_access_lookup(session, user)
    return resolve_user_access(
        lookup,
        lookup.principals,
        folder_id=folder_id,
        customer_id=customer_id,
        temporary=temporary,
    )


def holds_capability_at(
    session: Session,
    user: User,
    *,
    folder_id: int | None,
    customer_id: int | None,
    capability: Capability,
) -> bool:
    """Whether `user` holds `capability` at a folder (or, with no folder, at
    the customer's root), by the grant resolution a source placed there
    would get: the folder, its ancestors, then the customer, for each of the
    user's principals. Super admins hold everything. Used to check both what
    is being moved and where it goes, so a move can never widen the mover's
    own access."""
    decision = _user_access_at(session, user, folder_id=folder_id, customer_id=customer_id)
    return capability in decision.capabilities


class _Reparented:
    """A `GrantLookup` that sees one folder under another parent: where a
    folder being moved would sit."""

    def __init__(self, lookup: GrantLookup, folder_id: int, parent_id: int | None) -> None:
        self.lookup = lookup
        self.folder_id = folder_id
        self.parent_id = parent_id

    def find_grant(self, principal: Principal, scope_type: ScopeType, scope_id: int):
        return self.lookup.find_grant(principal, scope_type, scope_id)

    def folder_parent(self, folder_id: int) -> int | None:
        if folder_id == self.folder_id:
            return self.parent_id
        return self.lookup.folder_parent(folder_id)


def move_keeps_access_within(
    session: Session,
    user: User,
    *,
    scope_type: ScopeType,
    scope_id: int,
    from_folder_id: int | None,
    from_customer_id: int | None,
    to_folder_id: int | None,
    to_customer_id: int | None,
) -> bool:
    """Whether moving a folder or source (`scope_type`/`scope_id`) from one
    place to another leaves the mover with no capability they didn't
    already have: the mover's effective access (the union of their role,
    groups, own grants and temporary grants) on the item itself where it
    lands must all be held where it is now.

    For a folder, the same is checked at every folder and source below it
    on which any of the mover's principals has a grant of its own: there
    that principal keeps giving what it gives, while the others give what
    they give where the folder lands, so the union there can change
    differently from the item's (two principals swapping what they give
    would otherwise let such a place gain). Everywhere else below, the
    effective access is the item's or that of such a place above it.

    The same is then checked without the temporary grants: a temporary
    grant where the item is now can't justify a move, or the access it
    gives would stay, through the permanent principals, after it expires.
    Super admins hold everything."""
    if user.role.is_super_admin:
        return True
    lookup = user_access_lookup(session, user)
    move = {
        "scope_type": scope_type,
        "scope_id": scope_id,
        "from_folder_id": from_folder_id,
        "from_customer_id": from_customer_id,
        "to_folder_id": to_folder_id,
        "to_customer_id": to_customer_id,
    }
    return _move_keeps_within(
        session, lookup, lookup.principals, temporary=True, **move
    ) and _move_keeps_within(
        session, lookup, lookup.principals.permanent(), temporary=False, **move
    )


def _move_keeps_within(
    session: Session,
    lookup: UserAccessLookup,
    principals: UserPrincipals,
    *,
    temporary: bool,
    scope_type: ScopeType,
    scope_id: int,
    from_folder_id: int | None,
    from_customer_id: int | None,
    to_folder_id: int | None,
    to_customer_id: int | None,
) -> bool:
    """move_keeps_access_within for one set of principals."""
    if scope_type == ScopeType.source:
        place = {"source_id": scope_id}
        held_before = resolve_user_access(
            lookup,
            principals,
            **place,
            folder_id=from_folder_id,
            customer_id=from_customer_id,
            temporary=temporary,
        ).capabilities
        held_after = resolve_user_access(
            lookup,
            principals,
            **place,
            folder_id=to_folder_id,
            customer_id=to_customer_id,
            temporary=temporary,
        ).capabilities
        return held_after <= held_before

    before_lookup = _Reparented(lookup, scope_id, from_folder_id)
    after_lookup = _Reparented(lookup, scope_id, to_folder_id)
    places: list[dict] = [{"folder_id": scope_id}]
    places.extend(_granted_places_below(session, lookup, principals, scope_id))
    for place in places:
        held_before = resolve_user_access(
            before_lookup, principals, **place, customer_id=from_customer_id, temporary=temporary
        ).capabilities
        held_after = resolve_user_access(
            after_lookup, principals, **place, customer_id=to_customer_id, temporary=temporary
        ).capabilities
        if not held_after <= held_before:
            return False
    return True


def _granted_places_below(
    session: Session, lookup: UserAccessLookup, principals: UserPrincipals, folder_id: int
) -> list[dict]:
    """Every folder strictly below `folder_id`, and every source in it or
    below it, on which one of `principals` has a grant of its own, as
    `resolve_user_access` keyword arguments."""
    folder_ids: set[int] = set()
    source_ids: set[int] = set()
    for principal in principals.all():
        for grant in lookup.grants_of(principal):
            if grant.scope_type == ScopeType.folder:
                folder_ids.add(grant.scope_id)
            elif grant.scope_type == ScopeType.source:
                source_ids.add(grant.scope_id)

    def within(candidate: int | None) -> bool:
        walked: set[int] = set()
        while candidate is not None and candidate not in walked:
            if candidate == folder_id:
                return True
            walked.add(candidate)
            candidate = lookup.folder_parent(candidate)
        return False

    places: list[dict] = [
        {"folder_id": below}
        for below in sorted(folder_ids)
        if below != folder_id and within(lookup.folder_parent(below))
    ]
    if source_ids:
        for source_id, source_folder_id in session.exec(
            select(Source.id, Source.folder_id).where(Source.id.in_(sorted(source_ids)))
        ).all():
            if within(source_folder_id):
                places.append({"source_id": source_id, "folder_id": source_folder_id})
    return places


def resolve_capability(
    session: Session, user: User, source: Source, capability: Capability
) -> bool:
    """Grant-resolution logic: no grant can reach a system source short of super-admin; for
    each of the user's principals the most specific scope wins — a
    source-scoped grant beats a folder-scoped one, which beats a (possibly
    deeper) parent folder's, which beats the customer-scoped one — and the
    user holds what any of them gives; otherwise deny. Decided by
    `resolve_user_access`."""
    return capability in resolve_source_access(session, user, source).capabilities


def resolve_source_access(session: Session, user: User, source: Source) -> AccessDecision:
    """Everything `user` holds on `source`, and what decided it."""
    lookup = user_access_lookup(session, user)
    return resolve_user_access(
        lookup,
        lookup.principals,
        source_id=source.id,
        is_system=source.is_system,
        folder_id=source.folder_id,
        customer_id=source.customer_id,
    )


def visible_source_ids(
    session: Session, user: User, capability: Capability = Capability.view
) -> set[int] | None:
    """Returns the set of non-system source ids the user holds `capability`
    on, or None to mean "all" (super-admin). Used to RBAC-filter the sources
    list endpoint without duplicating a per-source check at the call site."""
    if user.role.is_super_admin:
        return None

    lookup = user_access_lookup(session, user)
    rows = all_rows(
        session,
        select(Source.id, Source.folder_id, Source.customer_id).where(Source.is_system.is_(False)),
    )
    return {
        source_id
        for source_id, folder_id, customer_id in rows
        if capability
        in resolve_user_access(
            lookup,
            lookup.principals,
            source_id=source_id,
            is_system=False,
            folder_id=folder_id,
            customer_id=customer_id,
        ).capabilities
    }


@dataclass(frozen=True)
class OrgReach:
    """The customers and folders a role's grants reach (see `org_reach`)."""

    customer_ids: frozenset[int]
    folder_ids: frozenset[int]


def org_reach(session: Session, user: User) -> OrgReach | None:
    """The customers and folders `user` may see in the organization's
    structure, or None for all of them (super admin). Customers and folder
    names are information of each customer, so a user only sees those the
    grants of their principals (role, groups, own grants, temporary grants
    not expired) reach:

    - a customer with a grant on it, on one of its folders or on one of its
      sources;
    - every folder of a customer with a customer grant;
    - a folder with a grant, and every folder below it;
    - the folder holding a source with a grant, and the folders above that
      one, for the path to it.

    Any grant holding at least one capability counts: this only decides what
    the lists show and what answers 404. What may be done there is still
    checked by grant resolution. A grant holding nothing reaches nothing
    (none can be saved any more, but one saved before may remain)."""
    if user.role.is_super_admin:
        return None

    # Every principal's grants count: the role's, each group's, the user's
    # own and each temporary grant that hasn't expired.
    lookup = user_access_lookup(session, user)
    grants = [
        grant
        for principal in lookup.principals.all()
        for grant in lookup.grants_of(principal)
        if grant.capabilities
    ]
    if not grants:
        return OrgReach(customer_ids=frozenset(), folder_ids=frozenset())

    folders_by_id = {f.id: f for f in session.exec(select(Folder)).all()}
    children: dict[int, list[int]] = {}
    for folder in folders_by_id.values():
        if folder.parent_folder_id is not None:
            children.setdefault(folder.parent_folder_id, []).append(folder.id)

    customer_ids: set[int] = set()
    folder_ids: set[int] = set()

    def add_with_descendants(folder_id: int) -> None:
        pending = [folder_id]
        while pending:
            current = pending.pop()
            if current in folder_ids:
                continue
            folder_ids.add(current)
            pending.extend(children.get(current, []))

    def add_with_ancestors(folder_id: int | None) -> None:
        # The whole chain: a folder already reached by another grant (from
        # above it) doesn't mean the folders above it are.
        walked: set[int] = set()
        while folder_id is not None and folder_id not in walked:
            folder = folders_by_id.get(folder_id)
            if folder is None:
                return
            walked.add(folder_id)
            folder_ids.add(folder_id)
            folder_id = folder.parent_folder_id

    granted_customers = {g.scope_id for g in grants if g.scope_type == ScopeType.customer}
    for folder in folders_by_id.values():
        if folder.customer_id in granted_customers:
            folder_ids.add(folder.id)
    customer_ids |= granted_customers

    for grant in grants:
        if grant.scope_type == ScopeType.folder:
            folder = folders_by_id.get(grant.scope_id)
            if folder is not None:
                customer_ids.add(folder.customer_id)
                add_with_descendants(folder.id)
        elif grant.scope_type == ScopeType.source:
            source = session.get(Source, grant.scope_id)
            if source is None or source.is_system:
                continue
            if source.customer_id is not None:
                customer_ids.add(source.customer_id)
            add_with_ancestors(source.folder_id)

    return OrgReach(customer_ids=frozenset(customer_ids), folder_ids=frozenset(folder_ids))


def source_in_reach(session: Session, user: User, source: Source) -> bool:
    """Whether `source` is within `user`'s reach: they hold at least one
    capability on it by grant resolution (super admins reach every source,
    the system one included). A source outside it answers like one that
    doesn't exist (`concealed`), as customers and folders do."""
    return bool(resolve_source_access(session, user, source).capabilities)


SOURCE_NOT_FOUND = "Source not found"


def get_source_in_reach(session: Session, user: User, source_id: int) -> Source:
    """The source, or 404, audited either way: `not_found` when there is
    none, `concealed` when it exists outside `user`'s reach, so the answer
    and the work behind it are the same."""
    source = session.get(Source, source_id)
    if source is None:
        raise not_found(SOURCE_NOT_FOUND, user=user)
    if not source_in_reach(session, user, source):
        raise concealed(SOURCE_NOT_FOUND, reason="source_out_of_reach", user=user)
    return source


def record_access_denied(
    session: Session,
    user: User,
    *,
    attempted: str,
    target_type: str | None,
    target_id: int | None,
    reason: str,
) -> None:
    """The `access.denied` entry for a refusal an endpoint answers itself
    rather than with a 403 (one item of a batch, for example), in the same
    shape app/api/errors.py records. Doesn't commit."""
    record_audit_event(
        session,
        user_id=user.id,
        action="access.denied",
        target_type=target_type,
        target_id=target_id,
        metadata={"attempted": attempted, "reason": reason},
    )


def holds_on_customer_itself(
    session: Session, user: User, customer_id: int, capability: Capability
) -> bool:
    """Whether any of `user`'s principals (role, groups, own grants,
    temporary grants not expired) has a grant on the customer itself
    holding `capability`; a grant on one of its folders or sources doesn't
    count. Super admins hold everything."""
    if user.role.is_super_admin:
        return True
    lookup = user_access_lookup(session, user)
    for principal in lookup.principals.all():
        grant = lookup.find_grant(principal, ScopeType.customer, customer_id)
        if grant is not None and capability in (grant.capabilities or []):
            return True
    return False


def customer_in_reach(session: Session, user: User, customer_id: int) -> bool:
    reach = org_reach(session, user)
    return reach is None or customer_id in reach.customer_ids


def folder_in_reach(session: Session, user: User, folder_id: int) -> bool:
    reach = org_reach(session, user)
    return reach is None or folder_id in reach.folder_ids


def visible_customer_ids(session: Session, user: User) -> set[int] | None:
    """Returns the set of customer ids the user has any grant reaching
    (customer-scoped, or a folder/source grant somewhere underneath it), or
    None for "all" (super-admin); see `org_reach`."""
    reach = org_reach(session, user)
    return None if reach is None else set(reach.customer_ids)


@dataclass
class FolderVisibilityContext:
    """Precomputed, request-scoped state for `folder_path_boundary` below —
    built once per request (via `build_folder_visibility_context`), not
    once per source, so serializing a whole `GET /sources` list doesn't
    cost a folder/grant lookup per source per ancestor level."""

    is_super_admin: bool
    folders_by_id: dict[int, Folder] = field(default_factory=dict)
    # Whose access decides the boundary, and the grants to decide it with.
    lookup: GrantLookup | None = None
    principals: UserPrincipals | None = None


def build_folder_visibility_context(session: Session, user: User) -> FolderVisibilityContext:
    # Outside the session (all_detached): only their columns are read.
    folders_by_id = {f.id: f for f in all_detached(session, Folder)}
    if user.role.is_super_admin:
        return FolderVisibilityContext(is_super_admin=True, folders_by_id=folders_by_id)

    lookup = user_access_lookup(session, user)
    return FolderVisibilityContext(
        is_super_admin=False,
        folders_by_id=folders_by_id,
        lookup=lookup,
        principals=lookup.principals,
    )


def _context_decision(ctx: FolderVisibilityContext, source: Source) -> AccessDecision:
    if ctx.lookup is None or ctx.principals is None:
        return NO_ACCESS
    return resolve_user_access(
        ctx.lookup,
        ctx.principals,
        source_id=source.id,
        is_system=source.is_system,
        folder_id=source.folder_id,
        customer_id=source.customer_id,
    )


def folder_path_boundary(
    ctx: FolderVisibilityContext, source: Source, decision: AccessDecision | None = None
) -> int | None:
    """Returns the folder id at which a source's displayed folder ancestor
    chain (api/sources.py's `folder_path`) should stop walking upward, or
    None for "no boundary" (show the whole chain up to the top). A grant
    scoped to a specific folder or source authorizes visibility into that
    scope and everything beneath it, not its own ancestors — so revealing
    folder names above the grant's own scope would leak organizational
    structure a narrower grant was never meant to disclose (per-folder and
    per-source scoping: "most specific scope wins"). A
    customer-level grant (or super-admin) already implies visibility into
    the customer's whole structure, so nothing is truncated there.

    The boundary is the broadest scope among the grants that give the user
    something on the source (`AccessDecision.via`, one per principal that
    gives something): a customer grant, none; else the highest folder
    among them; else, with only source grants, the source's own folder.
    One principal's narrower grant never hides what another principal's
    broader grant shows. With nothing given on the source (it shouldn't be
    shown at all), only its own folder. `decision`, when given, is what
    `resolve_source_access` already answered for this user and source, so
    a caller that has it doesn't resolve it again."""
    if ctx.is_super_admin:
        return None
    if decision is None:
        decision = _context_decision(ctx, source)
    if any(via.scope_type == ScopeType.customer for via in decision.via):
        return None
    granted_folders = {via.scope_id for via in decision.via if via.scope_type == ScopeType.folder}

    boundary = source.folder_id
    folder_id = source.folder_id
    walked: set[int] = set()
    while folder_id is not None and folder_id not in walked:
        walked.add(folder_id)
        if folder_id in granted_folders:
            boundary = folder_id
        folder = ctx.folders_by_id.get(folder_id)
        folder_id = folder.parent_folder_id if folder else None
    return boundary


def delete_scope_grants(
    session: Session, scope_type: ScopeType, scope_id: int, *, actor_user_id: int | None
) -> None:
    """Grant scope ids have no FK (they can point at three tables), so the
    database won't clean these up itself when a customer/folder/source is
    deleted -- callers deleting one of those must call this in the same
    transaction. Removes the role, group, user and temporary grants on that
    scope; each temporary grant that hadn't expired yet is recorded as
    revoked (`access.revoked`, reason `scope_deleted`), by `actor_user_id`.
    Doesn't commit."""
    now = utcnow()
    for model in (RoleGrant, GroupGrant, UserGrant):
        for grant in session.exec(
            select(model).where(model.scope_type == scope_type, model.scope_id == scope_id)
        ).all():
            session.delete(grant)
    for grant in session.exec(
        select(TemporaryGrant)
        .where(TemporaryGrant.scope_type == scope_type, TemporaryGrant.scope_id == scope_id)
        .order_by(TemporaryGrant.id)
    ).all():
        if grant.expires_at > now:
            record_temporary_revoked(
                session, actor_user_id=actor_user_id, grant=grant, reason="scope_deleted"
            )
        session.delete(grant)


def record_temporary_revoked(
    session: Session, *, actor_user_id: int | None, grant: TemporaryGrant, reason: str
) -> None:
    """The `access.revoked` entry of a temporary grant ended before it
    expired, with why it ended (`reason`). Doesn't commit."""
    record_audit_event(
        session,
        user_id=actor_user_id,
        action="access.revoked",
        target_type="temporary_grant",
        target_id=grant.id,
        metadata={**temporary_grant_metadata(grant), "reason": reason},
    )


def temporary_grant_metadata(grant: TemporaryGrant) -> dict:
    """What the audit entries of a temporary grant record about it: who holds
    it, where, what, until when (UTC), who gave it and the reason it was
    given (`grant_reason`)."""
    if grant.user_id is not None:
        principal_type, principal_id = PRINCIPAL_USER, grant.user_id
    else:
        principal_type, principal_id = PRINCIPAL_GROUP, grant.group_id
    return {
        "temporary_grant_id": grant.id,
        "principal_type": principal_type,
        "principal_id": principal_id,
        "scope_type": str(grant.scope_type),
        "scope_id": grant.scope_id,
        "capabilities": [str(c) for c in Capability if c in (grant.capabilities or [])],
        "expires_at": grant.expires_at.isoformat(timespec="seconds") + "Z",
        "granted_by": grant.created_by_id,
        "grant_reason": grant.reason,
    }


def require_capability(capability: Capability, get_current_user: Callable[..., User]):
    """FastAPI dependency factory wrapping grant resolution. `get_current_user`
    is injected by the caller rather than hardcoded here, since session/token
    issuance (api/auth.py) isn't built yet — this lets routes wire in
    whichever current-user dependency exists once it is."""

    @ends_read_transaction
    def dependency(
        source_id: int,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_session),
    ) -> Source:
        # A source outside the user's reach answers like a missing one; one
        # they reach without `capability` is a plain refusal.
        source = get_source_in_reach(session, user, source_id)
        if not resolve_capability(session, user, source, capability):
            raise forbidden("Not permitted", reason=f"missing_capability:{capability}", user=user)
        return source

    return dependency


def require_global_capability(capability: GlobalCapability, get_current_user: Callable[..., User]):
    """FastAPI dependency factory for endpoints gated by a global capability
    (manage_users, manage_roles, manage_sso, create_source) rather than a
    per-source/folder/customer grant — e.g. the users/roles/customers admin
    surfaces. Super-admins always pass, same as everywhere else."""

    @ends_read_transaction
    def dependency(user: User = Depends(get_current_user)) -> User:
        if user.role.is_super_admin:
            return user
        if capability in user.role.global_capabilities:
            return user
        raise forbidden(
            "Not permitted", reason=f"missing_global_capability:{capability}", user=user
        )

    return dependency


def require_any_global_capability(
    capabilities: tuple[GlobalCapability, ...], get_current_user: Callable[..., User]
):
    """Like `require_global_capability`, passing with any one of
    `capabilities`."""

    @ends_read_transaction
    def dependency(user: User = Depends(get_current_user)) -> User:
        if user.role.is_super_admin:
            return user
        if any(capability in user.role.global_capabilities for capability in capabilities):
            return user
        names = "|".join(str(capability) for capability in capabilities)
        raise forbidden("Not permitted", reason=f"missing_global_capability:{names}", user=user)

    return dependency


ROLE_BEYOND_AUTHORITY = "Not permitted: that role has privileges beyond your own"


def _actor_holds_at_scope(
    session: Session, actor: User, scope_type: ScopeType, scope_id: int
) -> frozenset[Capability] | None:
    """What `actor` holds at a customer, folder or source for delegated
    authority: their effective access there (the union of their role,
    groups and own grants, each principal's most specific grant deciding
    for it), without their temporary grants, so access given for a while
    can't be used to give access to others. None when the scope no longer
    exists (a grant there gives nothing)."""
    lookup = user_access_lookup(session, actor)
    principals = lookup.principals.ordinary()
    if scope_type == ScopeType.source:
        source = session.get(Source, scope_id)
        if source is None:
            return None
        decision = resolve_user_access(
            lookup,
            principals,
            source_id=source.id,
            is_system=source.is_system,
            folder_id=source.folder_id,
            customer_id=source.customer_id,
            temporary=False,
        )
    elif scope_type == ScopeType.folder:
        folder = session.get(Folder, scope_id)
        if folder is None:
            return None
        decision = resolve_user_access(
            lookup,
            principals,
            folder_id=folder.id,
            customer_id=folder.customer_id,
            temporary=False,
        )
    else:
        decision = resolve_user_access(
            lookup, principals, folder_id=None, customer_id=scope_id, temporary=False
        )
    return decision.capabilities


def _scope_chain(session: Session, scope_type: ScopeType, scope_id: int) -> list[tuple]:
    """A scope and every scope above it, nearest first: a source, its folder
    chain and its customer; a folder, its parents and its customer; a
    customer alone. Scopes that no longer exist end the chain."""
    chain: list[tuple] = [(scope_type, scope_id)]
    folder_id: int | None = None
    customer_id: int | None = None
    if scope_type == ScopeType.source:
        source = session.get(Source, scope_id)
        if source is None:
            return chain
        folder_id, customer_id = source.folder_id, source.customer_id
    elif scope_type == ScopeType.folder:
        folder = session.get(Folder, scope_id)
        if folder is None:
            return chain
        folder_id, customer_id = folder.parent_folder_id, folder.customer_id
    while folder_id is not None:
        chain.append((ScopeType.folder, folder_id))
        folder = session.get(Folder, folder_id)
        folder_id = folder.parent_folder_id if folder else None
    if customer_id is not None:
        chain.append((ScopeType.customer, customer_id))
    return chain


def grant_within_authority(
    session: Session,
    actor: User,
    *,
    scope_type: ScopeType,
    scope_id: int,
    capabilities: list[Capability],
    role_id: int | None = None,
    target: Principal | None = None,
) -> bool:
    """Whether a grant of `capabilities` at one scope is within what `actor`
    holds there themselves: by their effective access at that scope (the
    union of their role, groups and own grants, never their temporary
    grants), and in every narrower scope beneath it where one of those
    principals has a grant (a folder or source the actor may hold less
    in), by their effective access there. A narrower scope where the
    principal being changed (`target`: a role, a group, a user's own grants;
    `role_id` is short for a role) has its own grant, at it or between it
    and this scope, is governed by that grant instead, so it isn't compared
    here. A grant whose scope no longer exists gives nothing, so it is
    within anyone's authority."""
    if actor.role.is_super_admin:
        return True
    if target is None and role_id is not None:
        target = Principal(PRINCIPAL_ROLE, role_id)
    wanted = set(capabilities)
    held = _actor_holds_at_scope(session, actor, scope_type, scope_id)
    if held is None:
        return True
    if not wanted <= held:
        return False
    if not wanted:
        return True

    target_scopes: set[tuple] = set()
    if target is not None:
        target_scopes = {
            _scope_key(g.scope_type, g.scope_id) for g in principal_grants(session, target)
        }
    lookup = user_access_lookup(session, actor)
    here = _scope_key(scope_type, scope_id)
    narrower: set[tuple[str, int]] = set()
    for principal in lookup.principals.permanent().all():
        for own in lookup.grants_of(principal):
            scopes = _scope_chain(session, own.scope_type, own.scope_id)
            chain = [_scope_key(st, sid) for st, sid in scopes]
            if here not in chain[1:]:
                continue
            if any(scope in target_scopes for scope in chain[: chain.index(here)]):
                continue
            narrower.add(chain[0])
    for narrow_type, narrow_id in sorted(narrower):
        held_there = _actor_holds_at_scope(session, actor, ScopeType(narrow_type), narrow_id)
        if held_there is not None and not wanted <= held_there:
            return False
    return True


def role_within_authority(session: Session, actor: User, role: Role) -> bool:
    """Whether `actor` may assign, edit, or act on users holding `role`
    without that being a privilege escalation. A delegated admin
    (manage_users / manage_roles / manage_sso, short of super-admin) can
    only work with roles that are no more powerful than their own: never a
    super-admin role, never one carrying a global capability the actor
    doesn't hold themselves, and never one with a grant reaching beyond what
    the actor holds at that grant's scope (see grant_within_authority).
    Without this, any of those capabilities is a path to wider access --
    e.g. manage_users assigning itself the Super Admin role, resetting a
    super-admin's password, or assigning someone a role that sees customers
    the admin can't."""
    if actor.role.is_super_admin:
        return True
    if role.is_super_admin:
        return False
    if not set(role.global_capabilities) <= set(actor.role.global_capabilities):
        return False
    grants = session.exec(select(RoleGrant).where(RoleGrant.role_id == role.id)).all()
    return all(
        grant_within_authority(
            session,
            actor,
            scope_type=grant.scope_type,
            scope_id=grant.scope_id,
            capabilities=grant.capabilities,
            role_id=role.id,
        )
        for grant in grants
    )


def _principal_within_authority(session: Session, actor: User, principal: Principal) -> bool:
    return all(
        grant_within_authority(
            session,
            actor,
            scope_type=grant.scope_type,
            scope_id=grant.scope_id,
            capabilities=grant.capabilities or [],
            target=principal,
        )
        for grant in principal_grants(session, principal)
    )


def group_within_authority(session: Session, actor: User, group: UserGroup) -> bool:
    """Whether every grant of `group`, and every temporary grant it holds
    that hasn't expired, is within `actor`'s authority (see
    grant_within_authority). Groups carry no global capability."""
    if actor.role.is_super_admin:
        return True
    if not _principal_within_authority(session, actor, Principal(PRINCIPAL_GROUP, group.id)):
        return False
    return all(
        _principal_within_authority(session, actor, temporary_principal(grant))
        for grant in _active_temporary_grants(session, TemporaryGrant.group_id == group.id)
    )


def user_within_authority(session: Session, actor: User, user: User) -> bool:
    """Whether everything `user` holds is within `actor`'s authority: their
    role (role_within_authority), each of their groups
    (group_within_authority), their own grants and each of their temporary
    grants that hasn't expired. Without this, a delegated admin could reset
    the password of, and so take over, someone who holds more than they do
    through a group or a grant of their own.

    An actor is always within their own authority: changes to their own
    access are refused separately (`OWN_ROLE_REFUSED` for their own role or
    the role they hold, and the group and grant endpoints), and their
    temporary grants, which their authority
    leaves out, must not stop them editing their own account."""
    if actor.role.is_super_admin or actor.id == user.id:
        return True
    return not _user_beyond_authority_reason(session, actor, user)


def _user_beyond_authority_reason(session: Session, actor: User, user: User) -> str | None:
    if not role_within_authority(session, actor, user.role):
        return "role_beyond_authority"
    group_ids = session.exec(
        select(UserGroupMember.group_id).where(UserGroupMember.user_id == user.id)
    ).all()
    for group_id in sorted(group_ids):
        group = session.get(UserGroup, group_id)
        if group is not None and not group_within_authority(session, actor, group):
            return "user_beyond_authority"
    if not _principal_within_authority(session, actor, Principal(PRINCIPAL_USER, user.id)):
        return "user_beyond_authority"
    for grant in _active_temporary_grants(session, TemporaryGrant.user_id == user.id):
        if not _principal_within_authority(session, actor, temporary_principal(grant)):
            return "user_beyond_authority"
    return None


def _active_temporary_grants(session: Session, held_by) -> list[TemporaryGrant]:
    return list(
        session.exec(
            select(TemporaryGrant)
            .where(held_by, TemporaryGrant.expires_at > utcnow())
            .order_by(TemporaryGrant.id)
        ).all()
    )


def require_user_within_authority(session: Session, actor: User, user: User) -> None:
    """Refuses (403, neutral) acting on `user` unless `user_within_authority`;
    audited with the reason `role_beyond_authority` when it is their role,
    `user_beyond_authority` when it is a group or a grant of theirs. The
    actor themselves is exempt (see `user_within_authority`)."""
    if actor.role.is_super_admin or actor.id == user.id:
        return
    reason = _user_beyond_authority_reason(session, actor, user)
    if reason is not None:
        raise forbidden(ROLE_BEYOND_AUTHORITY, reason=reason, user=actor)


def is_last_active_super_admin(session: Session, user: User) -> bool:
    """Whether `user` is a super admin and no other active user is one."""
    if not user.role.is_super_admin:
        return False
    other = session.exec(
        select(User.id)
        .join(Role, User.role_id == Role.id)
        .where(Role.is_super_admin.is_(True), User.active.is_(True), User.id != user.id)
    ).first()
    return other is None


ROLE_NOT_FOUND = "Role not found"


def require_role_within_authority(session: Session, actor: User, role: Role) -> None:
    """A role beyond the actor's authority answers like one that doesn't
    exist (404 `Role not found`, audited as `role_beyond_authority`), on
    every route that names it, so its existence can't be found out: its
    grants name customers, folders and sources the actor can't see."""
    if not role_within_authority(session, actor, role):
        raise concealed(ROLE_NOT_FOUND, reason="role_beyond_authority", user=actor)


def require_changed_role_within_authority(session: Session, actor: User, role: Role) -> None:
    """Check a role after a change to its grants, before that change is
    committed: the whole role, as it now stands, must still be within the
    actor's authority. Removing or narrowing one grant can widen what
    another grant reaches (a narrower grant of the role is what keeps the
    actor's own narrower grant from bounding a broader one above it), so
    checking only the grant being changed isn't enough. On refusal the
    change is rolled back."""
    session.flush()
    if not role_within_authority(session, actor, role):
        session.rollback()
        raise forbidden(ROLE_BEYOND_AUTHORITY, reason="role_beyond_authority", user=actor)


def require_grant_within_authority(
    session: Session,
    actor: User,
    *,
    scope_type: ScopeType,
    scope_id: int,
    capabilities: list[Capability],
    role_id: int | None = None,
) -> None:
    if not grant_within_authority(
        session,
        actor,
        scope_type=scope_type,
        scope_id=scope_id,
        capabilities=capabilities,
        role_id=role_id,
    ):
        raise forbidden(ROLE_BEYOND_AUTHORITY, reason="grant_beyond_authority", user=actor)


OWN_ROLE_REFUSED = "You can't change your own role or the role you hold."


def require_not_own_role(actor: User, role: Role) -> None:
    """Only a super admin changes the role they hold: anyone else editing
    it would widen their own access."""
    if not actor.role.is_super_admin and role.id == actor.role_id:
        raise forbidden(OWN_ROLE_REFUSED, reason="own_role", user=actor)


def require_capabilities_within_authority(
    actor: User, global_capabilities: list[GlobalCapability]
) -> None:
    if actor.role.is_super_admin:
        return
    if not set(global_capabilities) <= set(actor.role.global_capabilities):
        raise forbidden(
            "Not permitted: you can only grant global capabilities you hold yourself",
            reason="global_capability_beyond_authority",
            user=actor,
        )


def record_role_created(session: Session, *, actor_user_id: int | None, role: Role) -> None:
    record_audit_event(
        session,
        user_id=actor_user_id,
        action="role.create",
        target_type="role",
        target_id=role.id,
        metadata={"name": role.name},
    )


def record_role_grant_created(
    session: Session, *, actor_user_id: int | None, grant: RoleGrant
) -> None:
    record_audit_event(
        session,
        user_id=actor_user_id,
        action="role_grant.create",
        target_type="role_grant",
        target_id=grant.id,
        metadata={
            "role_id": grant.role_id,
            "scope_type": grant.scope_type,
            "scope_id": grant.scope_id,
        },
    )


def create_role(
    session: Session,
    *,
    actor_user_id: int | None,
    name: str,
    is_builtin: bool = False,
    is_super_admin: bool = False,
    global_capabilities: list[GlobalCapability] | None = None,
    commit: bool = True,
    audit: bool = True,
) -> Role:
    """With ``audit=False`` the caller records the event itself, with
    ``record_role_created``, once it has checked the change it is part of:
    a refused change then leaves no audit row and no log line behind."""
    role = Role(
        name=name,
        is_builtin=is_builtin,
        is_super_admin=is_super_admin,
        global_capabilities=global_capabilities or [],
    )
    session.add(role)
    session.flush()

    if audit:
        record_role_created(session, actor_user_id=actor_user_id, role=role)
    if commit:
        session.commit()
        session.refresh(role)
    return role


def create_role_grant(
    session: Session,
    *,
    actor_user_id: int | None,
    role_id: int,
    scope_type: ScopeType,
    scope_id: int,
    capabilities: list[Capability],
    commit: bool = True,
    audit: bool = True,
) -> RoleGrant:
    """``audit=False`` as in ``create_role``, with ``record_role_grant_created``."""
    grant = RoleGrant(
        role_id=role_id,
        scope_type=scope_type,
        scope_id=scope_id,
        capabilities=capabilities,
    )
    session.add(grant)
    session.flush()

    if audit:
        record_role_grant_created(session, actor_user_id=actor_user_id, grant=grant)
    if commit:
        session.commit()
        session.refresh(grant)
    return grant
