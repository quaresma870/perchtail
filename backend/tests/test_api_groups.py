"""Groups, their members and grants, and a user's own grants through the API
(#246, app/api/groups.py, app/api/users.py): who may change what, within
their own authority, each change audited in its own commit and each refusal
audited as access.denied with nothing else recorded."""

import uuid
from datetime import timedelta

import pytest
from app.api import groups as groups_api
from app.api import users as users_api
from app.api.auth import session_cookie_name
from app.audit import record_audit_event
from app.auth.models import (
    AuditLog,
    GlobalCapability,
    GroupGrant,
    MembershipSource,
    Role,
    RoleGrant,
    ScopeType,
    TemporaryGrant,
    User,
    UserGrant,
    UserGroup,
    UserGroupMember,
)
from app.auth.sessions import create_session
from app.db import get_session
from app.main import app
from app.models import Customer, Folder, Protocol, Source
from app.timeutils import utcnow
from fastapi.testclient import TestClient
from sqlmodel import select

VIEW = ["view"]
VIEW_DOWNLOAD = ["view", "download"]


@pytest.fixture()
def real_app(session):
    app.dependency_overrides[get_session] = lambda: session
    yield
    app.dependency_overrides.pop(get_session, None)


def _add(session, row):
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _user(session, *, super_admin=False, capabilities=(), grants=()) -> User:
    role = _add(
        session,
        Role(
            name=f"role-{uuid.uuid4().hex}",
            is_super_admin=super_admin,
            global_capabilities=list(capabilities),
        ),
    )
    for scope_type, scope_id, caps in grants:
        session.add(
            RoleGrant(role_id=role.id, scope_type=scope_type, scope_id=scope_id, capabilities=caps)
        )
    session.commit()
    return _add(session, User(username=f"user-{uuid.uuid4().hex}", role_id=role.id))


def _client(session, user) -> TestClient:
    _, token = create_session(session, user, user_agent="pytest-agent")
    client = TestClient(app)
    client.cookies.set(session_cookie_name(), token)
    return client


def _gg(group_id, scope_type, scope_id, caps) -> GroupGrant:
    return GroupGrant(
        group_id=group_id, scope_type=scope_type, scope_id=scope_id, capabilities=caps
    )


def _ug(user_id, scope_type, scope_id, caps) -> UserGrant:
    return UserGrant(user_id=user_id, scope_type=scope_type, scope_id=scope_id, capabilities=caps)


def _group(session, *, grants=(), members=(), name=None) -> UserGroup:
    group = _add(session, UserGroup(name=name or f"group-{uuid.uuid4().hex}"))
    for scope_type, scope_id, caps in grants:
        session.add(_gg(group.id, scope_type, scope_id, caps))
    for member in members:
        session.add(UserGroupMember(group_id=group.id, user_id=member.id))
    session.commit()
    return group


def _entries(session, action) -> list[AuditLog]:
    session.expire_all()
    return list(
        session.exec(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()
    )


def _actions(session) -> list[str]:
    session.expire_all()
    return [row.action for row in session.exec(select(AuditLog).order_by(AuditLog.id)).all()]


def _changes(session) -> list[str]:
    """The changes recorded: every action but refusals and sign-in bookkeeping."""
    areas = ("group", "group_grant", "group_member", "user_grant", "access")
    return [
        action
        for action in _actions(session)
        if action.split(".")[0] in areas and action != "access.denied"
    ]


@pytest.fixture()
def org(session):
    a = _add(session, Customer(name=f"Acme-{uuid.uuid4().hex[:6]}"))
    b = _add(session, Customer(name=f"Globex-{uuid.uuid4().hex[:6]}"))
    folder = _add(session, Folder(name="prod", customer_id=a.id))
    source = _add(
        session,
        Source(
            name="app01",
            customer_id=a.id,
            folder_id=folder.id,
            protocol=Protocol.ssh,
            host="app01.example.com",
            base_path="/var/log",
        ),
    )
    system = session.exec(select(Source).where(Source.is_system.is_(True))).first()
    if system is None:
        system = _add(
            session,
            Source(
                name="PerchTail logs",
                protocol=Protocol.local,
                host="localhost",
                base_path="/tmp",
                is_system=True,
            ),
        )
    return {"a": a, "b": b, "folder": folder, "source": source, "system": system}


def _super(session):
    return _user(session, super_admin=True)


def _role_admin(session, org, grants=None):
    """manage_roles, holding view and download on customer A."""
    return _user(
        session,
        capabilities=[GlobalCapability.manage_roles],
        grants=grants if grants is not None else [(ScopeType.customer, org["a"].id, VIEW_DOWNLOAD)],
    )


def _user_admin(session, org, grants=None):
    """manage_users, holding view and download on customer A."""
    return _user(
        session,
        capabilities=[GlobalCapability.manage_users],
        grants=grants if grants is not None else [(ScopeType.customer, org["a"].id, VIEW_DOWNLOAD)],
    )


# --- groups: CRUD -------------------------------------------------------------


def test_a_group_is_created_listed_read_renamed_and_deleted(session, real_app, org):
    admin = _super(session)
    client = _client(session, admin)

    created = client.post("/groups", json={"name": " Tier 2 ", "description": "On call"})
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["name"], body["description"]) == ("Tier 2", "On call")
    assert (body["member_count"], body["grant_count"]) == (0, 0)
    group_id = body["id"]
    [entry] = _entries(session, "group.create")
    assert (entry.user_id, entry.target_type, entry.target_id) == (admin.id, "group", group_id)
    assert entry.event_metadata["name"] == "Tier 2"
    assert entry.event_metadata["target_name"] == "Tier 2"

    assert client.post("/groups", json={"name": "Tier 2"}).status_code == 409
    assert client.post("/groups", json={"name": "   "}).status_code == 422
    assert client.post("/groups", json={"name": "x" * 201}).status_code == 422

    member = _user(session)
    session.add(UserGroupMember(group_id=group_id, user_id=member.id))
    session.add(_gg(group_id, ScopeType.customer, org["a"].id, VIEW))
    session.commit()
    [listed] = [g for g in client.get("/groups").json() if g["id"] == group_id]
    assert (listed["member_count"], listed["grant_count"]) == (1, 1)
    assert client.get(f"/groups/{group_id}").json()["name"] == "Tier 2"

    renamed = client.patch(f"/groups/{group_id}", json={"name": "Tier 3"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Tier 3"
    [update] = _entries(session, "group.update")
    assert update.event_metadata["changed"] == ["name"]
    assert update.event_metadata["name"] == "Tier 3"
    # Nothing changed: nothing recorded.
    assert client.patch(f"/groups/{group_id}", json={"name": "Tier 3"}).status_code == 200
    assert len(_entries(session, "group.update")) == 1
    _group(session, name="Taken")
    assert client.patch(f"/groups/{group_id}", json={"name": "Taken"}).status_code == 409

    assert client.delete(f"/groups/{group_id}").status_code == 204
    [deleted] = _entries(session, "group.delete")
    assert deleted.event_metadata["name"] == "Tier 3"
    assert (deleted.event_metadata["members"], deleted.event_metadata["grants"]) == (1, 1)
    assert deleted.event_metadata["target_name"] == "Tier 3"
    assert client.get(f"/groups/{group_id}").status_code == 404


def test_deleting_a_group_deletes_its_members_grants_and_temporary_grants(session, real_app, org):
    admin = _super(session)
    member = _user(session)
    group = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)], members=[member])
    active = _add(
        session,
        TemporaryGrant(
            group_id=group.id,
            scope_type=ScopeType.source,
            scope_id=org["source"].id,
            capabilities=["download"],
            expires_at=utcnow() + timedelta(hours=2),
            reason="INC-1",
        ),
    )
    _add(
        session,
        TemporaryGrant(
            group_id=group.id,
            scope_type=ScopeType.source,
            scope_id=org["source"].id,
            capabilities=["download"],
            expires_at=utcnow() - timedelta(hours=2),
            reason="INC-0",
        ),
    )
    group_id = group.id

    assert _client(session, admin).delete(f"/groups/{group_id}").status_code == 204
    session.expire_all()
    for model in (UserGroupMember, GroupGrant, TemporaryGrant):
        assert session.exec(select(model).where(model.group_id == group_id)).all() == []
    assert session.get(User, member.id) is not None
    # Only the one still active is recorded as revoked.
    [revoked] = _entries(session, "access.revoked")
    assert revoked.event_metadata["temporary_grant_id"] == active.id
    assert revoked.event_metadata["reason"] == "group_deleted"
    assert (revoked.event_metadata["principal_type"], revoked.event_metadata["principal_id"]) == (
        "group",
        group_id,
    )


