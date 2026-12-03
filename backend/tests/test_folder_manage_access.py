"""With create_source, adding a folder also needs manage_source where it
goes, and renaming, moving or deleting one also needs manage_source on it
(and, to move it, where it goes). A folder outside the role's reach answers
404, as if it didn't exist."""

import uuid

import pytest
from app.api.auth import get_current_active_user
from app.api.folders import CREATE_FOLDER_REFUSED, MANAGE_FOLDER_REFUSED
from app.api.folders import router as folders_router
from app.auth.models import Capability, GlobalCapability, Role, RoleGrant, ScopeType, User
from app.db import get_session
from app.models import Customer, Folder
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import select


def _role(session, *, is_super_admin=False, grants=()) -> Role:
    role = Role(
        name=f"role-{uuid.uuid4().hex}",
        is_super_admin=is_super_admin,
        global_capabilities=[] if is_super_admin else [GlobalCapability.create_source],
    )
    session.add(role)
    session.commit()
    session.refresh(role)
    for scope_type, scope_id, capabilities in grants:
        session.add(
            RoleGrant(
                role_id=role.id, scope_type=scope_type, scope_id=scope_id, capabilities=capabilities
            )
        )
    session.commit()
    return role


def _client(session, role: Role) -> TestClient:
    user = User(username=f"user-{uuid.uuid4().hex}", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)
    app = FastAPI()
    app.include_router(folders_router)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_active_user] = lambda: user
    return TestClient(app)


def _folder(session, customer, name, parent=None) -> Folder:
    folder = Folder(
        name=name, customer_id=customer.id, parent_folder_id=parent.id if parent else None
    )
    session.add(folder)
    session.commit()
    session.refresh(folder)
    return folder


@pytest.fixture()
def tree(session):
    """A customer with two top-level folders: X (to move) and Y (a target)."""
    customer = Customer(name="A")
    session.add(customer)
    session.commit()
    session.refresh(customer)
    return customer, _folder(session, customer, "X"), _folder(session, customer, "Y")


VIEW = [Capability.view]
MANAGE = [Capability.view, Capability.manage_source]


def _assert_refused(response):
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == MANAGE_FOLDER_REFUSED


def test_cannot_pull_a_folder_it_cannot_reach_under_one_it_can(session, tree):
    _, x, y = tree
    client = _client(session, _role(session, grants=[(ScopeType.folder, y.id, VIEW)]))

    # X is outside the role's reach: it answers as if it didn't exist.
    response = client.patch(f"/folders/{x.id}", json={"parent_folder_id": y.id})
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Folder not found"
    session.refresh(x)
    assert x.parent_folder_id is None


def test_moving_needs_manage_source_at_the_destination(session, tree):
    _, x, y = tree
    role = _role(session, grants=[(ScopeType.folder, x.id, MANAGE), (ScopeType.folder, y.id, VIEW)])
    client = _client(session, role)

    _assert_refused(
        client.patch(f"/folders/{x.id}", json={"name": "renamed", "parent_folder_id": y.id})
    )
    session.refresh(x)
    assert (x.parent_folder_id, x.name) == (None, "X")


def test_manage_source_on_folder_and_destination_allows_moving(session, tree):
    _, x, y = tree
    role = _role(
        session, grants=[(ScopeType.folder, x.id, MANAGE), (ScopeType.folder, y.id, MANAGE)]
    )
    client = _client(session, role)

    response = client.patch(f"/folders/{x.id}", json={"parent_folder_id": y.id})
    assert response.status_code == 200, response.text
    session.refresh(x)
    assert x.parent_folder_id == y.id


def test_moving_to_the_root_needs_manage_source_on_the_customer(session, tree):
    customer, x, y = tree
    child = _folder(session, customer, "child", parent=y)

    refused = _client(
        session,
        _role(
            session,
            grants=[(ScopeType.customer, customer.id, VIEW), (ScopeType.folder, y.id, MANAGE)],
        ),
    )
    _assert_refused(refused.patch(f"/folders/{child.id}", json={"parent_folder_id": None}))
    session.refresh(child)
    assert child.parent_folder_id == y.id

    allowed = _client(session, _role(session, grants=[(ScopeType.customer, customer.id, MANAGE)]))
    response = allowed.patch(f"/folders/{child.id}", json={"parent_folder_id": None})
    assert response.status_code == 200, response.text
    session.refresh(child)
    assert child.parent_folder_id is None


