"""Temporary access through the API (#247, app/api/temporary_access.py):
given to a user or a group with a reason and an end no further than the
system setting allows, listed and revoked within the admin's purview, gone
once its time has passed (before and after the expiry job runs), and each
change audited in its own commit."""

import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest
from app import system_settings
from app.api import temporary_access as temporary_api
from app.api.auth import session_cookie_name
from app.auth import rbac
from app.auth.models import (
    AuditLog,
    GlobalCapability,
    Role,
    RoleGrant,
    ScopeType,
    TemporaryGrant,
    User,
    UserGroup,
    UserGroupMember,
)
from app.auth.sessions import create_session
from app.db import get_session
from app.main import app
from app.models import Customer, Folder, JobRun, Protocol, Source
from app.timeutils import utcnow
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi.testclient import TestClient
from sqlmodel import select

VIEW = ["view"]
VIEW_DOWNLOAD = ["view", "download"]


@pytest.fixture()
def real_app(session):
    """The app on the test's database, with temporary access turned on (it
    is off by default); the tests of the switch turn it off themselves."""
    _set_enabled(session, True)
    app.dependency_overrides[get_session] = lambda: session
    yield
    app.dependency_overrides.pop(get_session, None)


def _set_enabled(session, value: bool) -> None:
    system_settings.set_bool(session, "temporary_access_enabled", value)
    session.commit()


def _add(session, row):
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _user(session, *, super_admin=False, capabilities=(), grants=(), active=True) -> User:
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
    return _add(session, User(username=f"user-{uuid.uuid4().hex}", role_id=role.id, active=active))


def _client(session, user) -> TestClient:
    _, token = create_session(session, user, user_agent="pytest-agent")
    client = TestClient(app)
    client.cookies.set(session_cookie_name(), token)
    return client


def _group(session, *, members=(), name=None) -> UserGroup:
    group = _add(session, UserGroup(name=name or f"group-{uuid.uuid4().hex}"))
    for member in members:
        session.add(UserGroupMember(group_id=group.id, user_id=member.id))
    session.commit()
    return group


def _temporary(session, *, user=None, group=None, scope_type, scope_id, caps, expires_at, by=None):
    return _add(
        session,
        TemporaryGrant(
            user_id=user.id if user else None,
            group_id=group.id if group else None,
            scope_type=scope_type,
            scope_id=scope_id,
            capabilities=caps,
            expires_at=expires_at,
            reason="INC-1",
            created_by_id=by.id if by else None,
        ),
    )