def test_duplicating_a_group_copies_its_grants_not_its_members(session, real_app, org):
    admin = _super(session)
    member = _user(session)
    group = _group(
        session,
        name="Support",
        grants=[
            (ScopeType.customer, org["a"].id, VIEW),
            (ScopeType.folder, org["folder"].id, VIEW_DOWNLOAD),
        ],
        members=[member],
    )
    client = _client(session, admin)

    copy = client.post(f"/groups/{group.id}/duplicate", json={})
    assert copy.status_code == 201, copy.text
    body = copy.json()
    assert (body["name"], body["member_count"], body["grant_count"]) == ("Support (copy)", 0, 2)
    copied = session.exec(select(GroupGrant).where(GroupGrant.group_id == body["id"])).all()
    assert sorted((g.scope_type, g.scope_id, g.capabilities) for g in copied) == sorted(
        [
            (ScopeType.customer, org["a"].id, VIEW),
            (ScopeType.folder, org["folder"].id, VIEW_DOWNLOAD),
        ]
    )
    [created] = _entries(session, "group.create")
    assert created.event_metadata["duplicated_from"] == group.id
    assert len(_entries(session, "group_grant.create")) == 2

    assert client.post(f"/groups/{group.id}/duplicate", json={}).status_code == 409
    named = client.post(f"/groups/{group.id}/duplicate", json={"name": "Support EU"})
    assert named.status_code == 201 and named.json()["name"] == "Support EU"


def test_groups_need_manage_roles_and_members_need_manage_users(session, real_app, org):
    users_only = _client(session, _user_admin(session, org))
    roles_only = _client(session, _role_admin(session, org))
    group = _group(session)
    other = _user(session)

    # Either capability reads groups and their members.
    assert users_only.get("/groups").status_code == 200
    assert users_only.get(f"/groups/{group.id}").status_code == 200
    assert roles_only.get(f"/groups/{group.id}/members").status_code == 200
    assert users_only.post("/groups", json={"name": "x"}).status_code == 403
    assert users_only.patch(f"/groups/{group.id}", json={"name": "x"}).status_code == 403
    assert users_only.get(f"/groups/{group.id}/grants").status_code == 403
    assert roles_only.put(f"/groups/{group.id}/members/{other.id}").status_code == 403
    assert roles_only.get(f"/users/{other.id}/grants").status_code == 403
    assert roles_only.get(f"/users/{other.id}/groups").status_code == 403
    reasons = {e.event_metadata["reason"] for e in _entries(session, "access.denied")}
    assert reasons == {
        "missing_global_capability:manage_roles",
        "missing_global_capability:manage_users",
    }
    assert _changes(session) == []


# --- a group's grants -----------------------------------------------------------


