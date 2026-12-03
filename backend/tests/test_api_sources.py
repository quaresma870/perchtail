import uuid
from datetime import timedelta

import pytest
from app.agent_registry import get_agent_registry
from app.api.auth import get_current_active_user
from app.api.sources import router as sources_router
from app.auth.models import AuditLog, Capability, Role, RoleGrant, ScopeType, User
from app.db import get_session
from app.models import Customer, Folder, PatternKind, Protocol, Rule, RuleType, Source
from app.timeutils import utcnow
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import select


def _make_user(session, *, is_super_admin=False, global_capabilities=None) -> User:
    role = Role(
        name=f"role-{is_super_admin}-{global_capabilities}-{uuid.uuid4().hex}",
        is_super_admin=is_super_admin,
        global_capabilities=global_capabilities or [],
    )
    session.add(role)
    session.commit()
    session.refresh(role)
    user = User(username=f"user-{role.id}@example.com", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def _make_customer(session, name="Northwind Telecom") -> Customer:
    customer = Customer(name=name)
    session.add(customer)
    session.commit()
    session.refresh(customer)
    return customer


@pytest.fixture()
def client_for(session):
    def _make(user):
        app = FastAPI()
        app.include_router(sources_router)
        app.dependency_overrides[get_session] = lambda: session
        app.dependency_overrides[get_current_active_user] = lambda: user
        return TestClient(app)

    return _make


@pytest.fixture()
def admin_client(session, client_for):
    return client_for(_make_user(session, is_super_admin=True))


def test_admin_can_create_source_with_credential(session, admin_client):
    customer = _make_customer(session)

    response = admin_client.post(
        "/sources",
        json={
            "name": "app01",
            "customer_id": customer.id,
            "protocol": "ssh",
            "host": "app01.example.com",
            "base_path": "/var/log/appname",
            "credential": {"username": "svc-perchtail", "password": "hunter2"},
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["has_credential"] is True
    assert "credential" not in body
    assert body["rule_count"] == 0


def test_plain_user_cannot_create_source(session, client_for):
    user = _make_user(session)
    client = client_for(user)
    response = client.post(
        "/sources",
        json={"name": "x", "protocol": "local", "host": "localhost", "base_path": "/tmp"},
    )
    assert response.status_code == 403


def test_folder_must_belong_to_given_customer(session, admin_client):
    customer_a = _make_customer(session, "A")
    customer_b = _make_customer(session, "B")
    folder = Folder(name="prod", customer_id=customer_a.id)
    session.add(folder)
    session.commit()
    session.refresh(folder)

    def create(customer_id):
        return admin_client.post(
            "/sources",
            json={
                "name": "x",
                "customer_id": customer_id,
                "folder_id": folder.id,
                "protocol": "local",
                "host": "localhost",
                "base_path": "/tmp",
            },
        )

    assert create(customer_b.id).status_code == 422
    # No customer with a folder would leave the source outside the folder's
    # customer, and its grants.
    assert create(None).status_code == 422
    assert session.exec(select(Source)).all() == []


def test_a_source_moved_into_a_folder_needs_the_folder_customer(session, admin_client):
    customer_a = _make_customer(session, "A")
    customer_b = _make_customer(session, "B")
    folder = Folder(name="prod", customer_id=customer_a.id)
    session.add(folder)
    session.commit()
    session.refresh(folder)
    created = admin_client.post(
        "/sources",
        json={
            "name": "x",
            "customer_id": customer_b.id,
            "protocol": "ssh",
            "host": "h",
            "base_path": "/var/log",
        },
    ).json()

    moved = admin_client.patch(f"/sources/{created['id']}", json={"folder_id": folder.id})
    assert moved.status_code == 422
    loose = admin_client.patch(
        f"/sources/{created['id']}", json={"customer_id": None, "folder_id": folder.id}
    )
    assert loose.status_code == 422
    ok = admin_client.patch(
        f"/sources/{created['id']}", json={"customer_id": customer_a.id, "folder_id": folder.id}
    )
    assert ok.status_code == 200
    assert (ok.json()["customer_id"], ok.json()["folder_id"]) == (customer_a.id, folder.id)


def test_list_sources_filtered_by_rbac(session, client_for):
    customer = _make_customer(session)
    visible = Source(
        name="visible",
        customer_id=customer.id,
        protocol=Protocol.ssh,
        host="h1",
        base_path="/var/log",
    )
    hidden = Source(
        name="hidden",
        customer_id=customer.id,
        protocol=Protocol.ssh,
        host="h2",
        base_path="/var/log",
    )
    session.add(visible)
    session.add(hidden)
    session.commit()
    session.refresh(visible)
    session.refresh(hidden)

    role = Role(name="viewer-role")
    session.add(role)
    session.commit()
    session.refresh(role)
    session.add(
        RoleGrant(
            role_id=role.id,
            scope_type=ScopeType.source,
            scope_id=visible.id,
            capabilities=[Capability.view],
        )
    )
    session.commit()
    user = User(username="viewer@example.com", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)

    client = client_for(user)
    response = client.get("/sources")
    assert response.status_code == 200
    names = {s["name"] for s in response.json()}
    assert names == {"visible"}


def test_system_source_never_listed_for_non_super_admin(session, client_for):
    system_source = Source(
        name="app logs",
        protocol=Protocol.local,
        host="localhost",
        base_path="/var/log/app",
        is_system=True,
    )
    session.add(system_source)
    session.commit()

    role = Role(name="regular")
    session.add(role)
    session.commit()
    session.refresh(role)
    user = User(username="reg@example.com", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)

    response = client_for(user).get("/sources")
    assert response.json() == []


def test_system_source_visible_to_super_admin(session, admin_client):
    system_source = Source(
        name="app logs",
        protocol=Protocol.local,
        host="localhost",
        base_path="/var/log/app",
        is_system=True,
    )
    session.add(system_source)
    session.commit()

    response = admin_client.get("/sources")
    assert any(s["is_system"] for s in response.json())


def test_system_source_cannot_be_updated_or_deleted(session, admin_client):
    system_source = Source(
        name="app logs",
        protocol=Protocol.local,
        host="localhost",
        base_path="/var/log/app",
        is_system=True,
    )
    session.add(system_source)
    session.commit()
    session.refresh(system_source)

    update = admin_client.patch(f"/sources/{system_source.id}", json={"name": "renamed"})
    assert update.status_code == 403

    delete = admin_client.delete(f"/sources/{system_source.id}")
    assert delete.status_code == 403


def test_update_source_and_rotate_credential(session, admin_client):
    customer = _make_customer(session)
    created = admin_client.post(
        "/sources",
        json={
            "name": "app01",
            "customer_id": customer.id,
            "protocol": "ssh",
            "host": "app01",
            "base_path": "/var/log",
        },
    ).json()

    response = admin_client.patch(
        f"/sources/{created['id']}",
        json={"host": "app01-new", "credential": {"username": "u", "password": "p"}},
    )
    assert response.status_code == 200
    assert response.json()["host"] == "app01-new"
    assert response.json()["has_credential"] is True


def test_get_single_source(session, admin_client):
    customer = _make_customer(session)
    created = admin_client.post(
        "/sources",
        json={
            "name": "app01",
            "customer_id": customer.id,
            "protocol": "ssh",
            "host": "app01",
            "base_path": "/var/log",
        },
    ).json()

    response = admin_client.get(f"/sources/{created['id']}")
    assert response.status_code == 200
    assert response.json()["name"] == "app01"


def test_get_single_source_denied_without_grant(session, client_for):
    customer = _make_customer(session)
    source = Source(
        name="app01", customer_id=customer.id, protocol=Protocol.ssh, host="h", base_path="/var/log"
    )
    session.add(source)
    session.commit()
    session.refresh(source)

    user = _make_user(session)
    response = client_for(user).get(f"/sources/{source.id}")
    missing = client_for(user).get(f"/sources/{source.id + 1000}")
    # Answered exactly like a source that doesn't exist.
    assert response.status_code == missing.status_code == 404
    assert response.json() == missing.json() == {"detail": "Source not found"}


def test_delete_source(session, admin_client):
    customer = _make_customer(session)
    created = admin_client.post(
        "/sources",
        json={
            "name": "app01",
            "customer_id": customer.id,
            "protocol": "ssh",
            "host": "app01",
            "base_path": "/var/log",
        },
    ).json()

    response = admin_client.delete(f"/sources/{created['id']}")
    assert response.status_code == 204
    assert admin_client.get("/sources").json() == []


def test_connection_check_reports_failure_for_unreachable_ssh(session, admin_client):
    customer = _make_customer(session)
    created = admin_client.post(
        "/sources",
        json={
            "name": "app01",
            "customer_id": customer.id,
            "protocol": "ssh",
            "host": "unreachable.invalid",
            "base_path": "/var/log",
            "credential": {"username": "u", "password": "p"},
        },
    ).json()

    response = admin_client.post(f"/sources/{created['id']}/check")
    assert response.status_code == 200
    assert response.json()["ok"] is False


def test_connection_check_succeeds_for_local(session, admin_client, tmp_path):
    customer = _make_customer(session)
    created = admin_client.post(
        "/sources",
        json={
            "name": "local-logs",
            "customer_id": customer.id,
            "protocol": "local",
            "host": "localhost",
            "base_path": str(tmp_path),
        },
    ).json()

    response = admin_client.post(f"/sources/{created['id']}/check")
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_rule_count_reflects_existing_rules(session, admin_client):
    customer = _make_customer(session)
    source = Source(
        name="app01", customer_id=customer.id, protocol=Protocol.ssh, host="h", base_path="/var/log"
    )
    session.add(source)
    session.commit()
    session.refresh(source)
    session.add(
        Rule(
            source_id=source.id,
            order=0,
            type=RuleType.include,
            pattern="**/*.log",
            pattern_kind=PatternKind.glob,
        )
    )
    session.commit()

    response = admin_client.get("/sources")
    assert response.json()[0]["rule_count"] == 1


def test_listing_sources_reads_the_database_the_same_number_of_times_however_many(
    session, client_for
):
    """The list (GET /sources, polled by every open Viewer) costs a fixed
    number of queries, not one per source: rule counts are read in one
    query and what the user holds on each source is resolved once."""
    customer = _make_customer(session)
    folder = Folder(name="eu", customer_id=customer.id)
    session.add(folder)
    role = Role(name="viewers")
    session.add(role)
    session.commit()
    session.add(
        RoleGrant(
            role_id=role.id,
            scope_type=ScopeType.folder,
            scope_id=folder.id,
            capabilities=[Capability.view, Capability.download],
        )
    )
    user = User(username="viewer@example.com", role_id=role.id)
    session.add(user)
    session.commit()

    def add_sources(count: int, rules: int) -> None:
        for _ in range(count):
            source = Source(
                name=f"app-{uuid.uuid4().hex[:8]}",
                customer_id=customer.id,
                folder_id=folder.id,
                protocol=Protocol.ssh,
                host="h",
                base_path="/var/log",
            )
            session.add(source)
            session.flush()
            for order in range(rules):
                session.add(
                    Rule(
                        source_id=source.id,
                        order=order,
                        type=RuleType.include,
                        pattern="**/*.log",
                        pattern_kind=PatternKind.glob,
                    )
                )
        session.commit()

    statements = []
    event.listen(
        session.get_bind(), "before_cursor_execute", lambda *args: statements.append(args[2])
    )
    client = client_for(user)

    def list_statements() -> tuple[int, list[dict]]:
        client.get("/sources")  # the first answer also loads the user's grants
        statements.clear()
        response = client.get("/sources")
        assert response.status_code == 200
        return len(statements), response.json()

    add_sources(2, rules=1)
    few, _ = list_statements()
    add_sources(25, rules=2)
    many, body = list_statements()

    assert many == few
    assert len(body) == 27
    assert sorted(s["rule_count"] for s in body) == [1] * 2 + [2] * 25
    assert {tuple(s["my_capabilities"]) for s in body} == {("view", "download")}
    assert {tuple(e["name"] for e in s["folder_path"]) for s in body} == {("eu",)}


def test_agent_connected_defaults_false_for_non_agent_source(session, admin_client):
    customer = _make_customer(session)
    created = admin_client.post(
        "/sources",
        json={
            "name": "app01",
            "customer_id": customer.id,
            "protocol": "ssh",
            "host": "app01",
            "base_path": "/var/log",
        },
    ).json()
    assert created["agent_connected"] is False
    assert created["agent_last_seen_at"] is None
    assert created["has_agent_token"] is False


def test_regenerate_agent_token_returns_plaintext_once(session, admin_client):
    customer = _make_customer(session)
    created = admin_client.post(
        "/sources",
        json={
            "name": "agent01",
            "customer_id": customer.id,
            "protocol": "agent",
            "host": "agent01",
            "base_path": "/var/log/app",
        },
    ).json()
    assert created["agent_connected"] is False
    assert created["has_agent_token"] is False

    response = admin_client.post(f"/sources/{created['id']}/agent-token")
    assert response.status_code == 200
    token = response.json()["token"]
    assert token

    source = session.get(Source, created["id"])
    assert source.agent_token_hash is not None

    refreshed = admin_client.get(f"/sources/{created['id']}").json()
    assert refreshed["has_agent_token"] is True
    assert source.agent_token_hash != token


def test_the_editor_checks_an_agent_base_path_as_the_import_does(session, admin_client):
    """An agent's base path goes through the same check as the import's
    (config_transfer, _validate_base_path): trimmed, and refused with
    control characters (422, as every text field of the request), so what
    the editor saves can be exported and imported again."""
    customer = _make_customer(session)
    payload = {
        "name": "agent01",
        "customer_id": customer.id,
        "protocol": "agent",
        "host": "agent01",
        "base_path": "/var/log\a",
    }
    refused = admin_client.post("/sources", json=payload)
    assert refused.status_code == 422
    assert "control characters" in refused.json()["detail"][0]["msg"]

    created = admin_client.post("/sources", json={**payload, "base_path": "  /var/log/app  "})
    assert created.status_code == 201, created.text
    assert created.json()["base_path"] == "/var/log/app"

    changed = admin_client.patch(
        f"/sources/{created.json()['id']}", json={"base_path": "/var/log/other\x1b"}
    )
    assert changed.status_code == 422
    assert "control characters" in changed.json()["detail"][0]["msg"]
    trimmed = admin_client.patch(
        f"/sources/{created.json()['id']}", json={"base_path": " /var/log/other "}
    )
    assert trimmed.status_code == 200, trimmed.text
    assert trimmed.json()["base_path"] == "/var/log/other"


def test_regenerate_agent_token_rejects_non_agent_protocol(session, admin_client):
    customer = _make_customer(session)
    created = admin_client.post(
        "/sources",
        json={
            "name": "app01",
            "customer_id": customer.id,
            "protocol": "ssh",
            "host": "app01",
            "base_path": "/var/log",
        },
    ).json()

    response = admin_client.post(f"/sources/{created['id']}/agent-token")
    assert response.status_code == 400


def test_regenerate_agent_token_requires_manage_capability(session, client_for):
    customer = _make_customer(session, "for-plain-user")
    source = Source(
        name="agent01",
        customer_id=customer.id,
        protocol=Protocol.agent,
        host="agent01",
        base_path="/var/log/app",
    )
    session.add(source)
    session.commit()
    session.refresh(source)

    user = _make_user(session)
    response = client_for(user).post(f"/sources/{source.id}/agent-token")
    assert response.status_code == 403


def test_agent_connected_reflects_registry_state(session, admin_client):
    customer = _make_customer(session)
    source = Source(
        name="agent01",
        customer_id=customer.id,
        protocol=Protocol.agent,
        host="agent01",
        base_path="/var/log/app",
    )
    session.add(source)
    session.commit()
    session.refresh(source)

    registry = get_agent_registry()
    registry.register(source.id, object())
    try:
        response = admin_client.get(f"/sources/{source.id}")
        assert response.json()["agent_connected"] is True
    finally:
        registry.unregister(source.id)

    response = admin_client.get(f"/sources/{source.id}")
    assert response.json()["agent_connected"] is False


def test_source_public_includes_customer_and_folder_names(session, admin_client):
    customer = _make_customer(session, "Acme Corp")
    folder = Folder(name="Production", customer_id=customer.id)
    session.add(folder)
    session.commit()
    session.refresh(folder)
    source = Source(
        name="app01",
        customer_id=customer.id,
        folder_id=folder.id,
        protocol=Protocol.ssh,
        host="h1",
        base_path="/var/log",
    )
    session.add(source)
    session.commit()
    session.refresh(source)

    response = admin_client.get(f"/sources/{source.id}")
    assert response.status_code == 200
    body = response.json()
    assert body["customer_name"] == "Acme Corp"
    assert body["folder_name"] == "Production"


def test_source_public_names_are_null_without_customer_or_folder(session, admin_client):
    source = Source(name="orphan", protocol=Protocol.local, host="localhost", base_path="/var/log")
    session.add(source)
    session.commit()
    session.refresh(source)

    response = admin_client.get(f"/sources/{source.id}")
    assert response.status_code == 200
    body = response.json()
    assert body["customer_name"] is None
    assert body["folder_name"] is None
    assert body["folder_path"] == []


def test_source_public_folder_path_is_root_to_leaf_for_nested_folders(session, admin_client):
    customer = _make_customer(session, "Acme Corp")
    grandparent = Folder(name="EU", customer_id=customer.id)
    session.add(grandparent)
    session.commit()
    session.refresh(grandparent)
    parent = Folder(name="Production", customer_id=customer.id, parent_folder_id=grandparent.id)
    session.add(parent)
    session.commit()
    session.refresh(parent)
    leaf = Folder(name="App1", customer_id=customer.id, parent_folder_id=parent.id)
    session.add(leaf)
    session.commit()
    session.refresh(leaf)
    source = Source(
        name="app01",
        customer_id=customer.id,
        folder_id=leaf.id,
        protocol=Protocol.ssh,
        host="h1",
        base_path="/var/log",
    )
    session.add(source)
    session.commit()
    session.refresh(source)

    response = admin_client.get(f"/sources/{source.id}")
    assert response.status_code == 200
    body = response.json()
    assert body["folder_name"] == "App1"
    assert [entry["name"] for entry in body["folder_path"]] == ["EU", "Production", "App1"]
    assert [entry["id"] for entry in body["folder_path"]] == [grandparent.id, parent.id, leaf.id]


def test_source_public_folder_path_is_single_entry_for_top_level_folder(session, admin_client):
    customer = _make_customer(session, "Acme Corp")
    folder = Folder(name="Production", customer_id=customer.id)
    session.add(folder)
    session.commit()
    session.refresh(folder)
    source = Source(
        name="app01",
        customer_id=customer.id,
        folder_id=folder.id,
        protocol=Protocol.ssh,
        host="h1",
        base_path="/var/log",
    )
    session.add(source)
    session.commit()
    session.refresh(source)

    response = admin_client.get(f"/sources/{source.id}")
    assert response.status_code == 200
    body = response.json()
    assert [entry["name"] for entry in body["folder_path"]] == ["Production"]


def _make_nested_folders(session, customer):
    """EU -> Production -> App1, three levels deep under `customer`."""
    grandparent = Folder(name="EU", customer_id=customer.id)
    session.add(grandparent)
    session.commit()
    session.refresh(grandparent)
    parent = Folder(name="Production", customer_id=customer.id, parent_folder_id=grandparent.id)
    session.add(parent)
    session.commit()
    session.refresh(parent)
    leaf = Folder(name="App1", customer_id=customer.id, parent_folder_id=parent.id)
    session.add(leaf)
    session.commit()
    session.refresh(leaf)
    return grandparent, parent, leaf


def test_folder_path_truncated_above_a_folder_scoped_grant(session, client_for):
    # A role granted only at "Production" (the middle folder) shouldn't
    # learn that "EU" (its ungranted ancestor) even exists -- the grant
    # authorizes Production and everything beneath it, not above it.
    customer = _make_customer(session, "Acme Corp")
    grandparent, parent, leaf = _make_nested_folders(session, customer)
    source = Source(
        name="app01",
        customer_id=customer.id,
        folder_id=leaf.id,
        protocol=Protocol.ssh,
        host="h1",
        base_path="/var/log",
    )
    session.add(source)
    session.commit()
    session.refresh(source)

    role = Role(name="folder-scoped-role")
    session.add(role)
    session.commit()
    session.refresh(role)
    session.add(
        RoleGrant(
            role_id=role.id,
            scope_type=ScopeType.folder,
            scope_id=parent.id,
            capabilities=[Capability.view],
        )
    )
    session.commit()
    user = User(username="folder-scoped@example.com", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)

    response = client_for(user).get(f"/sources/{source.id}")
    assert response.status_code == 200
    body = response.json()
    assert [entry["name"] for entry in body["folder_path"]] == ["Production", "App1"]


def test_folder_path_truncated_to_immediate_folder_for_source_scoped_grant(session, client_for):
    # A source-level exception grant says nothing about that source's
    # folder ancestry beyond the immediate folder it happens to sit in --
    # same information `folder_name` alone already exposed before
    # `folder_path` existed.
    customer = _make_customer(session, "Acme Corp")
    _grandparent, parent, leaf = _make_nested_folders(session, customer)
    source = Source(
        name="app01",
        customer_id=customer.id,
        folder_id=leaf.id,
        protocol=Protocol.ssh,
        host="h1",
        base_path="/var/log",
    )
    session.add(source)
    session.commit()
    session.refresh(source)

    role = Role(name="source-scoped-role")
    session.add(role)
    session.commit()
    session.refresh(role)
    session.add(
        RoleGrant(
            role_id=role.id,
            scope_type=ScopeType.source,
            scope_id=source.id,
            capabilities=[Capability.view],
        )
    )
    session.commit()
    user = User(username="source-scoped@example.com", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)

    response = client_for(user).get(f"/sources/{source.id}")
    assert response.status_code == 200
    body = response.json()
    assert [entry["name"] for entry in body["folder_path"]] == ["App1"]
    assert parent.name not in [entry["name"] for entry in body["folder_path"]]


def test_folder_path_not_truncated_for_customer_scoped_grant(session, client_for):
    # A customer-level grant already implies visibility into the whole
    # customer's structure, so the full ancestor chain is shown, same as
    # for a super-admin.
    customer = _make_customer(session, "Acme Corp")
    grandparent, parent, leaf = _make_nested_folders(session, customer)
    source = Source(
        name="app01",
        customer_id=customer.id,
        folder_id=leaf.id,
        protocol=Protocol.ssh,
        host="h1",
        base_path="/var/log",
    )
    session.add(source)
    session.commit()
    session.refresh(source)

    role = Role(name="customer-scoped-role")
    session.add(role)
    session.commit()
    session.refresh(role)
    session.add(
        RoleGrant(
            role_id=role.id,
            scope_type=ScopeType.customer,
            scope_id=customer.id,
            capabilities=[Capability.view],
        )
    )
    session.commit()
    user = User(username="customer-scoped@example.com", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)

    response = client_for(user).get(f"/sources/{source.id}")
    assert response.status_code == 200
    body = response.json()
    assert [entry["name"] for entry in body["folder_path"]] == ["EU", "Production", "App1"]


def test_recent_sources_orders_most_recent_first_and_dedupes(session, client_for):
    user = _make_user(session, is_super_admin=True)
    client = client_for(user)
    customer = _make_customer(session)
    source_a = Source(
        name="a", customer_id=customer.id, protocol=Protocol.ssh, host="ha", base_path="/var/log"
    )
    source_b = Source(
        name="b", customer_id=customer.id, protocol=Protocol.ssh, host="hb", base_path="/var/log"
    )
    session.add(source_a)
    session.add(source_b)
    session.commit()
    session.refresh(source_a)
    session.refresh(source_b)

    now = utcnow()
    # a opened first, then b, then a again -- each source's *most recent*
    # open should determine its position, and it should appear only once.
    session.add(
        AuditLog(
            user_id=user.id,
            action="source.open",
            target_type="source",
            target_id=source_a.id,
            timestamp=now - timedelta(minutes=10),
        )
    )
    session.add(
        AuditLog(
            user_id=user.id,
            action="source.open",
            target_type="source",
            target_id=source_b.id,
            timestamp=now - timedelta(minutes=5),
        )
    )
    session.add(
        AuditLog(
            user_id=user.id,
            action="source.open",
            target_type="source",
            target_id=source_a.id,
            timestamp=now,
        )
    )
    session.commit()

    response = client.get("/sources/recent")
    assert response.status_code == 200
    names = [s["name"] for s in response.json()]
    assert names == ["a", "b"]


def test_recent_sources_respects_limit(session, client_for):
    user = _make_user(session, is_super_admin=True)
    client = client_for(user)
    customer = _make_customer(session)
    sources = []
    for i in range(3):
        s = Source(
            name=f"s{i}",
            customer_id=customer.id,
            protocol=Protocol.ssh,
            host=f"h{i}",
            base_path="/var/log",
        )
        session.add(s)
        sources.append(s)
    session.commit()
    for s in sources:
        session.refresh(s)

    now = utcnow()
    for i, s in enumerate(sources):
        session.add(
            AuditLog(
                user_id=user.id,
                action="source.open",
                target_type="source",
                target_id=s.id,
                timestamp=now - timedelta(minutes=i),
            )
        )
    session.commit()

    response = client.get("/sources/recent", params={"limit": 2})
    assert response.status_code == 200
    assert len(response.json()) == 2


def test_recent_sources_excludes_source_no_longer_visible(session, client_for):
    # A non-super-admin user who opened a source in the past, then had their
    # grant on it revoked -- GET /sources/recent must not leak it back
    # through history even though the AuditLog row still exists.
    customer = _make_customer(session)
    source = Source(
        name="app01",
        customer_id=customer.id,
        protocol=Protocol.ssh,
        host="h1",
        base_path="/var/log",
    )
    session.add(source)
    session.commit()
    session.refresh(source)

    role = Role(name="viewer-role-recent")
    session.add(role)
    session.commit()
    session.refresh(role)
    user = User(username="viewer-recent@example.com", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)

    session.add(
        AuditLog(user_id=user.id, action="source.open", target_type="source", target_id=source.id)
    )
    session.commit()

    client = client_for(user)
    response = client.get("/sources/recent")
    assert response.status_code == 200
    assert response.json() == []


def test_deleting_a_source_leaves_an_audit_entry_that_names_it(session, admin_client):
    """#239: the entry must still say which source it was once it's gone."""
    from app.auth.models import AuditLog
    from sqlmodel import select

    customer = _make_customer(session)
    created = admin_client.post(
        "/sources",
        json={
            "name": "app01",
            "customer_id": customer.id,
            "protocol": "ssh",
            "host": "app01",
            "base_path": "/var/log",
        },
    ).json()
    assert admin_client.delete(f"/sources/{created['id']}").status_code == 204

    entry = session.exec(select(AuditLog).where(AuditLog.action == "source.delete")).one()
    assert entry.event_metadata == {"target_name": "app01", "target_context": customer.name}


def test_an_agent_older_than_the_server_is_flagged(session, admin_client, monkeypatch):
    """#215: the source page warns when the agent should be upgraded."""
    monkeypatch.setattr("app.api.sources.APP_VERSION", "0.6.0")
    customer = _make_customer(session)
    agent = Source(
        name="agent01",
        customer_id=customer.id,
        protocol=Protocol.agent,
        host="agent01",
        base_path="/var/log/app",
    )
    session.add(agent)
    session.commit()
    source_id = agent.id

    def flagged(version):
        source = session.get(Source, source_id)
        source.agent_version = version
        session.add(source)
        session.commit()
        body = admin_client.get(f"/sources/{source_id}").json()
        return body["agent_version"], body["agent_outdated"]

    assert flagged("0.5.3") == ("0.5.3", True)
    assert flagged("0.6.0") == ("0.6.0", False)
    assert flagged("dev") == ("dev", False)  # a local build isn't compared
    assert flagged(None) == (None, False)

    # Pre-releases: a beta is behind its final release, never the other way.
    assert flagged("0.6.0-beta.3") == ("0.6.0-beta.3", True)
    monkeypatch.setattr("app.api.sources.APP_VERSION", "0.7.0")
    assert flagged("0.7.0-beta.2") == ("0.7.0-beta.2", True)
    monkeypatch.setattr("app.api.sources.APP_VERSION", "0.7.0-beta.2")
    assert flagged("0.7.0") == ("0.7.0", False)
    assert flagged("0.7.0-beta.1") == ("0.7.0-beta.1", True)
    assert flagged("0.7.0-rc.1") == ("0.7.0-rc.1", False)


def test_sources_carry_their_status(session, admin_client):
    """#276: the explorer shows each source's reachability."""
    customer = _make_customer(session)
    remote = Source(
        name="web01", customer_id=customer.id, protocol=Protocol.ssh, host="web01", base_path="/x"
    )
    agent = Source(
        name="agent01", customer_id=customer.id, protocol=Protocol.agent, host="a", base_path="/x"
    )
    session.add_all([remote, agent])
    session.commit()

    body = admin_client.get(f"/sources/{remote.id}").json()
    assert (body["status"], body["status_message"]) == ("unknown", None)

    remote.status, remote.status_message = "failing", "The source isn't reachable"
    session.add(remote)
    session.commit()
    body = admin_client.get(f"/sources/{remote.id}").json()
    assert (body["status"], body["status_message"]) == ("failing", "The source isn't reachable")

    # An agent source's status is its live connection.
    body = admin_client.get(f"/sources/{agent.id}").json()
    assert (body["status"], body["status_message"]) == ("failing", "The agent isn't connected")


# --- bulk credential update and credential age (#248) -------------------------


def _ssh_source(admin_client, customer, name):
    return admin_client.post(
        "/sources",
        json={
            "name": name,
            "customer_id": customer.id,
            "protocol": "ssh",
            "host": f"{name}.example.com",
            "base_path": "/var/log",
            "credential": {"username": "svc", "password": "old-pass"},
        },
    ).json()


def test_creating_with_a_credential_records_when_it_was_set(session, admin_client):
    created = _ssh_source(admin_client, _make_customer(session), "app01")
    assert created["credential_updated_at"] is not None


def test_bulk_update_tests_each_source_and_applies_only_where_it_works(
    session, admin_client, monkeypatch, tmp_path
):
    from app.auth.models import AuditLog
    from app.collectors.base import SourceAuthError
    from app.crypto import decrypt_credential
    from sqlmodel import select

    customer = _make_customer(session)
    good = _ssh_source(admin_client, customer, "good01")
    bad = _ssh_source(admin_client, customer, "bad01")
    local = admin_client.post(
        "/sources",
        json={
            "name": "loc",
            "customer_id": customer.id,
            "protocol": "local",
            "host": "localhost",
            "base_path": str(tmp_path),
        },
    ).json()

    def fake_check(source, connector):
        assert decrypt_credential(source.credential_ref)["password"] == "new-pass"
        if source.host.startswith("bad01"):
            return [({"label": None}, SourceAuthError("denied"))]
        return []

    monkeypatch.setattr("app.api.sources.source_status.check", fake_check)
    response = admin_client.post(
        "/sources/credentials",
        json={
            "source_ids": [good["id"], bad["id"], local["id"], 999999],
            "credential": {"username": "svc", "password": "new-pass"},
        },
    )
    assert response.status_code == 200
    by_id = {r["source_id"]: r for r in response.json()}
    assert by_id[good["id"]]["status"] == "updated"
    assert by_id[bad["id"]]["status"] == "failed" and by_id[bad["id"]]["detail"]
    assert by_id[local["id"]]["status"] == "skipped"
    assert by_id[999999]["status"] == "skipped"

    session.expire_all()
    stored = {s.id: s for s in session.exec(select(Source)).all()}
    assert decrypt_credential(stored[good["id"]].credential_ref)["password"] == "new-pass"
    assert decrypt_credential(stored[bad["id"]].credential_ref)["password"] == "old-pass"
    # Each source keeps its own encrypted copy.
    assert stored[good["id"]].credential_ref != stored[bad["id"]].credential_ref
    events = session.exec(
        select(AuditLog).where(AuditLog.action == "source.credential_update")
    ).all()
    assert [e.target_id for e in events] == [good["id"]]
    assert "new-pass" not in str(events[0].event_metadata)


def test_bulk_update_without_testing_applies_to_every_credential_source(session, admin_client):
    customer = _make_customer(session)
    ids = [_ssh_source(admin_client, customer, n)["id"] for n in ("a01", "b01")]
    response = admin_client.post(
        "/sources/credentials",
        json={
            "source_ids": ids,
            "credential": {"username": "svc", "private_key": "KEY"},
            "test_first": False,
        },
    )
    assert [r["status"] for r in response.json()] == ["updated", "updated"]


def test_bulk_update_needs_a_secret_and_the_manage_capability(session, admin_client, client_for):
    customer = _make_customer(session)
    source_id = _ssh_source(admin_client, customer, "c01")["id"]
    no_secret = admin_client.post(
        "/sources/credentials",
        json={"source_ids": [source_id], "credential": {"username": "svc"}},
    )
    assert no_secret.status_code == 400
    viewer = client_for(_make_user(session, is_super_admin=False))
    forbidden = viewer.post(
        "/sources/credentials",
        json={"source_ids": [source_id], "credential": {"username": "svc", "password": "x"}},
    )
    assert forbidden.status_code == 403


def _encrypted_private_key() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    return (
        ed25519.Ed25519PrivateKey.generate()
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.BestAvailableEncryption(b"secret"),
        )
        .decode()
    )


ENCRYPTED_KEY_DETAIL = (
    "Encrypted SSH private keys aren't supported; provide the key without a passphrase"
)


def test_saving_an_encrypted_private_key_is_refused(session, admin_client):
    customer = _make_customer(session)
    credential = {"username": "svc", "private_key": _encrypted_private_key()}

    created = admin_client.post(
        "/sources",
        json={
            "name": "enc01",
            "customer_id": customer.id,
            "protocol": "ssh",
            "host": "enc01.example.com",
            "base_path": "/var/log",
            "credential": credential,
        },
    )
    existing = _ssh_source(admin_client, customer, "enc02")
    updated = admin_client.patch(f"/sources/{existing['id']}", json={"credential": credential})
    bulk = admin_client.post(
        "/sources/credentials",
        json={"source_ids": [existing["id"]], "credential": credential, "test_first": False},
    )

    for response in (created, updated, bulk):
        assert response.status_code == 400
        assert response.json()["detail"] == ENCRYPTED_KEY_DETAIL
    assert session.exec(select(Source).where(Source.name == "enc01")).first() is None


def test_testing_a_new_credential_never_records_status_on_the_real_source(
    session, admin_client, monkeypatch
):
    customer = _make_customer(session)
    source = _ssh_source(admin_client, customer, "d01")
    recorded = []
    monkeypatch.setattr(
        "app.source_status.record", lambda source_id, ok, message=None: recorded.append(source_id)
    )

    def fake_check(trial, connector):
        assert trial.id is None
        from app import source_status

        source_status.record(trial.id, False, "denied")
        return []

    monkeypatch.setattr("app.api.sources.source_status.check", fake_check)
    admin_client.post(
        "/sources/credentials",
        json={"source_ids": [source["id"]], "credential": {"username": "svc", "password": "x"}},
    )
    assert source["id"] not in recorded


def test_a_new_smb_source_requires_signing_and_can_ask_for_encryption(session, admin_client):
    customer = _make_customer(session)
    base = {"customer_id": customer.id, "protocol": "smb", "host": "fs01", "base_path": "Logs"}

    plain = admin_client.post("/sources", json={**base, "name": "fs01"}).json()
    assert (plain["smb_require_signing"], plain["smb_encrypt"]) == (True, False)

    encrypted = admin_client.post(
        "/sources", json={**base, "name": "fs02", "smb_encrypt": True}
    ).json()
    assert encrypted["smb_encrypt"] is True


def test_smb_options_are_refused_on_other_protocols(session, admin_client):
    customer = _make_customer(session)
    response = admin_client.post(
        "/sources",
        json={
            "name": "web01",
            "customer_id": customer.id,
            "protocol": "ssh",
            "host": "web01",
            "base_path": "/var/log",
            "smb_require_signing": False,
        },
    )
    assert response.status_code == 400


def test_turning_smb_signing_off_is_audited(session, admin_client):
    customer = _make_customer(session)
    created = admin_client.post(
        "/sources",
        json={
            "name": "fs01",
            "customer_id": customer.id,
            "protocol": "smb",
            "host": "fs01",
            "base_path": "Logs",
        },
    ).json()

    response = admin_client.patch(f"/sources/{created['id']}", json={"smb_require_signing": False})
    assert response.status_code == 200
    assert response.json()["smb_require_signing"] is False
    entry = session.exec(
        select(AuditLog).where(AuditLog.action == "source.update").order_by(AuditLog.id.desc())
    ).first()
    assert entry.event_metadata["changes"]["smb_require_signing"] == {"from": True, "to": False}


def test_bulk_update_tests_an_smb_source_with_its_own_signing_options(
    session, admin_client, monkeypatch
):
    customer = _make_customer(session)
    created = admin_client.post(
        "/sources",
        json={
            "name": "fs01",
            "customer_id": customer.id,
            "protocol": "smb",
            "host": "fs01",
            "base_path": "Logs",
            "smb_require_signing": False,
            "smb_encrypt": True,
            "credential": {"username": "svc", "password": "old-pass"},
        },
    ).json()
    seen = []

    def fake_check(source, connector):
        seen.append((source.smb_require_signing, source.smb_encrypt))
        return []

    monkeypatch.setattr("app.api.sources.source_status.check", fake_check)
    response = admin_client.post(
        "/sources/credentials",
        json={"source_ids": [created["id"]], "credential": {"username": "svc", "password": "x"}},
    )
    assert response.json()[0]["status"] == "updated"
    assert seen == [(False, True)]
