"""Access as the union of a user's principals (#246, #247): their role, each
of their groups, their own grants and each temporary grant not expired
(app/auth/rbac.py, `resolve_user_access`). Each principal is resolved with
the usual rule (its most specific grant decides for it alone); none takes
away what another gives; a system source stays super admin only; delegated
authority counts groups and own grants but never the actor's temporary
grants."""

import re
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.api.auth import get_current_active_user
from app.api.customers import router as customers_router
from app.api.sources import router as sources_router
from app.api.users import router as users_router
from app.auth import rbac
from app.auth.models import (
    AuditLog,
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
    PermissionDenied,
    Principal,
    UserPrincipals,
    build_folder_visibility_context,
    delete_scope_grants,
    folder_path_boundary,
    grant_within_authority,
    group_within_authority,
    holds_capability_at,
    move_keeps_access_within,
    org_reach,
    require_user_within_authority,
    resolve_access,
    resolve_source_access,
    resolve_user_access,
    user_within_authority,
    visible_source_ids,
)
from app.db import get_session
from app.models import Customer, Folder, Protocol, Source
from app.timeutils import utcnow
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import event
from sqlmodel import select

VIEW = [Capability.view]
DOWNLOAD = [Capability.download]
VIEW_DOWNLOAD = [Capability.view, Capability.download]
MANAGE = [Capability.view, Capability.manage_source]


def _add(session, row):
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _source(session, name, *, customer=None, folder=None, is_system=False):
    return _add(
        session,
        Source(
            name=name,
            customer_id=customer.id if customer else None,
            folder_id=folder.id if folder else None,
            protocol=Protocol.local if is_system else Protocol.ssh,
            host="host.example.com",
            base_path="/var/log",
            is_system=is_system,
        ),
    )


def _role(session, grants=(), *, global_capabilities=None, is_super_admin=False):
    role = _add(
        session,
        Role(
            name=f"role-{uuid.uuid4().hex}",
            is_super_admin=is_super_admin,
            global_capabilities=global_capabilities or [],
        ),
    )
    for scope_type, scope, capabilities in grants:
        session.add(
            RoleGrant(
                role_id=role.id,
                scope_type=scope_type,
                scope_id=scope.id,
                capabilities=capabilities,
            )
        )
    session.commit()
    return role


def _user(session, role=None, **fields):
    role = role or _role(session)
    return _add(
        session, User(username=f"user-{uuid.uuid4().hex}@example.com", role_id=role.id, **fields)
    )


def _group(session, grants=(), members=()):
    group = _add(session, UserGroup(name=f"group-{uuid.uuid4().hex}"))
    for scope_type, scope, capabilities in grants:
        session.add(
            GroupGrant(
                group_id=group.id,
                scope_type=scope_type,
                scope_id=scope.id,
                capabilities=capabilities,
            )
        )
    for user in members:
        session.add(UserGroupMember(group_id=group.id, user_id=user.id))
    session.commit()
    return group


def _own_grant(session, user, scope_type, scope, capabilities):
    return _add(
        session,
        UserGrant(
            user_id=user.id, scope_type=scope_type, scope_id=scope.id, capabilities=capabilities
        ),
    )


def _temporary(session, scope_type, scope, capabilities, *, user=None, group=None, hours=4.0):
    return _add(
        session,
        TemporaryGrant(
            user_id=user.id if user else None,
            group_id=group.id if group else None,
            scope_type=scope_type,
            scope_id=scope.id,
            capabilities=capabilities,
            expires_at=utcnow() + timedelta(hours=hours),
            reason="INC-1234",
        ),
    )


def _caps(session, user, source):
    return set(resolve_source_access(session, user, source).capabilities)


@pytest.fixture()
def org(session):
    """Customer Acme with folders top > mid > leaf and a source in each, a
    source at its root, customer Beta with one source, and the system
    source."""
    o = SimpleNamespace()
    o.acme = _add(session, Customer(name="Acme"))
    o.beta = _add(session, Customer(name="Beta"))
    o.top = _add(session, Folder(name="top", customer_id=o.acme.id))
    o.mid = _add(session, Folder(name="mid", customer_id=o.acme.id, parent_folder_id=o.top.id))
    o.leaf = _add(session, Folder(name="leaf", customer_id=o.acme.id, parent_folder_id=o.mid.id))
    o.other = _add(session, Folder(name="other", customer_id=o.acme.id))
    o.s_root = _source(session, "acme-root", customer=o.acme)
    o.s_top = _source(session, "acme-top", customer=o.acme, folder=o.top)
    o.s_mid = _source(session, "acme-mid", customer=o.acme, folder=o.mid)
    o.s_leaf = _source(session, "acme-leaf", customer=o.acme, folder=o.leaf)
    o.s_other = _source(session, "acme-other", customer=o.acme, folder=o.other)
    o.s_beta = _source(session, "beta", customer=o.beta)
    o.s_system = _source(session, "PerchTail logs", is_system=True)
    return o


