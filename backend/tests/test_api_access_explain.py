""" "Why can this user see X?" (#246, #247): GET /users/{id}/access/sources/{id}
(app/api/users.py, app/access_report.py `explain_source_access`). It says
which principal gives each capability, hides scopes above the caller's own
as the access report does, answers only about sources the caller reaches and
users they may see (the same 404, audited, otherwise), and decides exactly
as every request and the report decide."""

import random
import uuid
from datetime import timedelta

import pytest
from app import access_report
from app.api.auth import session_cookie_name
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
from app.auth.rbac import resolve_source_access
from app.auth.sessions import create_session
from app.db import get_session
from app.main import app
from app.models import Customer, Folder, Protocol, Source
from app.timeutils import utcnow
from fastapi.testclient import TestClient
from sqlmodel import select

ALL = [str(c) for c in Capability]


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


def _user(session, username, *, super_admin=False, capabilities=(), grants=(), **fields) -> User:
    role = _add(
        session,
        Role(
            name=f"role-{username}",
            is_super_admin=super_admin,
            global_capabilities=list(capabilities),
        ),
    )
    for scope_type, scope, caps in grants:
        session.add(
            RoleGrant(role_id=role.id, scope_type=scope_type, scope_id=scope.id, capabilities=caps)
        )
    session.commit()
    return _add(session, User(username=username, role_id=role.id, **fields))


def _client(session, user) -> TestClient:
    _, token = create_session(session, user, user_agent="pytest-agent")
    client = TestClient(app)
    client.cookies.set(session_cookie_name(), token)
    return client


def _denials(session) -> list[AuditLog]:
    session.expire_all()
    return list(
        session.exec(
            select(AuditLog).where(AuditLog.action == "access.denied").order_by(AuditLog.id)
        ).all()
    )


def _url(user, source) -> str:
    return f"/users/{user.id}/access/sources/{source.id}"


@pytest.fixture()
def org(session):
    """Acme with folders top > mid and a source in each, Beta with one
    source, and the system source. Alice holds something on acme-mid through
    each kind of principal: her role (folder top), the group Ops (source),
    her own grant (source) and a temporary grant (source)."""
    o = type("Org", (), {})()
    o.acme = _add(session, Customer(name="Acme"))
    o.beta = _add(session, Customer(name="Beta"))
    o.top = _add(session, Folder(name="Acme-Top", customer_id=o.acme.id))
    o.mid = _add(session, Folder(name="Acme-Mid", customer_id=o.acme.id, parent_folder_id=o.top.id))
    o.s_top = _source(session, "acme-top", customer=o.acme, folder=o.top)
    o.s_mid = _source(session, "acme-mid", customer=o.acme, folder=o.mid)
    o.s_beta = _source(session, "beta", customer=o.beta)
    o.s_system = _source(session, "PerchTail logs", is_system=True)

    o.root = _user(session, "root", super_admin=True)
    o.alice = _user(session, "alice", grants=[(ScopeType.folder, o.top, ["view"])])
    o.ops = _add(session, UserGroup(name="Ops"))
    session.add(UserGroupMember(group_id=o.ops.id, user_id=o.alice.id))
    session.add(
        GroupGrant(
            group_id=o.ops.id,
            scope_type=ScopeType.source,
            scope_id=o.s_mid.id,
            capabilities=["download"],
        )
    )
    session.add(
        UserGrant(
            user_id=o.alice.id,
            scope_type=ScopeType.source,
            scope_id=o.s_mid.id,
            capabilities=["manage_rules"],
        )
    )
    o.expires_at = (utcnow() + timedelta(hours=4)).replace(microsecond=0)
    o.temporary = _add(
        session,
        TemporaryGrant(
            user_id=o.alice.id,
            scope_type=ScopeType.source,
            scope_id=o.s_mid.id,
            capabilities=["run_now", "view"],
            expires_at=o.expires_at,
            reason="INC-7",
        ),
    )
    o.bob = _user(session, "bob", grants=[(ScopeType.folder, o.mid, ["view"])])
    o.nobody = _user(session, "nobody")
    o.reviewer = _user(
        session,
        "reviewer",
        capabilities=[GlobalCapability.view_access_report],
        grants=[(ScopeType.folder, o.mid, ["view"])],
    )
    o.manager = _user(
        session,
        "manager",
        capabilities=[GlobalCapability.manage_users],
        grants=[(ScopeType.folder, o.mid, ["view"])],
    )
    o.acme_manager = _user(
        session,
        "acme-manager",
        capabilities=[GlobalCapability.manage_users],
        grants=[(ScopeType.customer, o.acme, ALL)],
    )
    return o