def test_destination_resolution_walks_the_target_folder_chain(session, tree):
    """The most specific grant wins: a view-only grant on a sub-folder refuses
    a move into it even under a customer-wide manage_source grant."""
    customer, x, y = tree
    locked = _folder(session, customer, "locked", parent=y)
    open_child = _folder(session, customer, "open", parent=y)
    role = _role(
        session,
        grants=[(ScopeType.customer, customer.id, MANAGE), (ScopeType.folder, locked.id, VIEW)],
    )
    client = _client(session, role)

    _assert_refused(client.patch(f"/folders/{x.id}", json={"parent_folder_id": locked.id}))
    moved = client.patch(f"/folders/{x.id}", json={"parent_folder_id": open_child.id})
    assert moved.status_code == 200, moved.text


FULL = [Capability.view, Capability.download, Capability.manage_source]


def test_a_move_cannot_widen_the_movers_access(session, tree):
    """With no grant of its own, a folder inherits from where it lands: a
    destination granting more than where it is now is refused, even with
    manage_source on both."""
    customer, x, y = tree
    role = _role(
        session,
        grants=[
            (ScopeType.customer, customer.id, [Capability.manage_source]),
            (ScopeType.folder, y.id, FULL),
        ],
    )
    client = _client(session, role)

    _assert_refused(client.patch(f"/folders/{x.id}", json={"parent_folder_id": y.id}))
    session.refresh(x)
    assert x.parent_folder_id is None


def test_a_move_to_the_same_or_less_access_is_allowed(session, tree):
    customer, x, y = tree
    same = _folder(session, customer, "same")
    role = _role(
        session,
        grants=[
            (ScopeType.customer, customer.id, FULL),
            (ScopeType.folder, y.id, [Capability.manage_source]),
            (ScopeType.folder, same.id, FULL),
        ],
    )
    client = _client(session, role)

    to_less = client.patch(f"/folders/{x.id}", json={"parent_folder_id": y.id})
    assert to_less.status_code == 200, to_less.text
    other = _folder(session, customer, "other")
    to_same = client.patch(f"/folders/{other.id}", json={"parent_folder_id": same.id})
    assert to_same.status_code == 200, to_same.text


def test_a_folder_with_its_own_grant_can_move_to_more_access(session, tree):
    """Its own grant keeps governing it, so the move changes nothing for the mover."""
    _, x, y = tree
    role = _role(
        session,
        grants=[
            (ScopeType.folder, x.id, [Capability.manage_source]),
            (ScopeType.folder, y.id, FULL),
        ],
    )
    client = _client(session, role)

    response = client.patch(f"/folders/{x.id}", json={"parent_folder_id": y.id})
    assert response.status_code == 200, response.text


def test_deleting_needs_manage_source_on_the_folder(session, tree):
    _, x, y = tree
    role = _role(session, grants=[(ScopeType.folder, x.id, VIEW), (ScopeType.folder, y.id, MANAGE)])
    client = _client(session, role)

    _assert_refused(client.delete(f"/folders/{x.id}"))
    assert session.get(Folder, x.id) is not None
    assert client.delete(f"/folders/{y.id}").status_code == 204


def test_renaming_needs_manage_source_on_the_folder(session, tree):
    customer, x, y = tree

    no_grant = _client(session, _role(session))
    assert no_grant.patch(f"/folders/{x.id}", json={"name": "renamed"}).status_code == 404

    view_only = _client(session, _role(session, grants=[(ScopeType.folder, x.id, VIEW)]))
    _assert_refused(view_only.patch(f"/folders/{x.id}", json={"name": "renamed"}))
    session.refresh(x)
    assert x.name == "X"

    # Resolution as usual: the customer grant reaches X, a narrower grant on
    # Y governs Y.
    role = _role(
        session,
        grants=[(ScopeType.customer, customer.id, MANAGE), (ScopeType.folder, y.id, VIEW)],
    )
    client = _client(session, role)
    response = client.patch(f"/folders/{x.id}", json={"name": "renamed"})
    assert response.status_code == 200, response.text
    _assert_refused(client.patch(f"/folders/{y.id}", json={"name": "renamed"}))
    # Naming the parent it already has is not a move.
    same = client.patch(f"/folders/{x.id}", json={"name": "again", "parent_folder_id": None})
    assert same.status_code == 200, same.text