# --- each principal alone ----------------------------------------------------


def test_the_role_alone_gives_what_it_did(session, org):
    user = _user(session, _role(session, [(ScopeType.customer, org.acme, VIEW)]))
    assert _caps(session, user, org.s_leaf) == {Capability.view}
    assert _caps(session, user, org.s_beta) == set()
    (via,) = resolve_source_access(session, user, org.s_leaf).via
    assert (via.principal_type, via.scope_type, via.scope_id) == (
        PRINCIPAL_ROLE,
        "customer",
        org.acme.id,
    )
    assert via.capabilities == {Capability.view}


def test_a_group_alone_gives_its_grants(session, org):
    user = _user(session)
    group = _group(session, [(ScopeType.folder, org.mid, VIEW_DOWNLOAD)], members=[user])
    assert _caps(session, user, org.s_leaf) == {Capability.view, Capability.download}
    assert _caps(session, user, org.s_top) == set()
    (via,) = resolve_source_access(session, user, org.s_leaf).via
    assert (via.principal_type, via.principal_id, via.scope_type, via.scope_id) == (
        PRINCIPAL_GROUP,
        group.id,
        "folder",
        org.mid.id,
    )


def test_a_group_gives_nothing_to_who_isnt_in_it(session, org):
    member, outsider = _user(session), _user(session)
    _group(session, [(ScopeType.customer, org.acme, VIEW)], members=[member])
    assert _caps(session, member, org.s_root) == {Capability.view}
    assert _caps(session, outsider, org.s_root) == set()


def test_an_own_grant_alone_gives_its_capabilities(session, org):
    user = _user(session)
    _own_grant(session, user, ScopeType.source, org.s_mid, DOWNLOAD)
    assert _caps(session, user, org.s_mid) == {Capability.download}
    assert _caps(session, user, org.s_leaf) == set()
    (via,) = resolve_source_access(session, user, org.s_mid).via
    assert (via.principal_type, via.principal_id) == (PRINCIPAL_USER, user.id)


def test_a_temporary_grant_alone_gives_its_capabilities_until_it_expires(session, org):
    user = _user(session)
    grant = _temporary(session, ScopeType.customer, org.acme, VIEW, user=user)
    assert _caps(session, user, org.s_leaf) == {Capability.view}
    (via,) = resolve_source_access(session, user, org.s_leaf).via
    assert (via.principal_type, via.principal_id) == (PRINCIPAL_TEMPORARY, grant.id)
    assert via.expires_at == grant.expires_at


def test_a_temporary_grant_of_a_group_reaches_its_members(session, org):
    member = _user(session)
    group = _group(session, members=[member])
    _temporary(session, ScopeType.source, org.s_beta, VIEW, group=group)
    assert _caps(session, member, org.s_beta) == {Capability.view}


# --- the union ---------------------------------------------------------------


def test_role_and_group_give_the_union(session, org):
    user = _user(session, _role(session, [(ScopeType.customer, org.acme, VIEW)]))
    _group(session, [(ScopeType.customer, org.acme, DOWNLOAD)], members=[user])
    assert _caps(session, user, org.s_leaf) == {Capability.view, Capability.download}
    vias = resolve_source_access(session, user, org.s_leaf).via
    assert {(v.principal_type, frozenset(v.capabilities)) for v in vias} == {
        (PRINCIPAL_ROLE, frozenset(VIEW)),
        (PRINCIPAL_GROUP, frozenset(DOWNLOAD)),
    }