def _by_capability(body) -> dict[str, list[tuple[str, str]]]:
    return {
        row["capability"]: [(v["principal_type"], v["principal_name"]) for v in row["via"]]
        for row in body["capabilities"]
    }


def test_a_super_admin_sees_which_principal_gives_each_capability(session, real_app, org):
    response = _client(session, org.root).get(_url(org.alice, org.s_mid))

    assert response.status_code == 200
    body = response.json()
    assert body["user"] == {"id": org.alice.id, "username": "alice", "display_name": None}
    assert (body["source"]["source_id"], body["source"]["folder_path"]) == (
        org.s_mid.id,
        ["Acme-Top", "Acme-Mid"],
    )
    assert _by_capability(body) == {
        "view": [("role", "role-alice"), ("temporary", "alice")],
        "download": [("group", "Ops")],
        "manage_rules": [("user", "alice")],
        "run_now": [("temporary", "alice")],
    }
    vias = {v["principal_type"]: v for v in body["via"]}
    assert (vias["role"]["scope_type"], vias["role"]["scope_name"]) == ("folder", "Acme-Top")
    assert vias["group"]["capabilities"] == ["download"]
    temporary = vias["temporary"]
    assert temporary["principal_id"] == org.temporary.id
    assert temporary["holder_type"] == "user"
    assert temporary["expires_at"] == org.expires_at.isoformat() + "Z"
    assert temporary["reason"] == "INC-7"
    assert temporary["capabilities"] == ["view", "run_now"]
    assert vias["role"]["expires_at"] is None and vias["role"]["reason"] is None
    # Only reads.
    assert _denials(session) == []


def test_a_super_admins_access_comes_from_their_role(session, real_app, org):
    body = _client(session, org.root).get(_url(org.root, org.s_system)).json()

    assert [row["capability"] for row in body["capabilities"]] == ALL
    assert all(
        [(v["principal_type"], v["scope_type"]) for v in row["via"]] == [("role", "super_admin")]
        for row in body["capabilities"]
    )


def test_a_reviewer_sees_it_within_their_scope_only(session, real_app, org):
    response = _client(session, org.reviewer).get(_url(org.alice, org.s_mid))

    assert response.status_code == 200
    body = response.json()
    assert (body["source"]["folder_path"], body["source"]["folder_path_truncated"]) == (
        ["Acme-Mid"],
        True,
    )
    role = next(v for v in body["via"] if v["principal_type"] == "role")
    assert (role["scope_type"], role["scope_id"], role["scope_name"], role["above_your_scope"]) == (
        "folder",
        None,
        None,
        True,
    )
    assert "Acme-Top" not in response.text
    # The same lines as the report the reviewer gets.
    report = access_report.build_report(session, org.reviewer)
    (line,) = [
        entry
        for user in report.users
        if user.id == org.alice.id
        for entry in user.access
        if entry.place.source_id == org.s_mid.id
    ]
    assert body["via"] == [via.as_dict() for via in line.via]
    assert [row["capability"] for row in body["capabilities"]] == [
        str(c) for c in line.capabilities
    ]


@pytest.mark.parametrize("source_name", ["s_top", "s_beta", "s_system"])
def test_a_source_outside_the_callers_reach_answers_as_a_missing_one(
    session, real_app, org, source_name
):
    response = _client(session, org.reviewer).get(_url(org.alice, getattr(org, source_name)))

    assert response.status_code == 404
    assert response.json() == {"detail": "Source not found"}
    (denied,) = _denials(session)
    assert denied.user_id == org.reviewer.id
    assert denied.event_metadata["reason"] == "source_out_of_reach"


def test_a_reviewer_asks_only_about_users_holding_something_there(session, real_app, org):
    client = _client(session, org.reviewer)
    assert client.get(_url(org.bob, org.s_mid)).status_code == 200

    # Nobody holds nothing on acme-mid: concealed like a missing user.
    response = client.get(_url(org.nobody, org.s_mid))
    assert (response.status_code, response.json()) == (404, {"detail": "User not found"})
    (denied,) = _denials(session)
    assert denied.event_metadata["reason"] == "user_beyond_authority"

    # An inactive user isn't in the report, nor here.
    org.bob.active = False
    session.add(org.bob)
    session.commit()
    assert client.get(_url(org.bob, org.s_mid)).status_code == 404