def test_a_group_grant_is_created_changed_and_deleted_with_its_audit(session, real_app, org):
    admin = _super(session)
    group = _group(session, name="Tier 2")
    client = _client(session, admin)
    url = f"/groups/{group.id}/grants"

    created = client.post(
        url, json={"scope_type": "folder", "scope_id": org["folder"].id, "capabilities": VIEW}
    )
    assert created.status_code == 201, created.text
    grant_id = created.json()["id"]
    [entry] = _entries(session, "group_grant.create")
    assert (entry.target_type, entry.target_id) == ("group_grant", grant_id)
    meta = entry.event_metadata
    assert (meta["group_id"], meta["scope_type"], meta["scope_id"], meta["capabilities"]) == (
        group.id,
        "folder",
        org["folder"].id,
        ["view"],
    )
    assert (meta["group_name"], meta["scope_name"]) == ("Tier 2", "prod")
    assert (meta["target_name"], meta["target_context"]) == ("folder prod", "Tier 2")
    assert [g["id"] for g in client.get(url).json()] == [grant_id]

    changed = client.patch(f"{url}/{grant_id}", json={"capabilities": ["download", "view"]})
    assert changed.status_code == 200
    assert set(changed.json()["capabilities"]) == {"view", "download"}
    [update] = _entries(session, "group_grant.update")
    assert update.event_metadata["capabilities"] == ["view", "download"]

    assert client.delete(f"{url}/{grant_id}").status_code == 204
    [deleted] = _entries(session, "group_grant.delete")
    assert deleted.event_metadata["target_name"] == "folder prod"
    assert deleted.event_metadata["target_context"] == "Tier 2"
    assert client.get(url).json() == []


def test_a_group_grant_needs_a_capability_an_existing_scope_and_one_per_scope(
    session, real_app, org
):
    client = _client(session, _super(session))
    group = _group(session)
    url = f"/groups/{group.id}/grants"
    body = {"scope_type": "customer", "scope_id": org["a"].id, "capabilities": VIEW}

    assert client.post(url, json={**body, "capabilities": []}).status_code == 422
    assert client.post(url, json={**body, "scope_id": org["b"].id + 999}).status_code == 404
    assert client.post(url, json=body).status_code == 201
    duplicate = client.post(url, json=body)
    assert duplicate.status_code == 409
    other = _group(session)
    [grant] = session.exec(select(GroupGrant).where(GroupGrant.group_id == group.id)).all()
    wrong_group = client.patch(f"/groups/{other.id}/grants/{grant.id}", json={"capabilities": VIEW})
    assert wrong_group.status_code == 404
    empty = client.patch(f"/groups/{group.id}/grants/{grant.id}", json={"capabilities": []})
    assert empty.status_code == 422
    assert len(_entries(session, "group_grant.create")) == 1


def test_a_concurrent_duplicate_group_grant_is_answered_409(session, real_app, org, monkeypatch):
    client = _client(session, _super(session))
    group = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    real = groups_api._find_scope_grant
    calls = []

    def missed_once(*args, **kwargs):
        calls.append(1)
        return None if len(calls) == 1 else real(*args, **kwargs)

    monkeypatch.setattr(groups_api, "_find_scope_grant", missed_once)
    response = client.post(
        f"/groups/{group.id}/grants",
        json={"scope_type": "customer", "scope_id": org["a"].id, "capabilities": VIEW_DOWNLOAD},
    )
    assert response.status_code == 409
    assert _entries(session, "group_grant.create") == []
    [grant] = session.exec(select(GroupGrant).where(GroupGrant.group_id == group.id)).all()
    assert grant.capabilities == VIEW


def test_no_group_or_user_grant_reaches_the_system_source(session, real_app, org):
    admin = _super(session)
    client = _client(session, admin)
    group = _group(session)
    target = _user(session)
    body = {"scope_type": "source", "scope_id": org["system"].id, "capabilities": VIEW}

    assert client.post(f"/groups/{group.id}/grants", json=body).status_code == 404
    assert client.post(f"/users/{target.id}/grants", json=body).status_code == 404
    assert session.exec(select(GroupGrant)).all() == []
    assert session.exec(select(UserGrant)).all() == []
    assert _changes(session) == []


def test_a_scope_outside_the_admins_reach_answers_like_a_missing_one(session, real_app, org):
    actor = _role_admin(session, org)
    client = _client(session, actor)
    group = _group(session)
    url = f"/groups/{group.id}/grants"

    hidden = client.post(
        url, json={"scope_type": "customer", "scope_id": org["b"].id, "capabilities": VIEW}
    )
    missing = client.post(
        url, json={"scope_type": "customer", "scope_id": org["b"].id + 999, "capabilities": VIEW}
    )
    assert (hidden.status_code, hidden.json()) == (missing.status_code, missing.json())
    assert hidden.status_code == 404
    [denied] = _entries(session, "access.denied")
    assert denied.event_metadata["reason"] == "customer_out_of_reach"
    assert (denied.target_type, denied.target_id) == ("group", group.id)
    assert _changes(session) == []


# --- authority over groups -------------------------------------------------------