def test_a_narrower_role_grant_only_narrows_the_role(session, org):
    """The role's empty grant on mid takes away what its customer grant
    gives, for the role; the group's customer grant still gives view."""
    role = _role(
        session,
        [(ScopeType.customer, org.acme, VIEW_DOWNLOAD), (ScopeType.folder, org.mid, [])],
    )
    user = _user(session, role)
    assert _caps(session, user, org.s_leaf) == set()
    _group(session, [(ScopeType.customer, org.acme, VIEW)], members=[user])
    assert _caps(session, user, org.s_leaf) == {Capability.view}
    assert _caps(session, user, org.s_top) == {Capability.view, Capability.download}


def test_two_groups_give_the_union(session, org):
    user = _user(session)
    _group(session, [(ScopeType.source, org.s_top, VIEW)], members=[user])
    _group(session, [(ScopeType.folder, org.top, DOWNLOAD)], members=[user])
    assert _caps(session, user, org.s_top) == {Capability.view, Capability.download}
    assert _caps(session, user, org.s_mid) == {Capability.download}


def test_an_expired_temporary_grant_gives_nothing_before_any_sweep(session, org):
    user = _user(session)
    _temporary(session, ScopeType.customer, org.acme, VIEW_DOWNLOAD, user=user, hours=-1)
    group = _group(session, members=[user])
    _temporary(session, ScopeType.customer, org.beta, VIEW, group=group, hours=-0.01)
    assert session.exec(select(TemporaryGrant)).all()  # still there: no job ran
    assert _caps(session, user, org.s_leaf) == set()
    assert _caps(session, user, org.s_beta) == set()
    assert org_reach(session, user).customer_ids == frozenset()


def test_a_temporary_grant_expiring_between_two_requests(session, org, monkeypatch):
    user = _user(session)
    _temporary(session, ScopeType.source, org.s_mid, VIEW, user=user, hours=1)
    app = FastAPI()
    app.include_router(sources_router)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_active_user] = lambda: user
    client = TestClient(app)

    assert client.get(f"/sources/{org.s_mid.id}").status_code == 200
    later = utcnow() + timedelta(hours=1, seconds=1)
    monkeypatch.setattr(rbac, "utcnow", lambda: later)
    assert client.get(f"/sources/{org.s_mid.id}").status_code == 404
    assert client.get("/sources").json() == []


def test_a_kept_lookup_drops_a_temporary_grant_the_moment_it_expires(session, org, monkeypatch):
    """Within a session that stays open (no write, younger than the lookup's
    maximum age), an expired temporary grant still stops giving access."""
    user = _user(session)
    grant = _temporary(session, ScopeType.source, org.s_mid, VIEW, user=user, hours=1)
    start = utcnow()
    monkeypatch.setattr(rbac, "utcnow", lambda: start)
    assert _caps(session, user, org.s_mid) == {Capability.view}
    just_after = grant.expires_at + timedelta(milliseconds=1)
    monkeypatch.setattr(rbac, "utcnow", lambda: just_after)
    monkeypatch.setattr(rbac, "LOOKUP_MAX_AGE", timedelta(hours=2))
    assert _caps(session, user, org.s_mid) == set()


def test_no_group_own_or_temporary_grant_reaches_the_system_source(session, org):
    user = _user(session)
    _group(session, [(ScopeType.source, org.s_system, VIEW)], members=[user])
    _own_grant(session, user, ScopeType.source, org.s_system, VIEW)
    _temporary(session, ScopeType.source, org.s_system, VIEW, user=user)
    assert _caps(session, user, org.s_system) == set()
    assert org.s_system.id not in visible_source_ids(session, user)


def test_a_super_admin_holds_everything(session, org):
    user = _user(session, _role(session, is_super_admin=True))
    assert _caps(session, user, org.s_system) == set(Capability)
    assert _caps(session, user, org.s_leaf) == set(Capability)
    assert visible_source_ids(session, user) is None


# --- property: the union never gives more than its principals ---------------


class _FakeLookup:
    def __init__(self, grants, parents):
        self.grants = grants
        self.parents = parents

    def find_grant(self, principal, scope_type, scope_id):
        return self.grants.get((principal.principal_type, principal.principal_id)).get(
            (str(scope_type), scope_id)
        )

    def folder_parent(self, folder_id):
        return self.parents.get(folder_id)