def _entries(session, action) -> list[AuditLog]:
    session.expire_all()
    return list(
        session.exec(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()
    )


def _changes(session) -> list[str]:
    session.expire_all()
    return [
        row.action
        for row in session.exec(select(AuditLog).order_by(AuditLog.id)).all()
        if row.action.startswith("access.") and row.action != "access.denied"
    ]


def _denials(session) -> list[str]:
    return [row.event_metadata.get("reason") for row in _entries(session, "access.denied")]


def _rows(session) -> list[TemporaryGrant]:
    session.expire_all()
    return list(session.exec(select(TemporaryGrant).order_by(TemporaryGrant.id)).all())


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


def _users_admin(session, org, grants=None):
    """manage_users, holding view and download on customer A."""
    return _user(
        session,
        capabilities=[GlobalCapability.manage_users],
        grants=grants if grants is not None else [(ScopeType.customer, org["a"].id, VIEW_DOWNLOAD)],
    )


def _iso(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat()


def _body(scope_type, scope_id, *, user=None, group=None, caps=VIEW, hours=4, reason="INC-42"):
    body = {
        "scope_type": scope_type.value,
        "scope_id": scope_id,
        "capabilities": caps,
        "expires_at": _iso(utcnow() + timedelta(hours=hours)),
        "reason": reason,
    }
    if user is not None:
        body["user_id"] = user.id
    if group is not None:
        body["group_id"] = group.id
    return body


def _can_view(session, user, source) -> bool:
    session.expire_all()
    return rbac.resolve_capability(session, user, source, "view")


# --- give, list, revoke ----------------------------------------------------------


def test_temporary_access_is_given_listed_and_revoked_with_its_audit(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    client = _client(session, admin)
    assert not _can_view(session, member, org["source"])

    answer = client.post(
        "/temporary-access", json=_body(ScopeType.customer, org["a"].id, user=member)
    )
    assert answer.status_code == 201, answer.text
    given = answer.json()
    assert given["user_id"] == member.id and given["group_id"] is None
    assert given["holder_name"] == member.username
    assert given["scope_name"] == org["a"].name
    assert given["capabilities"] == ["view"]
    assert given["reason"] == "INC-42"
    assert given["created_by_id"] == admin.id and given["created_by_name"] == admin.username
    assert _can_view(session, member, org["source"])

    [granted] = _entries(session, "access.temporary_granted")
    assert granted.user_id == admin.id
    assert (granted.target_type, granted.target_id) == ("temporary_grant", given["id"])
    metadata = granted.event_metadata
    assert metadata["temporary_grant_id"] == given["id"]
    assert (metadata["principal_type"], metadata["principal_id"]) == ("user", member.id)
    assert (metadata["scope_type"], metadata["scope_id"]) == ("customer", org["a"].id)
    assert metadata["capabilities"] == ["view"]
    assert metadata["reason"] == "INC-42"
    assert metadata["granted_by"] == admin.id
    assert metadata["expires_at"].endswith("Z")
    assert "grant_reason" not in metadata

    listed = client.get("/temporary-access").json()
    assert [row["id"] for row in listed] == [given["id"]]

    assert client.delete(f"/temporary-access/{given['id']}").status_code == 204
    assert _rows(session) == []
    assert not _can_view(session, member, org["source"])
    [revoked] = _entries(session, "access.revoked")
    assert revoked.user_id == admin.id and revoked.target_id == given["id"]
    assert revoked.event_metadata["reason"] == "revoked"
    assert revoked.event_metadata["grant_reason"] == "INC-42"
    assert revoked.event_metadata["granted_by"] == admin.id
    assert client.get("/temporary-access").json() == []
    assert client.delete(f"/temporary-access/{given['id']}").status_code == 404


def test_temporary_access_to_a_group_reaches_its_members(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    group = _group(session, members=[member])
    client = _client(session, admin)

    answer = client.post(
        "/temporary-access",
        json=_body(ScopeType.source, org["source"].id, group=group, caps=VIEW_DOWNLOAD),
    )
    assert answer.status_code == 201, answer.text
    assert answer.json()["group_id"] == group.id
    assert answer.json()["holder_name"] == group.name
    assert _can_view(session, member, org["source"])
    [granted] = _entries(session, "access.temporary_granted")
    assert (granted.event_metadata["principal_type"], granted.event_metadata["principal_id"]) == (
        "group",
        group.id,
    )


def test_an_empty_group_may_be_given_temporary_access(session, real_app, org):
    admin = _user(session, super_admin=True)
    group = _group(session)
    answer = _client(session, admin).post(
        "/temporary-access", json=_body(ScopeType.folder, org["folder"].id, group=group)
    )
    assert answer.status_code == 201, answer.text


def test_an_end_with_a_time_zone_is_stored_in_utc(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    end = (datetime.now(UTC) + timedelta(hours=3)).replace(microsecond=0)
    body = _body(ScopeType.customer, org["a"].id, user=member)
    body["expires_at"] = end.astimezone(timezone(timedelta(hours=-5))).isoformat()
    answer = _client(session, admin).post("/temporary-access", json=body)
    assert answer.status_code == 201, answer.text
    [row] = _rows(session)
    assert row.expires_at == end.replace(tzinfo=None)


# --- validation --------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"capabilities": []},
        {"reason": ""},
        {"reason": "   "},
        {"reason": "x" * 501},
        {"user_id": None},
    ],
)
def test_a_temporary_grant_needs_a_capability_a_reason_and_one_holder(
    session, real_app, org, change
):
    admin = _user(session, super_admin=True)
    member = _user(session)
    body = {**_body(ScopeType.customer, org["a"].id, user=member), **change}
    if body.get("user_id") is None:
        body.pop("user_id")
    assert _client(session, admin).post("/temporary-access", json=body).status_code == 422
    assert _rows(session) == [] and _changes(session) == []


def test_a_temporary_grant_names_a_user_or_a_group_not_both(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    group = _group(session)
    body = _body(ScopeType.customer, org["a"].id, user=member, group=group)
    assert _client(session, admin).post("/temporary-access", json=body).status_code == 422


def test_a_reason_of_500_characters_is_kept_trimmed(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    reason = "r" * 500
    body = _body(ScopeType.customer, org["a"].id, user=member, reason=f"  {reason}  ")
    # The surrounding spaces count toward max_length before trimming: 504 > 500.
    assert _client(session, admin).post("/temporary-access", json=body).status_code == 422
    body["reason"] = f" {reason[:-2]} "
    answer = _client(session, admin).post("/temporary-access", json=body)
    assert answer.status_code == 201
    assert answer.json()["reason"] == reason[:-2]


def test_the_end_must_be_in_the_future_and_within_the_longest_allowed(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    client = _client(session, admin)

    past = _body(ScopeType.customer, org["a"].id, user=member, hours=-1)
    assert client.post("/temporary-access", json=past).status_code == 422

    too_long = _body(ScopeType.customer, org["a"].id, user=member, hours=169)
    answer = client.post("/temporary-access", json=too_long)
    assert answer.status_code == 422
    assert answer.json()["detail"] == "Temporary access can last at most 168 hours"

    assert _rows(session) == [] and _changes(session) == []
    # A value out of range, not a matter of authority: no access.denied.
    assert _entries(session, "access.denied") == []

    longest = _body(ScopeType.customer, org["a"].id, user=member, hours=167)
    assert client.post("/temporary-access", json=longest).status_code == 201


def test_the_longest_temporary_access_follows_the_setting(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    client = _client(session, admin)
    system_settings.set_int(session, "temporary_access_max_hours", 2)
    session.commit()
    answer = client.post(
        "/temporary-access", json=_body(ScopeType.customer, org["a"].id, user=member, hours=3)
    )
    assert answer.status_code == 422
    assert "2 hours" in answer.json()["detail"]
    assert (
        client.post(
            "/temporary-access",
            json=_body(ScopeType.customer, org["a"].id, user=member, hours=1),
        ).status_code
        == 201
    )


def test_lowering_the_longest_doesnt_shorten_temporary_access_given(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    client = _client(session, admin)
    given = client.post(
        "/temporary-access", json=_body(ScopeType.customer, org["a"].id, user=member, hours=100)
    ).json()
    assert client.patch("/system-settings", json={"temporary_access_max_hours": 1}).status_code == (
        200
    )
    [row] = _rows(session)
    assert row.expires_at.replace(microsecond=0).isoformat() == given["expires_at"][:19]
    assert _can_view(session, member, org["source"])
    assert [g["id"] for g in client.get("/temporary-access").json()] == [given["id"]]


def test_temporary_access_isnt_given_to_a_deactivated_user(session, real_app, org):
    admin = _user(session, super_admin=True)
    inactive = _user(session, active=False)
    answer = _client(session, admin).post(
        "/temporary-access", json=_body(ScopeType.customer, org["a"].id, user=inactive)
    )
    assert answer.status_code == 422
    assert _rows(session) == []


def test_a_missing_user_group_or_scope_answers_404(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    client = _client(session, admin)
    body = _body(ScopeType.customer, org["a"].id, user=member)
    assert client.post("/temporary-access", json={**body, "user_id": 999999}).status_code == 404
    no_user = {k: v for k, v in body.items() if k != "user_id"}
    assert client.post("/temporary-access", json={**no_user, "group_id": 999999}).status_code == 404
    assert client.post("/temporary-access", json={**body, "scope_id": 999999}).status_code == 404
    assert _rows(session) == []


def test_no_temporary_access_reaches_the_system_source(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    answer = _client(session, admin).post(
        "/temporary-access", json=_body(ScopeType.source, org["system"].id, user=member)
    )
    assert answer.status_code == 404
    assert _rows(session) == []


# --- who may --------------------------------------------------------------------


def test_temporary_access_needs_manage_users(session, real_app, org):
    member = _user(session)
    roles_admin = _user(
        session,
        capabilities=[GlobalCapability.manage_roles],
        grants=[(ScopeType.customer, org["a"].id, VIEW_DOWNLOAD)],
    )
    client = _client(session, roles_admin)
    body = _body(ScopeType.customer, org["a"].id, user=member)
    assert client.post("/temporary-access", json=body).status_code == 403
    assert client.get("/temporary-access").status_code == 403
    grant = _temporary(
        session,
        user=member,
        scope_type=ScopeType.customer,
        scope_id=org["a"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=1),
    )
    assert client.delete(f"/temporary-access/{grant.id}").status_code == 403
    assert len(_rows(session)) == 1


def test_a_delegated_admin_gives_no_more_than_they_hold(session, real_app, org):
    admin = _users_admin(session, org, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    member = _user(session)
    client = _client(session, admin)

    more = _body(ScopeType.customer, org["a"].id, user=member, caps=VIEW_DOWNLOAD)
    assert client.post("/temporary-access", json=more).status_code == 403
    elsewhere = _body(ScopeType.customer, org["b"].id, user=member)
    assert client.post("/temporary-access", json=elsewhere).status_code == 404
    assert _denials(session) == ["grant_beyond_authority", "customer_out_of_reach"]
    assert _rows(session) == [] and _changes(session) == []

    within = _body(ScopeType.source, org["source"].id, user=member)
    assert client.post("/temporary-access", json=within).status_code == 201


def test_an_admins_own_temporary_access_gives_them_no_authority(session, real_app, org):
    admin = _users_admin(session, org, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    _temporary(
        session,
        user=admin,
        scope_type=ScopeType.customer,
        scope_id=org["a"].id,
        caps=VIEW_DOWNLOAD,
        expires_at=utcnow() + timedelta(hours=1),
    )
    member = _user(session)
    body = _body(ScopeType.customer, org["a"].id, user=member, caps=VIEW_DOWNLOAD)
    assert _client(session, admin).post("/temporary-access", json=body).status_code == 403
    assert _denials(session) == ["grant_beyond_authority"]


def test_nobody_but_a_super_admin_gives_temporary_access_to_themselves(session, real_app, org):
    admin = _users_admin(session, org)
    group = _group(session, members=[admin])
    client = _client(session, admin)
    own = _body(ScopeType.customer, org["a"].id, user=admin)
    assert client.post("/temporary-access", json=own).status_code == 403
    theirs = _body(ScopeType.customer, org["a"].id, group=group)
    assert client.post("/temporary-access", json=theirs).status_code == 403
    assert _denials(session) == ["own_access", "own_access"]
    assert _rows(session) == [] and _changes(session) == []

    boss = _user(session, super_admin=True)
    answer = _client(session, boss).post(
        "/temporary-access", json=_body(ScopeType.customer, org["a"].id, user=boss)
    )
    assert answer.status_code == 201


def test_a_user_or_group_beyond_the_admins_authority_gets_no_temporary_access(
    session, real_app, org
):
    admin = _users_admin(session, org)
    wider = _user(session, grants=[(ScopeType.customer, org["b"].id, VIEW)])
    wide_group = _group(session)
    session.add(
        TemporaryGrant(
            group_id=wide_group.id,
            scope_type=ScopeType.customer,
            scope_id=org["b"].id,
            capabilities=VIEW,
            expires_at=utcnow() + timedelta(hours=1),
            reason="other",
        )
    )
    session.commit()
    client = _client(session, admin)
    assert (
        client.post(
            "/temporary-access", json=_body(ScopeType.customer, org["a"].id, user=wider)
        ).status_code
        == 403
    )
    # A group beyond authority answers as a group that doesn't exist.
    hidden = client.post(
        "/temporary-access", json=_body(ScopeType.customer, org["a"].id, group=wide_group)
    )
    missing = client.post(
        "/temporary-access",
        json=_body(ScopeType.customer, org["a"].id, group=wide_group)
        | {"group_id": wide_group.id + 1000},
    )
    assert (hidden.status_code, hidden.json()) == (404, missing.json())
    assert _denials(session) == ["role_beyond_authority", "group_beyond_authority"]
    assert len(_rows(session)) == 1 and _changes(session) == []


def test_only_a_super_admin_gives_temporary_access_to_a_peer_admin(session, real_app, org):
    admin = _users_admin(session, org)
    peer = _users_admin(session, org)
    client = _client(session, admin)
    body = _body(ScopeType.customer, org["a"].id, user=peer)
    assert client.post("/temporary-access", json=body).status_code == 403
    assert _denials(session) == ["peer_admin"]
    grant = _temporary(
        session,
        user=peer,
        scope_type=ScopeType.customer,
        scope_id=org["a"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=1),
    )
    assert client.delete(f"/temporary-access/{grant.id}").status_code == 403
    assert len(_rows(session)) == 1
    boss = _client(session, _user(session, super_admin=True))
    assert boss.post("/temporary-access", json=body).status_code == 201


def test_a_change_that_takes_the_user_beyond_authority_is_rolled_back(
    session, real_app, org, monkeypatch
):
    admin = _users_admin(session, org)
    member = _user(session)
    # The check made before the grant is added passes; the one made once it
    # is added (as if the new grant took the user beyond) fails.
    monkeypatch.setattr(
        temporary_api, "require_user_within_authority", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr("app.api.groups.user_within_authority", lambda *_args: False)
    answer = _client(session, admin).post(
        "/temporary-access", json=_body(ScopeType.customer, org["a"].id, user=member)
    )
    assert answer.status_code == 403
    assert _rows(session) == [] and _changes(session) == []
    assert _denials(session) == ["user_beyond_authority"]


def test_the_list_and_revoke_stay_within_the_admins_purview(session, real_app, org):
    admin = _users_admin(session, org)
    member = _user(session)
    wider = _user(session, grants=[(ScopeType.customer, org["b"].id, VIEW)])
    in_view = _temporary(
        session,
        user=member,
        scope_type=ScopeType.source,
        scope_id=org["source"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=2),
    )
    # Another user: this grant puts whoever holds it beyond the admin too.
    out_of_reach = _temporary(
        session,
        user=_user(session),
        scope_type=ScopeType.customer,
        scope_id=org["b"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=1),
    )
    beyond = _temporary(
        session,
        user=wider,
        scope_type=ScopeType.customer,
        scope_id=org["a"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=1),
    )
    expired = _temporary(
        session,
        user=member,
        scope_type=ScopeType.customer,
        scope_id=org["a"].id,
        caps=VIEW,
        expires_at=utcnow() - timedelta(minutes=1),
    )
    client = _client(session, admin)
    assert [row["id"] for row in client.get("/temporary-access").json()] == [in_view.id]

    missing = client.delete("/temporary-access/999999")
    for hidden in (out_of_reach, beyond):
        answer = client.delete(f"/temporary-access/{hidden.id}")
        assert answer.status_code == 404
        assert answer.json() == missing.json()
    assert client.delete(f"/temporary-access/{expired.id}").status_code == 404
    assert _denials(session) == ["customer_out_of_reach", "user_beyond_authority"]
    assert len(_rows(session)) == 4 and _changes(session) == []

    boss = _client(session, _user(session, super_admin=True))
    assert {row["id"] for row in boss.get("/temporary-access").json()} == {
        in_view.id,
        out_of_reach.id,
        beyond.id,
    }


def test_nobody_but_a_super_admin_revokes_their_own_temporary_access(session, real_app, org):
    admin = _users_admin(session, org)
    group = _group(session, members=[admin])
    own = _temporary(
        session,
        user=admin,
        scope_type=ScopeType.source,
        scope_id=org["source"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=1),
    )
    groups = _temporary(
        session,
        group=group,
        scope_type=ScopeType.source,
        scope_id=org["source"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=1),
    )
    client = _client(session, admin)
    assert client.delete(f"/temporary-access/{own.id}").status_code == 403
    assert client.delete(f"/temporary-access/{groups.id}").status_code == 403
    assert _denials(session) == ["own_access", "own_access"]
    assert len(_rows(session)) == 2


# --- expiry ------------------------------------------------------------------------


def test_an_expired_temporary_grant_gives_nothing_before_the_job_runs(
    session, real_app, org, monkeypatch
):
    admin = _user(session, super_admin=True)
    member = _user(session)
    client = _client(session, admin)
    given = client.post(
        "/temporary-access", json=_body(ScopeType.source, org["source"].id, user=member, hours=1)
    ).json()
    member_client = _client(session, member)
    assert org["source"].id in [s["id"] for s in member_client.get("/sources").json()]
    assert [t["id"] for t in member_client.get("/auth/me/access").json()["temporary_access"]] == [
        given["id"]
    ]

    # Two hours on, with the expiry job never run: the row is still there.
    later = utcnow() + timedelta(hours=2)
    for module in ("app.auth.rbac", "app.api.temporary_access", "app.api.auth"):
        monkeypatch.setattr(f"{module}.utcnow", lambda: later)
    assert len(_rows(session)) == 1
    assert not _can_view(session, member, org["source"])
    assert org["source"].id not in [s["id"] for s in member_client.get("/sources").json()]
    assert member_client.get("/auth/me/access").json()["temporary_access"] == []
    assert client.get("/temporary-access").json() == []
    assert client.delete(f"/temporary-access/{given['id']}").status_code == 404
    assert _entries(session, "access.revoked") == []


def test_the_expiry_job_deletes_and_audits_each_expired_grant_once(session, org):
    member = _user(session)
    group = _group(session, members=[member])
    admin = _user(session, super_admin=True)
    old = _temporary(
        session,
        user=member,
        scope_type=ScopeType.customer,
        scope_id=org["a"].id,
        caps=VIEW,
        expires_at=utcnow() - timedelta(hours=1),
        by=admin,
    )
    just = _temporary(
        session,
        group=group,
        scope_type=ScopeType.folder,
        scope_id=org["folder"].id,
        caps=VIEW_DOWNLOAD,
        expires_at=utcnow() - timedelta(seconds=1),
    )
    running = _temporary(
        session,
        user=member,
        scope_type=ScopeType.source,
        scope_id=org["source"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=1),
    )

    assert temporary_api.expire_temporary_grants(session) == 2
    assert [row.id for row in _rows(session)] == [running.id]
    expired = _entries(session, "access.expired")
    assert [(row.user_id, row.target_type, row.target_id) for row in expired] == [
        (None, "temporary_grant", old.id),
        (None, "temporary_grant", just.id),
    ]
    first = expired[0].event_metadata
    assert (first["principal_type"], first["principal_id"]) == ("user", member.id)
    assert (first["scope_type"], first["scope_id"]) == ("customer", org["a"].id)
    assert first["capabilities"] == ["view"]
    assert first["granted_by"] == admin.id
    assert first["grant_reason"] == "INC-1"
    assert first["expires_at"].endswith("Z")
    second = expired[1].event_metadata
    assert (second["principal_type"], second["principal_id"]) == ("group", group.id)

    # Idempotent: nothing more to do, nothing more recorded.
    assert temporary_api.expire_temporary_grants(session) == 0
    assert len(_entries(session, "access.expired")) == 2


def test_the_expiry_job_is_registered_every_minute_and_recorded(session, monkeypatch):
    from app.jobs import job_name, run_recorded

    scheduler = BackgroundScheduler()
    temporary_api.register_expiry_job(scheduler)
    job = scheduler.get_job("temporary_access_expiry")
    assert job is not None
    assert job.trigger.interval.total_seconds() == 60
    assert job_name("temporary_access_expiry") == "Temporary access expiry"

    monkeypatch.setattr("app.db.engine", session.get_bind())
    monkeypatch.setattr("app.jobs._engine", lambda: session.get_bind())
    run_recorded("temporary_access_expiry", temporary_api.run_temporary_access_expiry, None)
    session.expire_all()
    record = session.get(JobRun, "temporary_access_expiry")
    assert record is not None and record.last_success_at is not None


# --- the user's own view ----------------------------------------------------------


def test_a_user_sees_their_groups_and_temporary_access(session, real_app, org):
    member = _user(session)
    other = _user(session)
    group = _group(session, members=[member], name=f"Support-{uuid.uuid4().hex[:6]}")
    _group(session, members=[other])
    own = _temporary(
        session,
        user=member,
        scope_type=ScopeType.source,
        scope_id=org["source"].id,
        caps=VIEW_DOWNLOAD,
        expires_at=utcnow() + timedelta(hours=1),
    )
    through_group = _temporary(
        session,
        group=group,
        scope_type=ScopeType.customer,
        scope_id=org["a"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=2),
    )
    _temporary(
        session,
        user=other,
        scope_type=ScopeType.customer,
        scope_id=org["b"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=1),
    )
    _temporary(
        session,
        user=member,
        scope_type=ScopeType.customer,
        scope_id=org["b"].id,
        caps=VIEW,
        expires_at=utcnow() - timedelta(hours=1),
    )

    mine = _client(session, member).get("/auth/me/access").json()
    assert mine["groups"] == [{"id": group.id, "name": group.name, "description": None}]
    assert [
        (row["id"], row["group_id"], row["group_name"], row["scope_name"], row["capabilities"])
        for row in mine["temporary_access"]
    ] == [
        (own.id, None, None, "app01", ["view", "download"]),
        (through_group.id, group.id, group.name, org["a"].name, ["view"]),
    ]
    assert mine["temporary_access"][0]["reason"] == "INC-1"


def test_my_access_needs_a_signed_in_user(session, real_app):
    assert TestClient(app).get("/auth/me/access").status_code == 401


# --- deleted scope -----------------------------------------------------------------


def test_deleting_the_scope_revokes_its_temporary_access(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    client = _client(session, admin)
    given = client.post(
        "/temporary-access", json=_body(ScopeType.source, org["source"].id, user=member)
    ).json()
    assert client.delete(f"/sources/{org['source'].id}").status_code == 204
    assert _rows(session) == []
    [revoked] = _entries(session, "access.revoked")
    assert revoked.target_id == given["id"]
    assert revoked.event_metadata["reason"] == "scope_deleted"
    assert revoked.event_metadata["grant_reason"] == "INC-42"


# --- the temporary_access_enabled switch --------------------------------------------


def _three_running(session, org, member, group, by):
    """Three running temporary grants (two to the member, one to their
    group) and one that has expired, not yet removed by the job."""
    hour = timedelta(hours=1)
    running = [
        _temporary(
            session,
            user=member,
            scope_type=ScopeType.source,
            scope_id=org["source"].id,
            caps=VIEW,
            expires_at=utcnow() + hour,
            by=by,
        ),
        _temporary(
            session,
            group=group,
            scope_type=ScopeType.customer,
            scope_id=org["a"].id,
            caps=VIEW_DOWNLOAD,
            expires_at=utcnow() + 2 * hour,
            by=by,
        ),
        _temporary(
            session,
            user=member,
            scope_type=ScopeType.customer,
            scope_id=org["b"].id,
            caps=VIEW,
            expires_at=utcnow() + 3 * hour,
            by=by,
        ),
    ]
    expired = _temporary(
        session,
        user=member,
        scope_type=ScopeType.folder,
        scope_id=org["folder"].id,
        caps=VIEW,
        expires_at=utcnow() - hour,
        by=by,
    )
    return running, expired


def test_temporary_access_is_off_by_default(session):
    assert system_settings.get_bool(session, "temporary_access_enabled") is False


def test_no_temporary_access_is_given_while_it_is_off(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    _set_enabled(session, False)
    client = _client(session, admin)

    answer = client.post(
        "/temporary-access", json=_body(ScopeType.customer, org["a"].id, user=member)
    )
    assert answer.status_code == 409, answer.text
    detail = answer.json()["detail"]
    assert detail["error_code"] == "temporary_access_disabled"
    assert "turned off" in detail["message"]
    assert _rows(session) == []
    assert _changes(session) == []
    [denied] = _entries(session, "access.denied")
    assert denied.user_id == admin.id
    assert denied.event_metadata == {
        "attempted": "POST /temporary-access",
        "reason": "temporary_access_disabled",
    }

    # Listing still answers, and nobody holds temporary access.
    listed = client.get("/temporary-access")
    assert listed.status_code == 200 and listed.json() == []
    assert _client(session, member).get("/auth/me/access").json()["temporary_access"] == []


def test_a_delegated_admin_is_refused_too_while_it_is_off(session, real_app, org):
    admin = _users_admin(session, org)
    member = _user(session)
    _set_enabled(session, False)
    answer = _client(session, admin).post(
        "/temporary-access", json=_body(ScopeType.customer, org["a"].id, user=member)
    )
    assert answer.status_code == 409
    assert _denials(session) == ["temporary_access_disabled"]


@pytest.mark.parametrize("picked", ["all", "some", "none", "left_out"])
def test_turning_it_off_revokes_the_grants_picked_and_keeps_the_others(
    session, real_app, org, picked
):
    admin = _user(session, super_admin=True)
    member = _user(session)
    group = _group(session, members=[member])
    running, expired = _three_running(session, org, member, group, admin)
    client = _client(session, admin)
    # The super admin sees every running grant before turning it off.
    assert [row["id"] for row in client.get("/temporary-access").json()] == [
        grant.id for grant in running
    ]

    revoke = {"all": running, "some": running[1:2], "none": [], "left_out": []}[picked]
    body = {"temporary_access_enabled": False}
    if picked != "left_out":
        # An expired grant and an id no temporary grant has are skipped.
        body["revoke_temporary_grant_ids"] = [g.id for g in revoke] + [expired.id, 999_999]
    answer = client.patch("/system-settings", json=body)
    assert answer.status_code == 200, answer.text
    assert answer.json()["temporary_access_enabled"] is False

    revoked_ids = {g.id for g in revoke}
    kept = [g for g in running if g.id not in revoked_ids]
    assert [row.id for row in _rows(session)] == sorted([g.id for g in kept] + [expired.id])
    revoked = _entries(session, "access.revoked")
    assert [row.target_id for row in revoked] == [g.id for g in revoke]
    for row, grant in zip(revoked, revoke, strict=True):
        assert row.user_id == admin.id
        assert row.target_type == "temporary_grant"
        expected = {**rbac.temporary_grant_metadata(grant), "reason": "feature_disabled"}
        assert {key: row.event_metadata.get(key) for key in expected} == expected
    [update] = _entries(session, "system_settings.update")
    assert update.event_metadata == {"temporary_access_enabled": {"old": True, "new": False}}
    # Revocations and the setting change land in one commit, before the entry
    # of the change.
    assert all(row.id < update.id for row in revoked)

    # The ones kept still give access, are listed and can be revoked; no new
    # one can be given.
    assert [row["id"] for row in client.get("/temporary-access").json()] == [g.id for g in kept]
    assert _can_view(session, member, org["source"]) == (running[0] in kept)
    mine = _client(session, member).get("/auth/me/access").json()["temporary_access"]
    assert [row["id"] for row in mine] == [g.id for g in kept]
    assert (
        client.post(
            "/temporary-access", json=_body(ScopeType.customer, org["a"].id, user=member)
        ).status_code
        == 409
    )
    for grant in kept:
        assert client.delete(f"/temporary-access/{grant.id}").status_code == 204
    assert [row.id for row in _rows(session)] == [expired.id]
    assert [row.event_metadata["reason"] for row in _entries(session, "access.revoked")] == [
        "feature_disabled"
    ] * len(revoke) + ["revoked"] * len(kept)


@pytest.mark.parametrize(
    ("enabled", "body"),
    [
        (True, {"revoke_temporary_grant_ids": []}),
        (True, {"temporary_access_enabled": True, "revoke_temporary_grant_ids": []}),
        (False, {"temporary_access_enabled": False, "revoke_temporary_grant_ids": []}),
        (False, {"temporary_access_enabled": True, "revoke_temporary_grant_ids": []}),
        (False, {"session_idle_minutes": 30, "revoke_temporary_grant_ids": []}),
    ],
)
def test_grants_to_revoke_are_only_taken_when_turning_it_off(session, real_app, org, enabled, body):
    admin = _user(session, super_admin=True)
    member = _user(session)
    grant = _temporary(
        session,
        user=member,
        scope_type=ScopeType.source,
        scope_id=org["source"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=1),
    )
    _set_enabled(session, enabled)
    body = {**body, "revoke_temporary_grant_ids": [grant.id]}
    answer = _client(session, admin).patch("/system-settings", json=body)
    assert answer.status_code == 422, answer.text
    assert [row.id for row in _rows(session)] == [grant.id]
    session.expire_all()
    assert system_settings.get_bool(session, "temporary_access_enabled") is enabled
    assert _entries(session, "system_settings.update") == []
    assert _entries(session, "access.revoked") == []


def test_turning_it_on_changes_only_the_setting(session, real_app, org):
    admin = _user(session, super_admin=True)
    member = _user(session)
    group = _group(session, members=[member])
    running, expired = _three_running(session, org, member, group, admin)
    _set_enabled(session, False)

    answer = _client(session, admin).patch(
        "/system-settings", json={"temporary_access_enabled": True}
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["temporary_access_enabled"] is True
    assert [row.id for row in _rows(session)] == [g.id for g in running] + [expired.id]
    assert _changes(session) == []
    [update] = _entries(session, "system_settings.update")
    assert update.event_metadata == {"temporary_access_enabled": {"old": False, "new": True}}


@pytest.mark.parametrize("start", [True, False])
def test_only_a_super_admin_turns_temporary_access_on_or_off(session, real_app, org, start):
    settings_admin = _user(
        session,
        capabilities=[GlobalCapability.manage_system_settings, GlobalCapability.manage_users],
    )
    member = _user(session)
    grant = _temporary(
        session,
        user=member,
        scope_type=ScopeType.source,
        scope_id=org["source"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=1),
    )
    _set_enabled(session, start)
    client = _client(session, settings_admin)

    body = {"temporary_access_enabled": not start}
    if start:
        body["revoke_temporary_grant_ids"] = [grant.id]
    answer = client.patch("/system-settings", json=body)
    assert answer.status_code == 403
    assert _denials(session) == ["temporary_access_changed"]
    session.expire_all()
    assert system_settings.get_bool(session, "temporary_access_enabled") is start
    assert [row.id for row in _rows(session)] == [grant.id]
    # Sending the value it already has changes nothing and is not refused.
    assert (
        client.patch("/system-settings", json={"temporary_access_enabled": start}).status_code
        == 200
    )


def test_turning_it_off_names_at_most_ten_thousand_grants(session, real_app, org):
    admin = _user(session, super_admin=True)
    _set_enabled(session, True)
    body = {"temporary_access_enabled": False, "revoke_temporary_grant_ids": list(range(10_001))}
    answer = _client(session, admin).patch("/system-settings", json=body)
    assert answer.status_code == 422, answer.text
    session.expire_all()
    assert system_settings.get_bool(session, "temporary_access_enabled") is True


def test_only_a_super_admin_gives_or_revokes_temporary_access_for_a_group_with_a_peer_admin(
    session, real_app, org
):
    """The peer-admin rule through a group: giving the group temporary
    access would change what the peer holds."""
    admin = _users_admin(session, org)
    peer = _users_admin(session, org, grants=[(ScopeType.customer, org["a"].id, VIEW)])
    group = _group(session, members=[peer])
    client = _client(session, admin)
    direct = _body(ScopeType.customer, org["a"].id, user=peer, caps=["download"])
    assert client.post("/temporary-access", json=direct).status_code == 403

    body = _body(ScopeType.customer, org["a"].id, group=group, caps=["download"])
    assert client.post("/temporary-access", json=body).status_code == 403
    grant = _temporary(
        session,
        group=group,
        scope_type=ScopeType.customer,
        scope_id=org["a"].id,
        caps=VIEW,
        expires_at=utcnow() + timedelta(hours=1),
    )
    assert client.delete(f"/temporary-access/{grant.id}").status_code == 403
    assert _denials(session) == ["peer_admin", "peer_admin", "peer_admin"]
    assert [row.id for row in _rows(session)] == [grant.id]

    boss = _client(session, _user(session, super_admin=True))
    assert boss.post("/temporary-access", json=body).status_code == 201
    assert boss.delete(f"/temporary-access/{grant.id}").status_code == 204