def test_a_delegated_admin_gives_a_group_no_more_than_they_hold(session, real_app, org):
    actor = _role_admin(session, org, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    client = _client(session, actor)
    group = _group(session)
    url = f"/groups/{group.id}/grants"
    body = {"scope_type": "customer", "scope_id": org["a"].id}

    refused = client.post(url, json={**body, "capabilities": VIEW_DOWNLOAD})
    assert refused.status_code == 403
    assert "download" not in refused.text
    [denied] = _entries(session, "access.denied")
    assert denied.event_metadata["reason"] == "grant_beyond_authority"
    assert client.post(url, json={**body, "capabilities": VIEW}).status_code == 201
    [grant] = session.exec(select(GroupGrant).where(GroupGrant.group_id == group.id)).all()
    widened = client.patch(f"{url}/{grant.id}", json={"capabilities": VIEW_DOWNLOAD})
    assert widened.status_code == 403
    session.expire_all()
    assert session.get(GroupGrant, grant.id).capabilities == VIEW
    assert [a for a in _changes(session)] == ["group_grant.create"]


def test_a_group_beyond_the_admins_authority_is_hidden_and_cant_be_changed(session, real_app, org):
    actor = _role_admin(session, org)
    client = _client(session, actor)
    within = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    beyond = _group(session, grants=[(ScopeType.customer, org["b"].id, VIEW)])
    member = _user(session)

    listed = {g["id"] for g in client.get("/groups").json()}
    assert within.id in listed and beyond.id not in listed
    missing = client.get("/groups/999999").json()
    grant = session.exec(select(GroupGrant).where(GroupGrant.group_id == beyond.id)).first()
    body = {"scope_type": "customer", "scope_id": org["a"].id, "capabilities": VIEW}
    users_admin = _client(session, _user_admin(session, org))
    # The same answer as a group that doesn't exist, on every route.
    for response in (
        client.get(f"/groups/{beyond.id}"),
        client.get(f"/groups/{beyond.id}/grants"),
        client.patch(f"/groups/{beyond.id}", json={"name": "mine"}),
        client.delete(f"/groups/{beyond.id}"),
        client.post(f"/groups/{beyond.id}/duplicate", json={}),
        client.post(f"/groups/{beyond.id}/grants", json=body),
        client.patch(f"/groups/{beyond.id}/grants/{grant.id}", json={"capabilities": VIEW}),
        client.delete(f"/groups/{beyond.id}/grants/{grant.id}"),
        users_admin.put(f"/groups/{beyond.id}/members/{member.id}"),
        users_admin.delete(f"/groups/{beyond.id}/members/{member.id}"),
        users_admin.get(f"/groups/{beyond.id}/members"),
        users_admin.post(f"/groups/{beyond.id}/remove-sso-members"),
    ):
        assert (response.status_code, response.json()) == (404, missing), response.request.url

    reasons = [e.event_metadata["reason"] for e in _entries(session, "access.denied")]
    assert set(reasons) == {"group_beyond_authority"}
    assert len(reasons) == 12
    assert session.get(UserGroup, beyond.id).name == beyond.name
    assert _changes(session) == []


def test_a_users_admin_reads_only_the_groups_within_their_authority(session, real_app, org):
    client = _client(session, _user_admin(session, org))
    within = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    beyond = _group(session, grants=[(ScopeType.customer, org["b"].id, VIEW)])
    member = _user(session)
    session.add(UserGroupMember(group_id=within.id, user_id=member.id))
    session.commit()

    listed = {g["id"] for g in client.get("/groups").json()}
    assert within.id in listed and beyond.id not in listed
    assert client.get(f"/groups/{within.id}").json()["member_count"] == 1
    assert [m["id"] for m in client.get(f"/groups/{within.id}/members").json()] == [member.id]
    missing = client.get("/groups/999999").json()
    for url in (f"/groups/{beyond.id}", f"/groups/{beyond.id}/members"):
        hidden = client.get(url)
        assert (hidden.status_code, hidden.json()) == (404, missing)
    reasons = [e.event_metadata["reason"] for e in _entries(session, "access.denied")]
    assert reasons == ["group_beyond_authority", "group_beyond_authority"]
    assert _changes(session) == []


def test_a_change_that_takes_the_group_beyond_authority_is_rolled_back(session, real_app, org):
    """The group's narrower grant on the folder is what keeps its download on
    the customer within the admin's authority (they only view the folder):
    deleting it would widen the group, so it is refused and undone."""
    actor = _role_admin(
        session,
        org,
        grants=[
            (ScopeType.customer, org["a"].id, VIEW_DOWNLOAD),
            (ScopeType.folder, org["folder"].id, VIEW),
        ],
    )
    group = _group(
        session,
        grants=[
            (ScopeType.customer, org["a"].id, VIEW_DOWNLOAD),
            (ScopeType.folder, org["folder"].id, VIEW),
        ],
    )
    narrow = session.exec(
        select(GroupGrant).where(
            GroupGrant.group_id == group.id, GroupGrant.scope_type == ScopeType.folder
        )
    ).one()
    client = _client(session, actor)

    response = client.delete(f"/groups/{group.id}/grants/{narrow.id}")
    assert response.status_code == 403
    session.expire_all()
    assert session.get(GroupGrant, narrow.id) is not None
    [denied] = _entries(session, "access.denied")
    assert denied.event_metadata["reason"] == "group_beyond_authority"
    assert _changes(session) == []


def test_nobody_but_a_super_admin_changes_a_group_they_are_in(session, real_app, org):
    actor = _role_admin(session, org)
    group = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)], members=[actor])
    client = _client(session, actor)
    body = {"scope_type": "source", "scope_id": org["source"].id, "capabilities": VIEW_DOWNLOAD}

    assert client.post(f"/groups/{group.id}/grants", json=body).status_code == 403
    assert client.patch(f"/groups/{group.id}", json={"name": "mine"}).status_code == 403
    assert client.delete(f"/groups/{group.id}").status_code == 403
    reasons = {e.event_metadata["reason"] for e in _entries(session, "access.denied")}
    assert reasons == {"own_access"}
    assert _changes(session) == []

    admin = _super(session)
    session.add(UserGroupMember(group_id=group.id, user_id=admin.id))
    session.commit()
    assert _client(session, admin).post(f"/groups/{group.id}/grants", json=body).status_code == 201


# --- members ---------------------------------------------------------------------


def test_a_member_is_added_listed_and_removed_with_its_audit(session, real_app, org):
    actor = _user_admin(session, org)
    group = _group(session, name="Tier 2", grants=[(ScopeType.customer, org["a"].id, VIEW)])
    target = _user(session)
    client = _client(session, actor)
    url = f"/groups/{group.id}/members/{target.id}"

    assert client.put(url).status_code == 204
    [added] = _entries(session, "group_member.add")
    assert (added.user_id, added.target_type, added.target_id) == (actor.id, "user", target.id)
    meta = added.event_metadata
    assert (meta["group_id"], meta["user_id"]) == (group.id, target.id)
    assert meta["group_name"] == "Tier 2"
    assert meta["target_name"] == target.username
    # Already in: nothing changes, nothing recorded.
    assert client.put(url).status_code == 204
    assert len(_entries(session, "group_member.add")) == 1

    members = client.get(f"/groups/{group.id}/members").json()
    assert [m["id"] for m in members] == [target.id]
    assert [g["id"] for g in client.get(f"/users/{target.id}/groups").json()] == [group.id]

    assert client.delete(url).status_code == 204
    [removed] = _entries(session, "group_member.remove")
    assert removed.event_metadata["group_id"] == group.id
    assert client.delete(url).status_code == 404
    assert client.get(f"/users/{target.id}/groups").json() == []
    assert client.put(f"/groups/{group.id}/members/999999").status_code == 404
    assert client.put(f"/groups/999999/members/{target.id}").status_code == 404