_FOLDERS = [1, 2, 3]  # 1 > 2 > 3
_PARENTS = {1: None, 2: 1, 3: 2}
_SCOPES = [("customer", 1)] + [("folder", f) for f in _FOLDERS] + [("source", s) for s in (1, 2)]
_SOURCES = {1: 3, 2: None}  # source id -> folder id
_PRINCIPALS = [
    Principal(PRINCIPAL_ROLE, 1),
    Principal(PRINCIPAL_GROUP, 1),
    Principal(PRINCIPAL_GROUP, 2),
    Principal(PRINCIPAL_USER, 1),
    Principal(PRINCIPAL_TEMPORARY, 1),
]

_capability_sets = st.sets(st.sampled_from(list(Capability)), max_size=3)
_grant_maps = st.dictionaries(
    st.sampled_from(_SCOPES), _capability_sets.map(sorted), max_size=4
).map(
    lambda grants: {
        scope: SimpleNamespace(scope_type=scope[0], scope_id=scope[1], capabilities=caps)
        for scope, caps in grants.items()
    }
)


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(_grant_maps, min_size=len(_PRINCIPALS), max_size=len(_PRINCIPALS)))
def test_the_union_is_exactly_what_each_principal_gives(principal_grants):
    grants = {
        (p.principal_type, p.principal_id): held
        for p, held in zip(_PRINCIPALS, principal_grants, strict=True)
    }
    lookup = _FakeLookup(grants, _PARENTS)
    principals = UserPrincipals(
        role=_PRINCIPALS[0],
        groups=tuple(_PRINCIPALS[1:3]),
        user=_PRINCIPALS[3],
        temporary=(_PRINCIPALS[4],),
    )
    places = [dict(source_id=s, folder_id=f, customer_id=1) for s, f in _SOURCES.items()]
    places += [dict(folder_id=f, customer_id=1) for f in _FOLDERS]
    places.append(dict(folder_id=None, customer_id=1))
    for place in places:
        effective = resolve_user_access(lookup, principals, **place)
        each = [resolve_access(lookup, p, **place).capabilities for p in _PRINCIPALS]
        assert effective.capabilities == frozenset().union(*each)
        # Every capability comes from a principal of the user, as `via` says.
        for via in effective.via:
            assert Principal(via.principal_type, via.principal_id) in _PRINCIPALS
            assert via.capabilities <= effective.capabilities
        assert frozenset().union(*(v.capabilities for v in effective.via)) == (
            effective.capabilities
        )
        # Without the temporary grant, never more.
        assert resolve_user_access(lookup, principals, temporary=False, **place).capabilities <= (
            effective.capabilities
        )
        # A system source is never reached.
        if "source_id" in place:
            assert not resolve_user_access(lookup, principals, is_system=True, **place).capabilities


# --- reach, folder path, moves, customers ------------------------------------


def test_org_reach_counts_a_group_grant_on_a_folder(session, org):
    user = _user(session)
    _group(session, [(ScopeType.folder, org.mid, VIEW)], members=[user])
    reach = org_reach(session, user)
    assert reach.customer_ids == {org.acme.id}
    assert reach.folder_ids == {org.mid.id, org.leaf.id}


def test_org_reach_counts_own_and_temporary_grants(session, org):
    user = _user(session)
    _own_grant(session, user, ScopeType.source, org.s_leaf, VIEW)
    _temporary(session, ScopeType.customer, org.beta, VIEW, user=user)
    reach = org_reach(session, user)
    assert reach.customer_ids == {org.acme.id, org.beta.id}
    assert reach.folder_ids == {org.top.id, org.mid.id, org.leaf.id}


def test_folder_path_boundary_takes_the_broadest_scope_of_any_principal(session, org):
    user = _user(session, _role(session, [(ScopeType.folder, org.mid, VIEW)]))
    ctx = build_folder_visibility_context(session, user)
    assert folder_path_boundary(ctx, org.s_leaf) == org.mid.id

    _group(session, [(ScopeType.customer, org.acme, DOWNLOAD)], members=[user])
    ctx = build_folder_visibility_context(session, user)
    assert folder_path_boundary(ctx, org.s_leaf) is None


def test_folder_path_boundary_with_a_source_grant_and_a_folder_grant(session, org):
    user = _user(session)
    _own_grant(session, user, ScopeType.source, org.s_leaf, VIEW)
    ctx = build_folder_visibility_context(session, user)
    assert folder_path_boundary(ctx, org.s_leaf) == org.leaf.id
    _group(session, [(ScopeType.folder, org.top, DOWNLOAD)], members=[user])
    ctx = build_folder_visibility_context(session, user)
    assert folder_path_boundary(ctx, org.s_leaf) == org.top.id