def test_an_admin_asks_only_about_users_within_their_authority(session, real_app, org):
    client = _client(session, org.manager)

    # Alice's role reaches above the manager's folder: beyond their authority.
    response = client.get(_url(org.alice, org.s_mid))
    assert (response.status_code, response.json()) == (404, {"detail": "User not found"})
    assert _denials(session)[-1].event_metadata["reason"] == "user_beyond_authority"

    # Within it, even with nothing on the source, or inactive: the Users page
    # lists them.
    for user in (org.bob, org.nobody):
        response = client.get(_url(user, org.s_mid))
        assert response.status_code == 200
    assert client.get(_url(org.nobody, org.s_mid)).json()["capabilities"] == []

    response = _client(session, org.acme_manager).get(_url(org.alice, org.s_mid))
    assert response.status_code == 200
    assert "temporary" in {v["principal_type"] for v in response.json()["via"]}


def test_a_missing_user_or_source_is_a_plain_404(session, real_app, org):
    client = _client(session, org.root)

    assert client.get(f"/users/999999/access/sources/{org.s_mid.id}").json() == {
        "detail": "User not found"
    }
    assert client.get(f"/users/{org.alice.id}/access/sources/999999").json() == {
        "detail": "Source not found"
    }
    assert _denials(session) == []


@pytest.mark.parametrize("source_name", ["s_beta", "missing"])
def test_a_source_outside_reach_doesnt_tell_which_users_exist(session, real_app, org, source_name):
    """The source is decided first: whether the user exists can't be told
    from a source outside the caller's reach, or one that isn't there."""
    client = _client(session, org.reviewer)
    source_id = getattr(org, source_name).id if source_name != "missing" else 999999

    existing = client.get(f"/users/{org.alice.id}/access/sources/{source_id}")
    missing = client.get(f"/users/999999/access/sources/{source_id}")

    assert (existing.status_code, existing.json()) == (404, {"detail": "Source not found"})
    assert (missing.status_code, missing.json()) == (existing.status_code, existing.json())
    reasons = [d.event_metadata["reason"] for d in _denials(session)]
    assert reasons == ([] if source_name == "missing" else ["source_out_of_reach"] * 2)


def _explains(session) -> list[AuditLog]:
    session.expire_all()
    return list(
        session.exec(
            select(AuditLog).where(AuditLog.action == "access_report.explain").order_by(AuditLog.id)
        ).all()
    )


def test_each_answer_is_audited_without_its_content(session, real_app, org):
    client = _client(session, org.reviewer)
    assert client.get(_url(org.alice, org.s_mid)).status_code == 200
    # Refusals are audited as such, not as answers.
    assert client.get(_url(org.nobody, org.s_mid)).status_code == 404
    assert client.get(_url(org.alice, org.s_beta)).status_code == 404

    (entry,) = _explains(session)
    assert (entry.user_id, entry.target_type, entry.target_id) == (
        org.reviewer.id,
        "user",
        org.alice.id,
    )
    assert entry.event_metadata["source_id"] == org.s_mid.id
    assert entry.event_metadata["source_name"] == "acme-mid"
    assert entry.event_metadata["target_name"] == "alice"
    assert not {"capabilities", "via"} & set(entry.event_metadata)


def test_a_reason_above_the_callers_scope_is_hidden(session, real_app, org):
    """A temporary grant on a folder above the reviewer's: its scope is
    hidden, and so is its reason, which may name it."""
    _add(
        session,
        TemporaryGrant(
            user_id=org.bob.id,
            scope_type=ScopeType.folder,
            scope_id=org.top.id,
            capabilities=["download"],
            expires_at=utcnow() + timedelta(hours=2),
            reason="Acme-Top audit",
        ),
    )

    response = _client(session, org.reviewer).get(_url(org.bob, org.s_mid))

    temporary = next(v for v in response.json()["via"] if v["principal_type"] == "temporary")
    assert (temporary["above_your_scope"], temporary["reason"]) == (True, None)
    assert "Acme-Top" not in response.text
    report = access_report.build_report(session, org.reviewer)
    csv_text = "".join(access_report.iter_csv(report, access_report.VIEW_USERS))
    assert "temporary (user bob)" in csv_text
    assert "Acme-Top" not in csv_text
    # A super admin sees it.
    root_body = _client(session, org.root).get(_url(org.bob, org.s_mid)).json()
    assert "Acme-Top audit" in {v["reason"] for v in root_body["via"]}