def test_a_concurrent_add_of_the_same_member_succeeds_once(session, real_app, org, monkeypatch):
    client = _client(session, _super(session))
    group = _group(session)
    target = _user(session)
    session.add(UserGroupMember(group_id=group.id, user_id=target.id))
    session.commit()
    real = groups_api.is_member
    calls = []

    def missed_once(*args, **kwargs):
        calls.append(1)
        return False if len(calls) == 1 else real(*args, **kwargs)

    monkeypatch.setattr(groups_api, "is_member", missed_once)
    assert client.put(f"/groups/{group.id}/members/{target.id}").status_code == 204
    assert _entries(session, "group_member.add") == []


def test_nobody_but_a_super_admin_adds_or_removes_themselves(session, real_app, org):
    actor = _user_admin(session, org)
    group = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    client = _client(session, actor)

    assert client.put(f"/groups/{group.id}/members/{actor.id}").status_code == 403
    session.add(UserGroupMember(group_id=group.id, user_id=actor.id))
    session.commit()
    assert client.delete(f"/groups/{group.id}/members/{actor.id}").status_code == 403
    reasons = [e.event_metadata["reason"] for e in _entries(session, "access.denied")]
    assert reasons == ["own_access", "own_access"]
    assert _changes(session) == []

    admin = _super(session)
    assert _client(session, admin).put(f"/groups/{group.id}/members/{admin.id}").status_code == 204


def test_a_member_beyond_the_admins_authority_cant_be_added_or_removed(session, real_app, org):
    actor = _user_admin(session, org)
    group = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    stronger = _user(session, grants=[(ScopeType.customer, org["b"].id, VIEW)])
    through_group = _user(session)
    _group(session, grants=[(ScopeType.customer, org["b"].id, VIEW)], members=[through_group])
    client = _client(session, actor)

    assert client.put(f"/groups/{group.id}/members/{stronger.id}").status_code == 403
    assert client.put(f"/groups/{group.id}/members/{through_group.id}").status_code == 403
    session.add(UserGroupMember(group_id=group.id, user_id=through_group.id))
    session.commit()
    assert client.delete(f"/groups/{group.id}/members/{through_group.id}").status_code == 403
    assert client.get(f"/users/{through_group.id}/groups").status_code == 403
    reasons = [e.event_metadata["reason"] for e in _entries(session, "access.denied")]
    assert reasons == [
        "role_beyond_authority",
        "user_beyond_authority",
        "user_beyond_authority",
        "user_beyond_authority",
    ]
    assert _changes(session) == []


def test_only_a_super_admin_changes_the_groups_and_own_grants_of_a_peer_admin(
    session, real_app, org
):
    """A peer admin within the actor's authority is still refused: one
    delegated admin doesn't change what another holds (`peer_admin`)."""
    actor = _user(
        session,
        capabilities=[GlobalCapability.manage_users, GlobalCapability.manage_roles],
        grants=[(ScopeType.customer, org["a"].id, VIEW_DOWNLOAD)],
    )
    group = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    client = _client(session, actor)
    body = {"scope_type": "folder", "scope_id": org["folder"].id, "capabilities": VIEW}

    for capability in (GlobalCapability.manage_users, GlobalCapability.manage_roles):
        peer = _user(
            session,
            capabilities=[capability],
            grants=[(ScopeType.customer, org["a"].id, VIEW)],
        )
        own = _add(session, _ug(peer.id, ScopeType.source, org["source"].id, VIEW))
        member_url = f"/groups/{group.id}/members/{peer.id}"
        grants_url = f"/users/{peer.id}/grants"

        assert client.put(member_url).status_code == 403
        session.add(UserGroupMember(group_id=group.id, user_id=peer.id))
        session.commit()
        assert client.delete(member_url).status_code == 403
        assert client.post(grants_url, json=body).status_code == 403
        assert (
            client.patch(f"{grants_url}/{own.id}", json={"capabilities": VIEW}).status_code == 403
        )
        assert client.delete(f"{grants_url}/{own.id}").status_code == 403
        # Reading is still allowed.
        assert client.get(grants_url).status_code == 200
        assert [g["id"] for g in client.get(f"/users/{peer.id}/groups").json()] == [group.id]

        admin = _client(session, _super(session))
        assert admin.delete(member_url).status_code == 204
        assert admin.put(member_url).status_code == 204
        assert admin.delete(f"{grants_url}/{own.id}").status_code == 204

    reasons = [e.event_metadata["reason"] for e in _entries(session, "access.denied")]
    assert reasons == ["peer_admin"] * 10
    assert (
        _changes(session)
        == [
            "group_member.remove",
            "group_member.add",
            "user_grant.delete",
        ]
        * 2
    )


# --- a user's own grants -----------------------------------------------------------