def test_folder_path_boundary_ignores_a_grant_that_gives_nothing(session, org):
    user = _user(session, _role(session, [(ScopeType.customer, org.acme, [])]))
    _group(session, [(ScopeType.folder, org.mid, VIEW)], members=[user])
    ctx = build_folder_visibility_context(session, user)
    assert folder_path_boundary(ctx, org.s_leaf) == org.mid.id


def _mover(session, org, *grants):
    return _user(session, _role(session, [(ScopeType.customer, org.acme, MANAGE), *grants]))


def test_moving_a_source_with_a_group_grant_on_it_keeps_that_grant(session, org):
    user = _mover(session, org)
    _group(session, [(ScopeType.source, org.s_mid, VIEW_DOWNLOAD)], members=[user])
    assert move_keeps_access_within(
        session,
        user,
        scope_type=ScopeType.source,
        scope_id=org.s_mid.id,
        from_folder_id=org.mid.id,
        from_customer_id=org.acme.id,
        to_folder_id=org.other.id,
        to_customer_id=org.acme.id,
    )


def test_moving_a_source_where_a_group_gives_more_is_refused(session, org):
    user = _mover(session, org)
    _group(session, [(ScopeType.folder, org.other, DOWNLOAD)], members=[user])
    kwargs = dict(
        scope_type=ScopeType.source,
        scope_id=org.s_mid.id,
        from_customer_id=org.acme.id,
        to_customer_id=org.acme.id,
    )
    assert not move_keeps_access_within(
        session, user, from_folder_id=org.mid.id, to_folder_id=org.other.id, **kwargs
    )
    # The other way round only takes download away.
    assert move_keeps_access_within(
        session, user, from_folder_id=org.other.id, to_folder_id=org.mid.id, **kwargs
    )


def test_moving_a_folder_with_a_group_grant_on_it_keeps_that_grant(session, org):
    user = _mover(session, org)
    _group(session, [(ScopeType.folder, org.leaf, VIEW_DOWNLOAD)], members=[user])
    assert move_keeps_access_within(
        session,
        user,
        scope_type=ScopeType.folder,
        scope_id=org.leaf.id,
        from_folder_id=org.mid.id,
        from_customer_id=org.acme.id,
        to_folder_id=org.other.id,
        to_customer_id=org.acme.id,
    )


def test_moving_a_folder_under_one_a_group_gives_more_in_is_refused(session, org):
    user = _mover(session, org)
    _group(session, [(ScopeType.folder, org.other, DOWNLOAD)], members=[user])
    assert not move_keeps_access_within(
        session,
        user,
        scope_type=ScopeType.folder,
        scope_id=org.leaf.id,
        from_folder_id=org.mid.id,
        from_customer_id=org.acme.id,
        to_folder_id=org.other.id,
        to_customer_id=org.acme.id,
    )


def test_moving_to_where_another_principal_gives_manage_source_is_allowed(session, org):
    """The role gives view, download and manage_source on one folder, a
    group view and manage_source on another: moving a source or a folder
    from the first to the second only takes download away."""
    sub = _add(session, Folder(name="sub", customer_id=org.acme.id, parent_folder_id=org.other.id))
    user = _user(
        session,
        _role(session, [(ScopeType.folder, org.other, [*VIEW_DOWNLOAD, Capability.manage_source])]),
    )
    _group(session, [(ScopeType.folder, org.top, MANAGE)], members=[user])
    assert holds_capability_at(
        session,
        user,
        folder_id=org.top.id,
        customer_id=org.acme.id,
        capability=Capability.manage_source,
    )
    assert move_keeps_access_within(
        session,
        user,
        scope_type=ScopeType.source,
        scope_id=org.s_other.id,
        from_folder_id=org.other.id,
        from_customer_id=org.acme.id,
        to_folder_id=org.top.id,
        to_customer_id=org.acme.id,
    )
    assert move_keeps_access_within(
        session,
        user,
        scope_type=ScopeType.folder,
        scope_id=sub.id,
        from_folder_id=org.other.id,
        from_customer_id=org.acme.id,
        to_folder_id=org.top.id,
        to_customer_id=org.acme.id,
    )