def test_manage_rules_alone_no_longer_changes_folders(session, tree):
    """manage_rules governs the visibility rules only: it neither moves nor
    deletes a folder any more."""
    customer, x, y = tree
    rules_only = [Capability.view, Capability.manage_rules]
    role = _role(session, grants=[(ScopeType.customer, customer.id, rules_only)])
    client = _client(session, role)

    _assert_refused(client.patch(f"/folders/{x.id}", json={"parent_folder_id": y.id}))
    _assert_refused(client.delete(f"/folders/{x.id}"))
    refused = client.post("/folders", json={"name": "new", "customer_id": customer.id})
    assert refused.status_code == 403, refused.text


def test_adding_a_folder_needs_manage_source_where_it_goes(session, tree):
    customer, x, y = tree
    role = _role(
        session,
        grants=[(ScopeType.customer, customer.id, VIEW), (ScopeType.folder, y.id, MANAGE)],
    )
    client = _client(session, role)

    at_root = client.post("/folders", json={"name": "top", "customer_id": customer.id})
    assert at_root.status_code == 403, at_root.text
    assert at_root.json()["detail"] == CREATE_FOLDER_REFUSED
    under_x = client.post(
        "/folders", json={"name": "sub", "customer_id": customer.id, "parent_folder_id": x.id}
    )
    assert under_x.status_code == 403, under_x.text
    under_y = client.post(
        "/folders", json={"name": "sub", "customer_id": customer.id, "parent_folder_id": y.id}
    )
    assert under_y.status_code == 201, under_y.text
    assert session.exec(select(Folder).where(Folder.name == "top")).first() is None

    other = Customer(name="B")
    session.add(other)
    session.commit()
    session.refresh(other)
    # A customer outside the role's reach answers as if it didn't exist.
    elsewhere = client.post("/folders", json={"name": "b", "customer_id": other.id})
    assert elsewhere.status_code == 404, elsewhere.text

    allowed = _client(session, _role(session, grants=[(ScopeType.customer, customer.id, MANAGE)]))
    top = allowed.post("/folders", json={"name": "top", "customer_id": customer.id})
    assert top.status_code == 201, top.text


def test_super_admin_can_still_do_everything(session, tree):
    customer, x, y = tree
    client = _client(session, _role(session, is_super_admin=True))

    created = client.post("/folders", json={"name": "new", "customer_id": customer.id})
    assert created.status_code == 201, created.text
    assert client.patch(f"/folders/{x.id}", json={"parent_folder_id": y.id}).status_code == 200
    assert client.patch(f"/folders/{x.id}", json={"parent_folder_id": None}).status_code == 200
    assert client.delete(f"/folders/{x.id}").status_code == 204


def test_temporary_access_where_it_is_doesnt_justify_a_folder_move(session, tree):
    """As for a source: a temporary grant on the folder where it is now
    can't make up for what the destination adds."""
    from datetime import timedelta

    from app import system_settings
    from app.auth.models import TemporaryGrant
    from app.timeutils import utcnow

    system_settings.set_bool(session, "temporary_access_enabled", True)
    session.commit()
    customer, x, y = tree
    role = _role(
        session,
        grants=[
            (ScopeType.customer, customer.id, [Capability.manage_source]),
            (ScopeType.folder, y.id, FULL),
        ],
    )
    client = _client(session, role)
    user = session.exec(select(User).where(User.role_id == role.id)).one()
    session.add(
        TemporaryGrant(
            user_id=user.id,
            scope_type=ScopeType.folder,
            scope_id=x.id,
            capabilities=[Capability.view, Capability.download],
            expires_at=utcnow() + timedelta(hours=1),
            reason="INC-1",
        )
    )
    session.commit()

    _assert_refused(client.patch(f"/folders/{x.id}", json={"parent_folder_id": y.id}))
    session.refresh(x)
    assert x.parent_folder_id is None