def test_a_delegated_reviewer_sees_only_groups_within_their_authority(session, real_app, org):
    # Ops gives download on acme-mid, which the reviewer doesn't hold;
    # Viewers gives only view there, which they do.
    viewers = _add(session, UserGroup(name="Viewers"))
    session.add(UserGroupMember(group_id=viewers.id, user_id=org.alice.id))
    session.add(
        GroupGrant(
            group_id=viewers.id,
            scope_type=ScopeType.source,
            scope_id=org.s_mid.id,
            capabilities=["view"],
        )
    )
    session.commit()

    def groups_of_alice(generator):
        report = access_report.build_report(session, generator)
        (alice,) = [user for user in report.users if user.id == org.alice.id]
        return [name for _, name in alice.groups]

    assert groups_of_alice(org.reviewer) == ["Viewers"]
    assert groups_of_alice(org.root) == ["Ops", "Viewers"]


@pytest.mark.parametrize(
    "capabilities", [[], [GlobalCapability.manage_roles], [GlobalCapability.manage_sso]]
)
def test_it_needs_manage_users_or_view_access_report(session, real_app, org, capabilities):
    user = _user(
        session,
        f"other-{uuid.uuid4().hex[:6]}",
        capabilities=capabilities,
        grants=[(ScopeType.customer, org.acme, ALL)],
    )

    response = _client(session, user).get(_url(org.alice, org.s_mid))

    assert (response.status_code, response.json()) == (403, {"detail": "Not permitted"})
    (denied,) = _denials(session)
    assert denied.event_metadata["reason"].startswith("missing_global_capability:")


def test_an_expired_temporary_grant_isnt_given_as_a_reason(session, real_app, org):
    org.temporary.expires_at = utcnow() - timedelta(minutes=1)
    session.add(org.temporary)
    session.commit()

    body = _client(session, org.root).get(_url(org.alice, org.s_mid)).json()

    assert "temporary" not in {v["principal_type"] for v in body["via"]}
    assert "run_now" not in {row["capability"] for row in body["capabilities"]}


# --- the same as every request and as the report, on random data -------------


def _random_org(session, rng: random.Random):
    customers = [_add(session, Customer(name=f"c{i}-{uuid.uuid4().hex[:4]}")) for i in range(2)]
    folders: list[Folder] = []
    for i in range(5):
        customer = rng.choice(customers)
        parents = [f for f in folders if f.customer_id == customer.id]
        parent = rng.choice(parents + [None]) if parents else None
        folders.append(
            _add(
                session,
                Folder(
                    name=f"f{i}",
                    customer_id=customer.id,
                    parent_folder_id=parent.id if parent else None,
                ),
            )
        )
    sources = []
    for i in range(7):
        folder = rng.choice(folders + [None])
        customer = (
            next(c for c in customers if c.id == folder.customer_id)
            if folder
            else rng.choice(customers)
        )
        sources.append(_source(session, f"s{i}", customer=customer, folder=folder))
    sources.append(_source(session, "PerchTail logs", is_system=True))
    scopes = (
        [(ScopeType.customer, c.id) for c in customers]
        + [(ScopeType.folder, f.id) for f in folders]
        + [(ScopeType.source, s.id) for s in sources[:-1]]
    )

    def caps():
        return [str(c) for c in Capability if rng.random() < 0.4]

    def grants(n):
        return {rng.choice(scopes): caps() for _ in range(n)}

    roles = []
    for i in range(3):
        role = _add(
            session,
            Role(
                name=f"r{i}-{uuid.uuid4().hex[:4]}",
                global_capabilities=[GlobalCapability.view_access_report] if i == 0 else [],
            ),
        )
        for (scope_type, scope_id), held in grants(rng.randint(0, 4)).items():
            session.add(
                RoleGrant(
                    role_id=role.id, scope_type=scope_type, scope_id=scope_id, capabilities=held
                )
            )
        roles.append(role)
    users = [
        _add(session, User(username=f"u{i}-{uuid.uuid4().hex[:4]}", role_id=rng.choice(roles).id))
        for i in range(6)
    ]
    groups = []
    for i in range(3):
        group = _add(session, UserGroup(name=f"g{i}-{uuid.uuid4().hex[:4]}"))
        for (scope_type, scope_id), held in grants(rng.randint(0, 3)).items():
            session.add(
                GroupGrant(
                    group_id=group.id, scope_type=scope_type, scope_id=scope_id, capabilities=held
                )
            )
        for user in users:
            if rng.random() < 0.4:
                session.add(UserGroupMember(group_id=group.id, user_id=user.id))
        groups.append(group)
    for user in users:
        for (scope_type, scope_id), held in grants(rng.randint(0, 2)).items():
            session.add(
                UserGrant(
                    user_id=user.id, scope_type=scope_type, scope_id=scope_id, capabilities=held
                )
            )
    for _ in range(4):
        scope_type, scope_id = rng.choice(scopes)
        to_group = rng.random() < 0.5
        session.add(
            TemporaryGrant(
                user_id=None if to_group else rng.choice(users).id,
                group_id=rng.choice(groups).id if to_group else None,
                scope_type=scope_type,
                scope_id=scope_id,
                capabilities=caps() or ["view"],
                expires_at=utcnow() + timedelta(hours=rng.choice([-1, 2])),
                reason="random",
            )
        )
    session.commit()
    return users, sources, roles