def test_principals_swapping_what_they_give_is_refused(session, org):
    """Role gives view at mid and download at other; a group the other way
    round. The union on the moved folder is the same on both sides, but the
    source below it, where the group has its own grant, would gain
    download."""
    user = _user(
        session,
        _role(
            session,
            [
                (ScopeType.customer, org.acme, MANAGE),
                (ScopeType.folder, org.mid, VIEW),
                (ScopeType.folder, org.other, DOWNLOAD),
            ],
        ),
    )
    group = _group(
        session,
        [(ScopeType.folder, org.mid, DOWNLOAD), (ScopeType.folder, org.other, VIEW)],
        members=[user],
    )
    assert holds_capability_at(
        session, user, folder_id=org.mid.id, customer_id=org.acme.id, capability=Capability.view
    )
    kwargs = dict(
        scope_type=ScopeType.folder,
        scope_id=org.leaf.id,
        from_folder_id=org.mid.id,
        from_customer_id=org.acme.id,
        to_folder_id=org.other.id,
        to_customer_id=org.acme.id,
    )
    # With nothing granted below the folder, everything below it holds what
    # the folder holds, the same on both sides.
    assert move_keeps_access_within(session, user, **kwargs)

    _add(
        session,
        GroupGrant(
            group_id=group.id,
            scope_type=ScopeType.source,
            scope_id=org.s_leaf.id,
            capabilities=VIEW,
        ),
    )
    assert _caps(session, user, org.s_leaf) == {Capability.view}
    assert not move_keeps_access_within(session, user, **kwargs)


def test_a_folder_granted_below_the_moved_one_is_checked_too(session, org):
    """As above with the user's own grants swapping with the role, and one
    of them on a folder below the moved one."""
    user = _user(
        session,
        _role(
            session,
            [
                (ScopeType.customer, org.acme, MANAGE),
                (ScopeType.folder, org.top, VIEW),
                (ScopeType.folder, org.other, DOWNLOAD),
            ],
        ),
    )
    _own_grant(session, user, ScopeType.folder, org.top, DOWNLOAD)
    _own_grant(session, user, ScopeType.folder, org.other, VIEW)
    kwargs = dict(
        scope_type=ScopeType.folder,
        scope_id=org.mid.id,
        from_folder_id=org.top.id,
        from_customer_id=org.acme.id,
        to_folder_id=org.other.id,
        to_customer_id=org.acme.id,
    )
    assert move_keeps_access_within(session, user, **kwargs)
    _own_grant(session, user, ScopeType.folder, org.leaf, VIEW)
    assert not move_keeps_access_within(session, user, **kwargs)


def _customers_client(session, user):
    app = FastAPI()
    app.include_router(customers_router)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_active_user] = lambda: user
    return TestClient(app)


def test_renaming_a_customer_with_manage_source_from_a_group(session, org):
    role = _role(
        session,
        [(ScopeType.customer, org.acme, VIEW)],
        global_capabilities=[GlobalCapability.create_source],
    )
    user = _user(session, role)
    client = _customers_client(session, user)
    assert client.patch(f"/customers/{org.acme.id}", json={"name": "Acme 2"}).status_code == 403

    _group(session, [(ScopeType.customer, org.acme, MANAGE)], members=[user])
    response = client.patch(f"/customers/{org.acme.id}", json={"name": "Acme 2"})
    assert response.status_code == 200, response.text


def test_a_group_grant_on_a_folder_doesnt_manage_the_customer(session, org):
    role = _role(session, global_capabilities=[GlobalCapability.create_source])
    user = _user(session, role)
    _group(session, [(ScopeType.folder, org.top, MANAGE)], members=[user])
    response = _customers_client(session, user).patch(
        f"/customers/{org.acme.id}", json={"name": "Acme 2"}
    )
    assert response.status_code == 403


# --- deleting a scope --------------------------------------------------------