def test_an_own_grant_is_created_changed_and_deleted_with_its_audit(session, real_app, org):
    actor = _user_admin(session, org)
    target = _user(session)
    client = _client(session, actor)
    url = f"/users/{target.id}/grants"

    created = client.post(
        url, json={"scope_type": "source", "scope_id": org["source"].id, "capabilities": VIEW}
    )
    assert created.status_code == 201, created.text
    grant_id = created.json()["id"]
    [entry] = _entries(session, "user_grant.create")
    meta = entry.event_metadata
    assert (entry.target_type, entry.target_id) == ("user_grant", grant_id)
    assert (meta["user_id"], meta["scope_type"], meta["scope_id"], meta["capabilities"]) == (
        target.id,
        "source",
        org["source"].id,
        ["view"],
    )
    assert (meta["target_name"], meta["target_context"]) == ("source app01", target.username)
    assert [g["id"] for g in client.get(url).json()] == [grant_id]

    changed = client.patch(f"{url}/{grant_id}", json={"capabilities": VIEW_DOWNLOAD})
    assert changed.status_code == 200
    [update] = _entries(session, "user_grant.update")
    assert update.event_metadata["capabilities"] == ["view", "download"]
    assert client.delete(f"{url}/{grant_id}").status_code == 204
    [deleted] = _entries(session, "user_grant.delete")
    assert deleted.event_metadata["target_context"] == target.username
    assert client.get(url).json() == []


def test_an_own_grant_needs_a_capability_and_one_per_scope(session, real_app, org, monkeypatch):
    client = _client(session, _super(session))
    target = _user(session)
    url = f"/users/{target.id}/grants"
    body = {"scope_type": "folder", "scope_id": org["folder"].id, "capabilities": VIEW}

    assert client.post(url, json={**body, "capabilities": []}).status_code == 422
    assert client.post(url, json=body).status_code == 201
    assert client.post(url, json=body).status_code == 409

    real = users_api._find_user_scope_grant
    calls = []

    def missed_once(*args, **kwargs):
        calls.append(1)
        return None if len(calls) == 1 else real(*args, **kwargs)

    monkeypatch.setattr(users_api, "_find_user_scope_grant", missed_once)
    assert client.post(url, json={**body, "capabilities": VIEW_DOWNLOAD}).status_code == 409
    assert len(_entries(session, "user_grant.create")) == 1
    other = _user(session)
    grant = session.exec(select(UserGrant).where(UserGrant.user_id == target.id)).one()
    assert client.delete(f"/users/{other.id}/grants/{grant.id}").status_code == 404


def test_nobody_but_a_super_admin_changes_their_own_grants(session, real_app, org):
    actor = _user_admin(session, org)
    own = _add(session, _ug(actor.id, ScopeType.folder, org["folder"].id, VIEW))
    client = _client(session, actor)
    url = f"/users/{actor.id}/grants"
    body = {"scope_type": "source", "scope_id": org["source"].id, "capabilities": VIEW}

    assert client.get(url).status_code == 200
    assert client.post(url, json=body).status_code == 403
    assert client.patch(f"{url}/{own.id}", json={"capabilities": VIEW_DOWNLOAD}).status_code == 403
    assert client.delete(f"{url}/{own.id}").status_code == 403
    reasons = {e.event_metadata["reason"] for e in _entries(session, "access.denied")}
    assert reasons == {"own_access"}
    assert _changes(session) == []

    admin = _super(session)
    assert _client(session, admin).post(f"/users/{admin.id}/grants", json=body).status_code == 201


