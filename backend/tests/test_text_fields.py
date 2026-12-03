"""Control characters in the text fields of request bodies: refused with
422 (or 401 at sign-in) before anything reaches the database, where
PostgreSQL can't store NUL at all. Tab is allowed; line breaks only in
multi-line fields."""

import uuid

import pytest
from app.api.auth import session_cookie_name
from app.auth.models import Role, User
from app.auth.sessions import create_session
from app.db import get_session
from app.main import app
from app.models import Customer
from fastapi.testclient import TestClient

NUL = "\x00"
BELL = "\x07"
NEWLINE = "\n"
STRONG_PASSWORD = "Long-Enough-Passphrase-1234!"


@pytest.fixture()
def admin_client(session):
    app.dependency_overrides[get_session] = lambda: session
    role = Role(name=f"text-admin-{uuid.uuid4().hex}", is_super_admin=True)
    session.add(role)
    session.commit()
    admin = User(username=f"text-admin-{uuid.uuid4().hex}", role_id=role.id)
    session.add(admin)
    session.commit()
    _, token = create_session(session, admin, user_agent="pytest-agent")
    client = TestClient(app, raise_server_exceptions=False)
    client.cookies.set(session_cookie_name(), token)
    yield client, role
    app.dependency_overrides.pop(get_session, None)


@pytest.mark.parametrize("bad", [NUL, BELL, NEWLINE])
@pytest.mark.parametrize("field", ["username", "password"])
def test_sign_in_with_a_control_character_is_refused(session, field, bad):
    app.dependency_overrides[get_session] = lambda: session
    try:
        body = {"username": "someone", "password": "something"}
        body[field] = f"a{bad}b"
        response = TestClient(app, raise_server_exceptions=False).post("/auth/login", json=body)
    finally:
        app.dependency_overrides.pop(get_session, None)
    assert response.status_code in (401, 422), response.text
    assert f"a{bad}b" not in response.text


@pytest.mark.parametrize("bad", [NUL, BELL, NEWLINE])
def test_a_user_with_a_control_character_is_refused(admin_client, bad):
    client, role = admin_client
    for body in (
        {"username": f"a{bad}b", "password": STRONG_PASSWORD, "role_id": role.id},
        {"username": "plain-user", "password": f"{STRONG_PASSWORD}{bad}", "role_id": role.id},
        {
            "username": "plain-user",
            "password": STRONG_PASSWORD,
            "role_id": role.id,
            "display_name": f"a{bad}b",
        },
    ):
        response = client.post("/users", json=body)
        assert response.status_code == 422, response.text


def test_a_tab_in_a_password_is_allowed(admin_client):
    client, role = admin_client
    response = client.post(
        "/users",
        json={"username": "tab-user", "password": f"{STRONG_PASSWORD}\t", "role_id": role.id},
    )
    assert response.status_code == 201, response.text


@pytest.mark.parametrize("bad", [NUL, BELL])
def test_a_role_group_or_source_with_a_control_character_is_refused(admin_client, session, bad):
    client, _role = admin_client
    customer = Customer(name=f"Acme-{uuid.uuid4().hex[:6]}")
    session.add(customer)
    session.commit()
    assert client.post("/roles", json={"name": f"a{bad}b"}).status_code == 422
    assert client.post("/groups", json={"name": f"a{bad}b"}).status_code == 422
    group = {"name": "plain group", "description": f"a{bad}b"}
    assert client.post("/groups", json=group).status_code == 422
    source = {
        "name": f"a{bad}b",
        "customer_id": customer.id,
        "protocol": "ssh",
        "host": "app01.example.com",
        "base_path": "/var/log",
    }
    assert client.post("/sources", json=source).status_code == 422
    source = {**source, "name": "app01", "host": f"app01{bad}.example.com"}
    assert client.post("/sources", json=source).status_code == 422


def test_line_breaks_are_kept_in_a_description(admin_client):
    client, _role = admin_client
    response = client.post("/groups", json={"name": "two lines", "description": "one\ntwo"})
    assert response.status_code == 201, response.text
    assert response.json()["description"] == "one\ntwo"
    renamed = client.patch(f"/groups/{response.json()['id']}", json={"name": f"x{NEWLINE}y"})
    assert renamed.status_code == 422, renamed.text