@pytest.mark.parametrize("scope_name", ["customer", "folder", "source"])
def test_deleting_a_scope_deletes_every_kind_of_grant_on_it(session, org, scope_name):
    scope_type, scope = {
        "customer": (ScopeType.customer, org.beta),
        "folder": (ScopeType.folder, org.other),
        "source": (ScopeType.source, org.s_beta),
    }[scope_name]
    actor = _user(session, _role(session, is_super_admin=True))
    user = _user(session, _role(session, [(scope_type, scope, VIEW)]))
    group = _group(session, [(scope_type, scope, VIEW)], members=[user])
    _own_grant(session, user, scope_type, scope, VIEW)
    active = _temporary(session, scope_type, scope, VIEW, group=group)
    expired = _temporary(session, scope_type, scope, VIEW, user=user, hours=-1)
    kept = _temporary(session, ScopeType.source, org.s_root, VIEW, user=user)

    delete_scope_grants(session, scope_type, scope.id, actor_user_id=actor.id)
    session.commit()

    for model in (RoleGrant, GroupGrant, UserGrant, TemporaryGrant):
        rows = session.exec(
            select(model).where(model.scope_type == scope_type, model.scope_id == scope.id)
        ).all()
        assert rows == [], model
    assert session.get(TemporaryGrant, kept.id) is not None
    revoked = session.exec(select(AuditLog).where(AuditLog.action == "access.revoked")).all()
    assert [(row.user_id, row.target_id) for row in revoked] == [(actor.id, active.id)]
    assert revoked[0].event_metadata["reason"] == "scope_deleted"
    assert revoked[0].event_metadata["principal_type"] == "group"
    assert revoked[0].event_metadata["principal_id"] == group.id
    assert expired.id not in {row.target_id for row in revoked}


# --- delegated authority -----------------------------------------------------


def _admin(session, org, *grants, caps=(GlobalCapability.manage_roles,)):
    return _user(session, _role(session, list(grants), global_capabilities=list(caps)))


def test_a_delegated_admin_gives_no_more_than_their_effective_access(session, org):
    admin = _admin(session, org, (ScopeType.customer, org.acme, VIEW))
    kwargs = dict(scope_type=ScopeType.customer, scope_id=org.acme.id)
    assert grant_within_authority(session, admin, capabilities=VIEW, **kwargs)
    assert not grant_within_authority(session, admin, capabilities=VIEW_DOWNLOAD, **kwargs)

    # Their group counts toward what they hold.
    _group(session, [(ScopeType.customer, org.acme, DOWNLOAD)], members=[admin])
    assert grant_within_authority(session, admin, capabilities=VIEW_DOWNLOAD, **kwargs)


def test_a_delegated_admins_temporary_grant_doesnt_count(session, org):
    admin = _admin(session, org, (ScopeType.customer, org.acme, VIEW))
    _temporary(session, ScopeType.customer, org.acme, DOWNLOAD, user=admin)
    assert _caps(session, admin, org.s_root) == {Capability.view, Capability.download}
    assert not grant_within_authority(
        session,
        admin,
        scope_type=ScopeType.customer,
        scope_id=org.acme.id,
        capabilities=VIEW_DOWNLOAD,
    )


def test_a_narrower_scope_the_admin_holds_less_in_bounds_a_broader_grant(session, org):
    """The admin holds view+download on Acme but only view on mid (their
    role's narrower grant), and no group gives more there: giving
    view+download on Acme would reach mid beyond them. A group of theirs
    giving download on mid lifts that."""
    admin = _admin(
        session,
        org,
        (ScopeType.customer, org.acme, VIEW_DOWNLOAD),
        (ScopeType.folder, org.mid, VIEW),
    )
    kwargs = dict(scope_type=ScopeType.customer, scope_id=org.acme.id, capabilities=VIEW_DOWNLOAD)
    assert not grant_within_authority(session, admin, **kwargs)
    _group(session, [(ScopeType.folder, org.mid, DOWNLOAD)], members=[admin])
    assert grant_within_authority(session, admin, **kwargs)


def test_a_group_beyond_the_admins_authority(session, org):
    admin = _admin(session, org, (ScopeType.customer, org.acme, VIEW))
    within = _group(session, [(ScopeType.folder, org.mid, VIEW)])
    beyond = _group(session, [(ScopeType.customer, org.beta, VIEW)])
    assert group_within_authority(session, admin, within)
    assert not group_within_authority(session, admin, beyond)
    _temporary(session, ScopeType.source, org.s_beta, VIEW, group=within)
    assert not group_within_authority(session, admin, within)


def test_user_within_authority_counts_groups_own_and_temporary_grants(session, org):
    admin = _admin(
        session, org, (ScopeType.customer, org.acme, VIEW), caps=(GlobalCapability.manage_users,)
    )
    target = _user(session, _role(session, [(ScopeType.customer, org.acme, VIEW)]))
    assert user_within_authority(session, admin, target)

    grant = _own_grant(session, target, ScopeType.source, org.s_beta, VIEW)
    assert not user_within_authority(session, admin, target)
    session.delete(grant)
    session.commit()

    temporary = _temporary(session, ScopeType.customer, org.acme, DOWNLOAD, user=target)
    assert not user_within_authority(session, admin, target)
    temporary.expires_at = utcnow() - timedelta(seconds=1)
    session.add(temporary)
    session.commit()
    assert user_within_authority(session, admin, target)