@pytest.mark.parametrize("seed", range(8))
def test_report_and_explanation_decide_as_every_request(session, seed):
    rng = random.Random(seed)
    users, sources, roles = _random_org(session, rng)
    root = _user(session, f"root-{seed}", super_admin=True)
    report = access_report.build_report(session, root)
    lines = {
        (user.id, entry.place.source_id): entry for user in report.users for entry in user.access
    }

    for user in users:
        for source in sources:
            expected = set(resolve_source_access(session, user, source).capabilities)
            line = lines.get((user.id, source.id))
            assert (set(line.capabilities) if line else set()) == expected, (user.id, source.id)
            explanation = access_report.explain_source_access(session, root, user, source.id)
            assert set(explanation.capabilities) == expected
            assert explanation.via == (line.via if line else ())
            for capability, vias in explanation.by_capability():
                assert vias, capability

    # A delegated reviewer (the first role has view_access_report): the same
    # lines, with the same scopes hidden, on the sources in their reach.
    reviewers = [user for user in users if user.role_id == roles[0].id]
    for reviewer in reviewers:
        report = access_report.build_report(session, reviewer)
        in_report = {place.source_id for place in report.sources}
        assert in_report == {
            s.id for s in sources if resolve_source_access(session, reviewer, s).capabilities
        }
        for user in report.users:
            model = session.get(User, user.id)
            for entry in user.access:
                explanation = access_report.explain_source_access(
                    session, reviewer, model, entry.place.source_id
                )
                assert explanation.in_scope
                assert explanation.capabilities == entry.capabilities
                assert explanation.via == entry.via
                assert explanation.place == entry.place
        for source in sources:
            if source.id not in in_report:
                assert not access_report.explain_source_access(
                    session, reviewer, users[0], source.id
                ).in_scope


def test_a_group_beyond_the_reviewers_authority_is_not_named(session, real_app, org):
    """Ops gives download, which the reviewer doesn't hold: in `via` it keeps
    its type, scope, capabilities and end, without its id or name, in the
    explanation and in the report alike."""
    _add(
        session,
        TemporaryGrant(
            group_id=org.ops.id,
            scope_type=ScopeType.source,
            scope_id=org.s_mid.id,
            capabilities=["download"],
            expires_at=org.expires_at,
            reason="INC-8",
        ),
    )
    for path in (_url(org.alice, org.s_mid), "/access-report"):
        response = _client(session, org.reviewer).get(path)
        assert response.status_code == 200, response.text
        assert '"Ops"' not in response.text

    body = _client(session, org.reviewer).get(_url(org.alice, org.s_mid)).json()
    group = next(v for v in body["via"] if v["principal_type"] == "group")
    assert (group["principal_id"], group["principal_name"]) == (None, None)
    assert (group["scope_type"], group["scope_id"], group["capabilities"]) == (
        "source",
        org.s_mid.id,
        ["download"],
    )
    temporary = next(
        v for v in body["via"] if v["principal_type"] == "temporary" and v["holder_type"] == "group"
    )
    assert (temporary["principal_id"], temporary["principal_name"]) == (None, None)
    assert temporary["expires_at"] is not None and temporary["capabilities"] == ["download"]

    # A super admin, and an admin whose authority covers the group, see it.
    for viewer in (org.root, org.acme_manager):
        shown = _client(session, viewer).get(_url(org.alice, org.s_mid)).json()
        group = next(v for v in shown["via"] if v["principal_type"] == "group")
        assert (group["principal_id"], group["principal_name"]) == (org.ops.id, "Ops")