def test_a_delegated_admin_gives_a_user_no_more_than_they_hold(session, real_app, org):
    actor = _user_admin(session, org, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    target = _user(session)
    stronger = _user(session, grants=[(ScopeType.customer, org["b"].id, VIEW)])
    client = _client(session, actor)
    body = {"scope_type": "customer", "scope_id": org["a"].id}

    view, view_download = {**body, "capabilities": VIEW}, {**body, "capabilities": VIEW_DOWNLOAD}

    assert client.post(f"/users/{target.id}/grants", json=view_download).status_code == 403
    assert client.post(f"/users/{stronger.id}/grants", json=view).status_code == 403
    assert client.get(f"/users/{stronger.id}/grants").status_code == 403
    reasons = [e.event_metadata["reason"] for e in _entries(session, "access.denied")]
    assert reasons == ["grant_beyond_authority", "role_beyond_authority", "role_beyond_authority"]
    assert _changes(session) == []
    assert client.post(f"/users/{target.id}/grants", json=view).status_code == 201


def test_an_own_grant_change_that_takes_the_user_beyond_authority_is_rolled_back(
    session, real_app, org
):
    actor = _user_admin(
        session,
        org,
        grants=[
            (ScopeType.customer, org["a"].id, VIEW_DOWNLOAD),
            (ScopeType.folder, org["folder"].id, VIEW),
        ],
    )
    target = _user(session)
    for scope_type, scope_id, caps in (
        (ScopeType.customer, org["a"].id, VIEW_DOWNLOAD),
        (ScopeType.folder, org["folder"].id, VIEW),
    ):
        session.add(_ug(target.id, scope_type, scope_id, caps))
    session.commit()
    narrow = session.exec(
        select(UserGrant).where(
            UserGrant.user_id == target.id, UserGrant.scope_type == ScopeType.folder
        )
    ).one()

    response = _client(session, actor).delete(f"/users/{target.id}/grants/{narrow.id}")
    assert response.status_code == 403
    session.expire_all()
    assert session.get(UserGrant, narrow.id) is not None
    [denied] = _entries(session, "access.denied")
    assert denied.event_metadata["reason"] == "user_beyond_authority"
    assert (denied.target_type, denied.target_id) == ("user_grant", narrow.id)
    assert _changes(session) == []


# --- audit labels -------------------------------------------------------------------


def test_groups_and_their_grants_are_named_also_after_a_delete(session, org):
    target = _user(session)
    group = _group(session, name="Night shift")
    group_grant = _add(session, _gg(group.id, ScopeType.customer, org["a"].id, VIEW))
    user_grant = _add(session, _ug(target.id, ScopeType.folder, org["folder"].id, VIEW))

    def labels(**kwargs):
        entry = record_audit_event(session, user_id=None, action="test.action", **kwargs)
        session.commit()
        return entry.event_metadata

    assert labels(target_type="group", target_id=group.id) == {"target_name": "Night shift"}
    assert labels(target_type="group_grant", target_id=group_grant.id) == {
        "target_name": f"customer {org['a'].name}",
        "target_context": "Night shift",
    }
    assert labels(target_type="user_grant", target_id=user_grant.id) == {
        "target_name": "folder prod",
        "target_context": target.username,
    }
    assert (
        labels(target_type="user", target_id=target.id, metadata={"group_id": group.id})[
            "group_name"
        ]
        == "Night shift"
    )
    group_id = group.id
    session.delete(group)
    assert labels(target_type="group", target_id=group_id) == {"target_name": "Night shift"}


# --- identity provider groups (#246, T-0120) -----------------------------------------


def test_an_idp_group_is_set_changed_and_cleared_with_its_audit(session, real_app, org):
    admin = _super(session)
    client = _client(session, admin)

    created = client.post("/groups", json={"name": "Ops", "idp_group": "perchtail-ops"})
    assert created.status_code == 201, created.text
    assert created.json()["idp_group"] == "perchtail-ops"
    group_id = created.json()["id"]
    [create] = _entries(session, "group.create")
    assert create.event_metadata["idp_group"] == "perchtail-ops"

    # Kept exactly as given, as an SSO group-to-role mapping's name is.
    changed = client.patch(f"/groups/{group_id}", json={"idp_group": "CN=Ops,OU=Groups"})
    assert changed.status_code == 200 and changed.json()["idp_group"] == "CN=Ops,OU=Groups"
    [update] = _entries(session, "group.update")
    meta = update.event_metadata
    assert meta["changed"] == ["idp_group"]
    assert (meta["idp_group_before"], meta["idp_group_after"]) == (
        "perchtail-ops",
        "CN=Ops,OU=Groups",
    )

    # Blank clears it, as null does.
    cleared = client.patch(f"/groups/{group_id}", json={"idp_group": "  "})
    assert cleared.status_code == 200 and cleared.json()["idp_group"] is None
    last = _entries(session, "group.update")[-1].event_metadata
    assert (last["idp_group_before"], last["idp_group_after"]) == ("CN=Ops,OU=Groups", None)
    # A rename alone records no IdP group.
    client.patch(f"/groups/{group_id}", json={"name": "Ops 2"})
    assert "idp_group_before" not in _entries(session, "group.update")[-1].event_metadata


def test_an_idp_group_matches_at_most_one_group(session, real_app, org):
    client = _client(session, _super(session))
    first = client.post("/groups", json={"name": "A", "idp_group": "ops"}).json()
    second = client.post("/groups", json={"name": "B"}).json()
    # Groups without one never collide.
    assert client.post("/groups", json={"name": "C"}).status_code == 201

    taken = client.post("/groups", json={"name": "D", "idp_group": "ops"})
    assert taken.status_code == 409
    assert taken.json()["detail"] == groups_api.IDP_GROUP_IN_USE
    assert client.patch(f"/groups/{second['id']}", json={"idp_group": "ops"}).status_code == 409
    # Compared exactly: another spelling is another IdP group.
    assert client.patch(f"/groups/{second['id']}", json={"idp_group": "Ops"}).status_code == 200
    # Duplicating doesn't copy it.
    copy = client.post(f"/groups/{first['id']}/duplicate", json={})
    assert copy.status_code == 201 and copy.json()["idp_group"] is None


def test_a_concurrent_idp_group_is_answered_409(session, real_app, org, monkeypatch):
    client = _client(session, _super(session))
    _group(session, name="Taken").idp_group = "ops"
    session.commit()
    monkeypatch.setattr(groups_api, "_idp_group_taken", lambda *args, **kwargs: False)
    answer = client.post("/groups", json={"name": "New", "idp_group": "ops"})
    assert answer.status_code == 409


def test_setting_an_idp_group_needs_manage_sso(session, real_app, org):
    actor = _role_admin(session, org)
    client = _client(session, actor)
    group = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    named = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    named.idp_group = "ops"
    session.commit()

    assert client.post("/groups", json={"name": "N", "idp_group": "x"}).status_code == 403
    assert client.patch(f"/groups/{group.id}", json={"idp_group": "x"}).status_code == 403
    assert client.patch(f"/groups/{named.id}", json={"idp_group": "y"}).status_code == 403
    assert client.patch(f"/groups/{named.id}", json={"idp_group": None}).status_code == 403
    reasons = [e.event_metadata["reason"] for e in _entries(session, "access.denied")]
    assert reasons == ["missing_global_capability:manage_sso"] * 4
    assert _changes(session) == []
    # Everything else about the group stays theirs; the same IdP group sent
    # back unchanged isn't a change.
    assert client.patch(f"/groups/{named.id}", json={"name": "Renamed"}).status_code == 200
    assert (
        client.patch(f"/groups/{named.id}", json={"idp_group": "ops", "name": "R2"}).status_code
        == 200
    )

    with_sso = _user(
        session,
        capabilities=[GlobalCapability.manage_roles, GlobalCapability.manage_sso],
        grants=[(ScopeType.customer, org["a"].id, VIEW_DOWNLOAD)],
    )
    sso_client = _client(session, with_sso)
    assert sso_client.patch(f"/groups/{group.id}", json={"idp_group": "x"}).status_code == 200
    # manage_sso alone doesn't change groups.
    sso_only = _user(session, capabilities=[GlobalCapability.manage_sso])
    assert (
        _client(session, sso_only).patch(f"/groups/{group.id}", json={"idp_group": "z"}).status_code
        == 403
    )
    # Nor does it reach a group beyond the actor's authority, which answers
    # as a missing one.
    beyond = _group(session, grants=[(ScopeType.customer, org["b"].id, VIEW)])
    assert sso_client.patch(f"/groups/{beyond.id}", json={"idp_group": "b"}).status_code == 404


def test_a_member_added_by_sso_shows_its_source_and_isnt_removed_by_hand(session, real_app, org):
    actor = _user_admin(session, org)
    group = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    group.idp_group = "ops"
    by_hand = _user(session)
    by_sso = _user(session)
    session.add(UserGroupMember(group_id=group.id, user_id=by_hand.id))
    session.add(UserGroupMember(group_id=group.id, user_id=by_sso.id, source=MembershipSource.idp))
    session.commit()
    client = _client(session, actor)

    sources = {m["id"]: m["source"] for m in client.get(f"/groups/{group.id}/members").json()}
    assert sources == {by_hand.id: "manual", by_sso.id: "idp"}

    refused = client.delete(f"/groups/{group.id}/members/{by_sso.id}")
    assert refused.status_code == 409
    assert refused.json()["detail"] == groups_api.IDP_MEMBER_REFUSED
    # Adding them by hand changes nothing: they are in already.
    assert client.put(f"/groups/{group.id}/members/{by_sso.id}").status_code == 204
    assert client.delete(f"/groups/{group.id}/members/{by_hand.id}").status_code == 204
    assert _changes(session) == ["group_member.remove"]
    session.expire_all()
    [left] = session.exec(select(UserGroupMember).where(UserGroupMember.group_id == group.id)).all()
    assert (left.user_id, left.source) == (by_sso.id, MembershipSource.idp)


def test_members_added_by_sso_are_removed_while_the_idp_group_is_set(session, real_app, org):
    actor = _user_admin(session, org)
    group = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    group.idp_group = "ops"
    by_hand = _user(session)
    by_sso = [_user(session), _user(session)]
    session.add(UserGroupMember(group_id=group.id, user_id=by_hand.id))
    for member in by_sso:
        session.add(
            UserGroupMember(group_id=group.id, user_id=member.id, source=MembershipSource.idp)
        )
    other = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    session.add(UserGroupMember(group_id=other.id, user_id=by_sso[0].id, source="idp"))
    session.commit()
    client = _client(session, actor)
    url = f"/groups/{group.id}/remove-sso-members"

    # The group still names an IdP group (changed from another, say): every
    # membership a sign-in added goes at once, those still in the IdP group
    # come back at their next sign-in.
    answer = client.post(url)
    assert answer.status_code == 200 and answer.json() == {"removed": 2}
    entries = _entries(session, "group_member.remove")
    assert [e.target_id for e in entries] == [m.id for m in by_sso]
    assert all(e.event_metadata["source"] == "idp" for e in entries)
    assert all(e.user_id == actor.id for e in entries)
    remaining = session.exec(select(UserGroupMember.user_id, UserGroupMember.group_id)).all()
    assert set(remaining) == {(by_hand.id, group.id), (by_sso[0].id, other.id)}
    # Nothing left to remove.
    assert client.post(url).json() == {"removed": 0}


def test_removing_sso_members_is_refused_whole_when_one_is_beyond_authority(session, real_app, org):
    actor = _user_admin(session, org)
    group = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    within = _user(session)
    beyond = _user(session, grants=[(ScopeType.customer, org["b"].id, VIEW)])
    for member in (within, beyond):
        session.add(UserGroupMember(group_id=group.id, user_id=member.id, source="idp"))
    session.commit()

    client = _client(session, actor)
    assert client.post(f"/groups/{group.id}/remove-sso-members").status_code == 403
    assert _changes(session) == []
    assert len(session.exec(select(UserGroupMember)).all()) == 2
    # manage_roles alone doesn't change who is in a group.
    role_admin = _client(session, _role_admin(session, org))
    assert role_admin.post(f"/groups/{group.id}/remove-sso-members").status_code == 403


def test_only_a_super_admin_changes_a_group_holding_a_peer_admin(session, real_app, org):
    """The peer-admin rule through a group: its grants, its identity
    provider group and members, and the group itself (deleting it) are
    changed by a super admin only; its name is not."""
    actor = _user(
        session,
        capabilities=[
            GlobalCapability.manage_users,
            GlobalCapability.manage_roles,
            GlobalCapability.manage_sso,
        ],
        grants=[(ScopeType.customer, org["a"].id, VIEW_DOWNLOAD)],
    )
    client = _client(session, actor)
    body = {"scope_type": "folder", "scope_id": org["folder"].id, "capabilities": VIEW}
    for capability in (GlobalCapability.manage_users, GlobalCapability.manage_roles):
        peer = _user(
            session, capabilities=[capability], grants=[(ScopeType.customer, org["a"].id, VIEW)]
        )
        group = _group(session, grants=[(ScopeType.customer, org["a"].id, VIEW)])
        session.add(
            UserGroupMember(group_id=group.id, user_id=peer.id, source=MembershipSource.idp)
        )
        session.commit()
        grant = session.exec(select(GroupGrant).where(GroupGrant.group_id == group.id)).one()
        grants_url = f"/groups/{group.id}/grants"

        assert client.post(grants_url, json=body).status_code == 403
        update = client.patch(f"{grants_url}/{grant.id}", json={"capabilities": VIEW_DOWNLOAD})
        assert update.status_code == 403
        assert client.delete(f"{grants_url}/{grant.id}").status_code == 403
        assert client.post(f"/groups/{group.id}/remove-sso-members").status_code == 403
        idp = client.patch(f"/groups/{group.id}", json={"idp_group": f"elsewhere-{capability}"})
        assert idp.status_code == 403
        assert client.delete(f"/groups/{group.id}").status_code == 403
        # Reading and renaming are still allowed.
        assert client.get(grants_url).status_code == 200
        renamed = client.patch(f"/groups/{group.id}", json={"name": f"renamed-{capability}"})
        assert renamed.status_code == 200

        admin = _client(session, _super(session))
        assert admin.post(grants_url, json=body).status_code == 201
        assert admin.post(f"/groups/{group.id}/remove-sso-members").json() == {"removed": 1}

    reasons = {e.event_metadata["reason"] for e in _entries(session, "access.denied")}
    assert reasons == {"peer_admin"}
    session.expire_all()
    assert len(_entries(session, "access.denied")) == 12