def test_a_password_reset_is_refused_for_someone_with_more_through_a_group(session, org):
    admin = _admin(
        session, org, (ScopeType.customer, org.acme, VIEW), caps=(GlobalCapability.manage_users,)
    )
    target = _user(session, _role(session, [(ScopeType.customer, org.acme, VIEW)]))
    _group(session, [(ScopeType.customer, org.acme, DOWNLOAD)], members=[target])

    app = FastAPI()
    app.include_router(users_router)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_active_user] = lambda: admin
    response = TestClient(app).post(f"/users/{target.id}/reset-password")
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == rbac.ROLE_BEYOND_AUTHORITY

    with pytest.raises(PermissionDenied) as refused:
        require_user_within_authority(session, admin, target)
    assert refused.value.reason == "user_beyond_authority"


def test_a_delegated_admin_with_a_temporary_grant_edits_their_own_name(session, org):
    """Their temporary grant is beyond their authority (which leaves it
    out), but they are always within their own: changes to their own
    access are refused elsewhere."""
    admin = _admin(
        session, org, (ScopeType.customer, org.acme, VIEW), caps=(GlobalCapability.manage_users,)
    )
    _temporary(session, ScopeType.customer, org.beta, VIEW, user=admin)
    assert user_within_authority(session, admin, admin)
    require_user_within_authority(session, admin, admin)

    app = FastAPI()
    app.include_router(users_router)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_active_user] = lambda: admin
    response = TestClient(app).patch(f"/users/{admin.id}", json={"display_name": "Me"})
    assert response.status_code == 200, response.text
    assert response.json()["display_name"] == "Me"

    # Another account holding what that temporary grant gives is still
    # beyond them.
    other = _user(session, _role(session, [(ScopeType.customer, org.beta, VIEW)]))
    assert not user_within_authority(session, admin, other)


# --- one lookup per request --------------------------------------------------


def _count_queries(session, run):
    engine = session.get_bind()
    count = 0

    def before(*_):
        nonlocal count
        count += 1

    event.listen(engine, "before_cursor_execute", before)
    try:
        run()
    finally:
        event.remove(engine, "before_cursor_execute", before)
    return count


def test_listing_sources_costs_no_more_queries_with_more_groups(session, org):
    user = _user(session, _role(session, [(ScopeType.customer, org.acme, VIEW)]))
    _group(session, [(ScopeType.folder, org.mid, DOWNLOAD)], members=[user])
    app = FastAPI()
    app.include_router(sources_router)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_active_user] = lambda: user
    client = TestClient(app)

    def listing():
        # A new request: nothing loaded, no lookup kept.
        session.rollback()
        response = client.get("/sources")
        assert response.status_code == 200
        return response.json()

    listing()
    few = _count_queries(session, listing)
    for _ in range(10):
        _group(session, [(ScopeType.source, org.s_top, DOWNLOAD)], members=[user])
        _temporary(session, ScopeType.folder, org.top, VIEW, user=user)
    _own_grant(session, user, ScopeType.source, org.s_leaf, VIEW)
    listed = listing()
    many = _count_queries(session, listing)
    assert {s["id"] for s in listed} == {
        org.s_root.id,
        org.s_top.id,
        org.s_mid.id,
        org.s_leaf.id,
        org.s_other.id,
    }
    assert many == few


def test_resolution_reads_role_grants_only_through_rbac():
    """No code outside rbac.py, roles.py and access_report.py reads RoleGrant
    to decide access (audit_labels.py only names rows for the audit log)."""
    app = Path(__file__).resolve().parents[1] / "app"
    allowed = {"auth/rbac.py", "api/roles.py", "access_report.py", "auth/models.py"}
    # Labels for the audit log, and a comment.
    allowed |= {"audit_labels.py", "models.py"}
    readers = {
        path.relative_to(app).as_posix()
        for path in app.rglob("*.py")
        if re.search(r"\bRoleGrant\b", path.read_text(encoding="utf-8"))
    }
    assert readers <= allowed, readers - allowed
