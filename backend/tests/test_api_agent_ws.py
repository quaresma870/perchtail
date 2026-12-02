import time
from collections import Counter

import pytest
from app.agent_registry import get_agent_registry
from app.api.agent_ws import _hash_token
from app.api.agent_ws import router as agent_ws_router
from app.db import get_session
from app.models import Protocol, Source
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect, WebSocketState


def _client(session) -> TestClient:
    app = FastAPI()
    app.include_router(agent_ws_router)
    app.dependency_overrides[get_session] = lambda: session
    return TestClient(app)


# The endpoint is given the test's own session, which the handshake uses from
# worker threads, one step after the other. A connection is registered before
# its last step (`_confirm_registration`) has run, so a test that touched the
# session, or opened a second connection, as soon as it saw the agent connected
# had two threads using one session at once. `_connected` waits for that last
# step too.
_REGISTERED: Counter = Counter()
_CONFIRMED: Counter = Counter()


@pytest.fixture(autouse=True)
def _count_handshakes(monkeypatch):
    from app.api import agent_ws

    _REGISTERED.clear()
    _CONFIRMED.clear()
    registry = get_agent_registry()
    register = registry.register
    confirm = agent_ws._confirm_registration

    def counting_register(source_id, *args, **kwargs):
        _REGISTERED[source_id] += 1
        return register(source_id, *args, **kwargs)

    def counting_confirm(session, source_id, *args, **kwargs):
        try:
            return confirm(session, source_id, *args, **kwargs)
        finally:
            _CONFIRMED[source_id] += 1

    monkeypatch.setattr(registry, "register", counting_register)
    monkeypatch.setattr(agent_ws, "_confirm_registration", counting_confirm)


def _connected(source_id: int, handshakes: int = 1) -> bool:
    """The agent is connected, at least `handshakes` connections of its
    source have registered in this test, and no handshake on it is still
    using the session."""
    return (
        get_agent_registry().is_connected(source_id)
        and _REGISTERED[source_id] >= handshakes
        and _CONFIRMED[source_id] >= _REGISTERED[source_id]
    )


def _agent_source(session, token: str, *, enabled: bool = True) -> Source:
    source = Source(
        name="agent01",
        protocol=Protocol.agent,
        host="agent01",
        base_path="/var/log/app",
        agent_token_hash=_hash_token(token),
        enabled=enabled,
    )
    session.add(source)
    session.commit()
    session.refresh(source)
    return source


def _wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_connect_without_token_is_rejected(session):
    _agent_source(session, "s3cret")
    client = _client(session)
    try:
        with client.websocket_connect("/agent/connect"):
            pass
        raised = False
    except WebSocketDisconnect:
        raised = True
    assert raised


def test_connect_with_wrong_token_is_rejected(session):
    _agent_source(session, "s3cret")
    client = _client(session)
    try:
        with client.websocket_connect(
            "/agent/connect", headers={"authorization": "Bearer wrong-token"}
        ):
            pass
        raised = False
    except WebSocketDisconnect:
        raised = True
    assert raised


def test_connect_when_source_disabled_is_rejected(session):
    _agent_source(session, "s3cret", enabled=False)
    client = _client(session)
    try:
        with client.websocket_connect("/agent/connect", headers={"authorization": "Bearer s3cret"}):
            pass
        raised = False
    except WebSocketDisconnect:
        raised = True
    assert raised


def test_valid_token_registers_connection_and_updates_last_seen(session):
    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    assert registry.is_connected(source.id) is False

    client = _client(session)
    with client.websocket_connect("/agent/connect", headers={"authorization": "Bearer s3cret"}):
        assert _wait_until(lambda: _connected(source.id))
        session.refresh(source)
        assert source.agent_last_seen_at is not None

    assert _wait_until(lambda: not registry.is_connected(source.id))


def test_reconnecting_agent_stays_connected_when_the_old_socket_closes(session):
    """Regression: the old socket's cleanup used to unregister the source
    unconditionally, removing the connection that had just replaced it."""
    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    client = _client(session)
    headers = {"authorization": "Bearer s3cret"}

    old = client.websocket_connect("/agent/connect", headers=headers)
    old.__enter__()
    assert _wait_until(lambda: _connected(source.id))
    with client.websocket_connect("/agent/connect", headers=headers):
        assert _wait_until(lambda: _connected(source.id, 2))
        old.__exit__(None, None, None)
        # Give the old connection's handler time to run its cleanup.
        time.sleep(0.2)
        assert registry.is_connected(source.id)
    assert _wait_until(lambda: not registry.is_connected(source.id))


def test_a_replaced_connection_is_audited_with_both_addresses(session):
    """A second connection with the token of a connected agent replaces the
    first (a legitimate reconnection, usually), and that is audited."""
    from app.auth.models import AuditLog
    from sqlmodel import select

    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    client = _client(session)
    headers = {"authorization": "Bearer s3cret"}

    with client.websocket_connect("/agent/connect", headers=headers):
        assert _wait_until(lambda: _connected(source.id))
        assert session.exec(select(AuditLog)).all() == []
        with client.websocket_connect("/agent/connect", headers=headers):
            assert _wait_until(lambda: _connected(source.id, 2))
            session.expire_all()
            assert (
                session.exec(
                    select(AuditLog).where(AuditLog.action == "agent.connection_replaced")
                ).first()
                is not None
            )
    assert _wait_until(lambda: not registry.is_connected(source.id))
    [entry] = session.exec(
        select(AuditLog).where(AuditLog.action == "agent.connection_replaced")
    ).all()
    assert (entry.user_id, entry.target_type, entry.target_id) == (None, "source", source.id)
    # The test client connects from "testclient" both times.
    assert entry.event_metadata["previous_address"] == "testclient"
    assert entry.event_metadata["address"] == "testclient"


def test_the_replaced_connection_is_closed_only_after_the_commit(session, monkeypatch):
    """Closing the old socket may wait on its peer; the audit row's write
    transaction (and SQLite's write lock) mustn't stay open meanwhile."""
    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    original_register = registry.register
    seen = []

    def register_watching_the_close(sid, websocket, features=frozenset(), address=None):
        replaced = original_register(sid, websocket, features, address)
        if replaced is not None:
            original_close = replaced.websocket.close

            async def close(*args, **kwargs):
                seen.append(session.in_transaction())
                await original_close(*args, **kwargs)

            replaced.websocket.close = close
        return replaced

    monkeypatch.setattr(registry, "register", register_watching_the_close)
    client = _client(session)
    headers = {"authorization": "Bearer s3cret"}
    with client.websocket_connect("/agent/connect", headers=headers):
        assert _wait_until(lambda: _connected(source.id))
        with client.websocket_connect("/agent/connect", headers=headers):
            assert _wait_until(lambda: seen)
    assert _wait_until(lambda: not registry.is_connected(source.id))
    assert seen == [False]


def _replaced_then_sends(session, send):
    """Connects an agent, replaces its connection with a second one, waits
    for the server to close the first, then has the first send something
    (as a message already on its way when the server closed it would be)
    and closes it, returning what `__exit__` raised, if anything: an error
    in the old connection's handler comes out there."""
    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    client = _client(session)
    headers = {"authorization": "Bearer s3cret"}
    old = client.websocket_connect("/agent/connect", headers=headers)
    old.__enter__()
    assert _wait_until(lambda: _connected(source.id))
    old_server_side = registry._connections[source.id].websocket
    raised = None
    with client.websocket_connect("/agent/connect", headers=headers):
        # Each TestClient socket runs on an event loop of its own, and a
        # close sent from the new one's loop doesn't wake a read already
        # waiting on the old one's: read only once the server closed it.
        assert _wait_until(lambda: old_server_side.application_state == WebSocketState.DISCONNECTED)
        while old.receive()["type"] != "websocket.close":
            pass  # a keepalive ping, if one was sent before the close
        send(old)
        try:
            old.__exit__(None, None, None)
        except Exception as exc:  # noqa: BLE001 - returned to the test
            raised = exc
        assert registry.is_connected(source.id)
    assert _wait_until(lambda: not registry.is_connected(source.id))
    return source, raised


def test_a_message_reaching_a_replaced_connection_ends_it_quietly(session):
    """Lab, 0.7.1-rc.1: after an upgrade from the portal, the old
    connection's receive loop read a message that was on its way when the
    new connection closed it, and its next read raised Starlette's
    WebSocketDisconnected, logged by uvicorn as an ASGI error with its
    traceback. It ends as a disconnect, with a DEBUG line."""
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        source, raised = _replaced_then_sends(session, lambda ws: ws.send_json({"type": "pong"}))
    assert raised is None
    assert {
        "event": "agent.receive_after_close",
        "log_level": "debug",
        "source_id": source.id,
    } in [{key: entry.get(key) for key in ("event", "log_level", "source_id")} for entry in logs]


def test_another_error_in_the_receive_loop_is_still_raised(session):
    """Only a read from a socket the server closed is quiet: invalid JSON
    still fails the handler as before."""
    _, raised = _replaced_then_sends(session, lambda ws: ws.send_text("not json"))
    assert isinstance(raised, ValueError)


def test_connect_records_the_os_the_agent_reports(session):
    """#189: rules for a Windows agent are matched case-insensitively, so
    the backend needs to know which OS the agent runs on."""
    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    client = _client(session)
    headers = {"authorization": "Bearer s3cret", "x-perchtail-agent-os": "Windows"}
    with client.websocket_connect("/agent/connect", headers=headers):
        assert _wait_until(lambda: _connected(source.id))
        session.refresh(source)
        assert source.agent_os == "windows"
    assert _wait_until(lambda: not registry.is_connected(source.id))

    # An older agent (no header) or a malformed value keeps what's known.
    for extra in ({}, {"x-perchtail-agent-os": "win dows; drop"}):
        with client.websocket_connect(
            "/agent/connect", headers={"authorization": "Bearer s3cret", **extra}
        ):
            assert _wait_until(lambda: _connected(source.id))
        assert _wait_until(lambda: not registry.is_connected(source.id))
        session.refresh(source)
        assert source.agent_os == "windows"


def test_a_streamed_fetch_through_the_endpoint_lands_in_the_destination(session, tmp_path):
    """#205 end to end: the backend asks for chunks, the agent's
    fetch_chunk messages go through the WebSocket endpoint into the file."""
    import asyncio
    import base64
    import threading

    from app.collectors import agent as agent_collector

    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    previous_loop = registry._loop
    content = b"first chunk|" + b"second chunk"
    destination = tmp_path / "fetched"
    errors: list[Exception] = []

    def fetch():
        try:
            agent_collector.fetch_file(source, "app.log", destination)
        except Exception as exc:  # noqa: BLE001 - reported by the assert below
            errors.append(exc)

    try:
        with _client(session) as client:
            registry.bind_loop(client.portal.call(asyncio.get_running_loop))
            with client.websocket_connect(
                "/agent/connect",
                headers={"authorization": "Bearer s3cret", "x-perchtail-agent-features": "links/1"},
            ) as ws:
                assert _wait_until(lambda: _connected(source.id))
                thread = threading.Thread(target=fetch)
                thread.start()

                command = ws.receive_json()
                assert command["type"] == "fetch" and command["path"] == "app.log"
                assert command["expect_real"] == "app.log"
                assert command["chunk_size"] == agent_collector.FETCH_CHUNK_BYTES
                for seq, part in enumerate([content[:12], content[12:]]):
                    ws.send_json(
                        {
                            "type": "fetch_chunk",
                            "id": command["id"],
                            "seq": seq,
                            "data_b64": base64.b64encode(part).decode(),
                        }
                    )
                ws.send_json(
                    {
                        "type": "fetch_result",
                        "id": command["id"],
                        "streamed": True,
                        "chunks": 2,
                        "size": len(content),
                    }
                )
                thread.join(timeout=5)
    finally:
        registry.bind_loop(previous_loop)

    assert errors == []
    assert destination.read_bytes() == content


def test_progress_messages_keep_a_slow_command_waiting_and_are_never_its_answer(session):
    """F5 (rc.3): an agent with progress/1 is asked for progress on a content
    command, and its progress messages keep the command waiting past the
    wait (scaled down here) without being taken for the answer."""
    import asyncio
    import threading

    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    previous_loop = registry._loop
    results: list = []

    def read():
        try:
            results.append(
                registry.send_command_sync(source.id, "read_range", timeout=0.4, path="app.log")
            )
        except Exception as exc:  # noqa: BLE001 - reported by the assert below
            results.append(exc)

    try:
        with _client(session) as client:
            registry.bind_loop(client.portal.call(asyncio.get_running_loop))
            with client.websocket_connect(
                "/agent/connect",
                headers={
                    "authorization": "Bearer s3cret",
                    "x-perchtail-agent-features": "links/1,progress/1",
                },
            ) as ws:
                assert _wait_until(lambda: _connected(source.id))
                thread = threading.Thread(target=read)
                thread.start()
                command = ws.receive_json()
                assert command["type"] == "read_range" and command["progress"] is True
                until = time.monotonic() + 1.0
                while time.monotonic() < until:
                    ws.send_json({"type": "progress", "id": command["id"]})
                    time.sleep(0.1)
                ws.send_json(
                    {"type": "read_range_result", "id": command["id"], "size": 0, "data_b64": ""}
                )
                thread.join(timeout=5)
    finally:
        registry.bind_loop(previous_loop)

    assert len(results) == 1 and isinstance(results[0], dict), results
    assert results[0]["type"] == "read_range_result"


def test_nothing_is_read_from_a_connected_agent_without_links(session, tmp_path):
    """An agent that doesn't say where links lead is never sent a content
    command: it must be updated first. Listing still works."""
    import asyncio

    from app.collectors import agent as agent_collector

    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    previous_loop = registry._loop
    try:
        with _client(session) as client:
            registry.bind_loop(client.portal.call(asyncio.get_running_loop))
            with client.websocket_connect(
                "/agent/connect",
                headers={
                    "authorization": "Bearer s3cret",
                    "x-perchtail-agent-features": "redaction/1",
                },
            ):
                assert _wait_until(lambda: _connected(source.id))
                with pytest.raises(agent_collector.AgentUpdateRequiredError):
                    agent_collector.fetch_file(source, "app.log", tmp_path / "fetched")
                with pytest.raises(agent_collector.AgentUpdateRequiredError):
                    agent_collector.read_range(source, "app.log", 0, 10)
                assert not (tmp_path / "fetched").exists()
                session.refresh(source)
                assert agent_collector.agent_update_required(source)
    finally:
        registry.bind_loop(previous_loop)


def test_connect_records_the_version_the_agent_reports(session):
    """#215: shown on the source page, with a warning when it's older than
    the server."""
    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    client = _client(session)
    headers = {"authorization": "Bearer s3cret", "x-perchtail-agent-version": "0.6.0"}
    with client.websocket_connect("/agent/connect", headers=headers):
        assert _wait_until(lambda: _connected(source.id))
        session.refresh(source)
        assert source.agent_version == "0.6.0"
    assert _wait_until(lambda: not registry.is_connected(source.id))

    # An agent older than 0.6 (no header), or a malformed value, clears it:
    # the source mustn't keep showing the version of the agent it replaced.
    for extra in ({}, {"x-perchtail-agent-version": "0.6.0; <script>"}):
        with client.websocket_connect(
            "/agent/connect", headers={"authorization": "Bearer s3cret", **extra}
        ):
            assert _wait_until(lambda: _connected(source.id))
            session.refresh(source)
            assert source.agent_version is None
        assert _wait_until(lambda: not registry.is_connected(source.id))


def test_connect_records_the_features_the_agent_announces(session):
    """#382, #249: an agent that redacts on its host says so; the live
    connection decides what it is sent, the source keeps it for the UI."""
    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    client = _client(session)
    headers = {
        "authorization": "Bearer s3cret",
        "x-perchtail-agent-features": "redaction/1, Bogus Feature, other/2",
    }
    with client.websocket_connect("/agent/connect", headers=headers):
        assert _wait_until(lambda: _connected(source.id))
        assert registry.features(source.id) == frozenset({"redaction/1", "other/2"})
        assert registry.redacts_on_host(source.id)
        session.refresh(source)
        assert source.agent_features == "other/2,redaction/1"
    assert _wait_until(lambda: not registry.is_connected(source.id))
    assert not registry.redacts_on_host(source.id)

    # An older agent announces nothing: it can't redact on the host.
    with client.websocket_connect("/agent/connect", headers={"authorization": "Bearer s3cret"}):
        assert _wait_until(lambda: _connected(source.id))
        assert not registry.redacts_on_host(source.id)
        session.refresh(source)
        assert source.agent_features is None
    assert _wait_until(lambda: not registry.is_connected(source.id))


def test_a_connected_agent_does_not_hold_a_database_connection(session):
    # The socket lives as long as the agent runs. Once the handshake is
    # committed, messages from the agent must not start a new transaction on
    # the request's session, or each agent keeps a pooled connection and a
    # few dozen of them exhaust the pool for everyone else.
    source = _agent_source(session, "s3cret")
    source_id = source.id
    registry = get_agent_registry()
    client = _client(session)
    with client.websocket_connect(
        "/agent/connect", headers={"authorization": "Bearer s3cret"}
    ) as ws:
        assert _wait_until(lambda: _connected(source_id))
        for n in range(3):
            ws.send_json({"type": "list_result", "id": f"stray-{n}", "entries": []})
        time.sleep(0.2)
        assert not session.in_transaction()
    assert _wait_until(lambda: not registry.is_connected(source_id))


def test_the_handshake_reads_and_writes_the_database_off_the_event_loop(session, monkeypatch):
    # Waiting for a pooled connection on the event loop would stop every
    # request, WebSocket and agent keepalive until one came free.
    import threading

    from app.api import agent_ws

    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    threads = {}
    original_lookup = agent_ws._agent_source
    original_connected = agent_ws.agent_connected
    original_register = registry.register

    def lookup(*args, **kwargs):
        threads["lookup"] = threading.get_ident()
        return original_lookup(*args, **kwargs)

    def connected(*args, **kwargs):
        threads["record"] = threading.get_ident()
        return original_connected(*args, **kwargs)

    def register(*args, **kwargs):
        threads["loop"] = threading.get_ident()
        return original_register(*args, **kwargs)

    monkeypatch.setattr(agent_ws, "_agent_source", lookup)
    monkeypatch.setattr(agent_ws, "agent_connected", connected)
    monkeypatch.setattr(registry, "register", register)
    client = _client(session)
    with client.websocket_connect("/agent/connect", headers={"authorization": "Bearer s3cret"}):
        assert _wait_until(lambda: _connected(source.id))
        assert _wait_until(lambda: "record" in threads)
    assert threads["lookup"] != threads["loop"]
    assert threads["record"] != threads["loop"]


def test_a_handshake_that_fails_to_record_leaves_nothing_registered(session, monkeypatch):
    from app.api import agent_ws

    source = _agent_source(session, "s3cret")
    source_id = source.id
    registry = get_agent_registry()
    registered = []
    original_register = registry.register

    def register(*args, **kwargs):
        registered.append(True)
        return original_register(*args, **kwargs)

    def no_connection(*args, **kwargs):
        raise TimeoutError("no database connection in time")

    monkeypatch.setattr(registry, "register", register)
    monkeypatch.setattr(agent_ws, "_confirm_registration", no_connection)
    client = _client(session)
    with pytest.raises(TimeoutError):
        with client.websocket_connect(
            "/agent/connect", headers={"authorization": "Bearer s3cret"}
        ) as ws:
            ws.receive_json()
    assert registered
    assert not registry.is_connected(source_id)


# --- the server closes the connection when the agent may no longer use it ---


def _admin_client(session):
    import uuid

    from app.api.auth import get_current_active_user
    from app.api.sources import router as sources_router
    from app.auth.models import Role, User

    role = Role(name=f"admin-{uuid.uuid4().hex}", is_super_admin=True)
    session.add(role)
    session.commit()
    admin = User(username=f"admin-{uuid.uuid4().hex[:8]}", role_id=role.id)
    session.add(admin)
    session.commit()
    session.refresh(admin)
    app = FastAPI()
    app.include_router(agent_ws_router)
    app.include_router(sources_router)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_active_user] = lambda: admin
    return TestClient(app)


def _connected_then(session, change, *, expect_closed=True):
    """Connects an agent, runs `change(client, source_id)` and returns
    whether the server closed the agent's socket, and how."""
    import asyncio

    source = _agent_source(session, "s3cret")
    source_id = source.id
    registry = get_agent_registry()
    previous_loop = registry._loop
    try:
        with _admin_client(session) as client:
            registry.bind_loop(client.portal.call(asyncio.get_running_loop))
            with client.websocket_connect(
                "/agent/connect", headers={"authorization": "Bearer s3cret"}
            ) as ws:
                assert _wait_until(lambda: _connected(source_id))
                change(client, source_id)
                if not expect_closed:
                    assert registry.is_connected(source_id)
                    return None
                assert not registry.is_connected(source_id)
                try:
                    ws.receive_json()
                except WebSocketDisconnect as exc:
                    return exc.code
                return None
    finally:
        registry.bind_loop(previous_loop)


def test_regenerating_the_token_closes_the_agent_connected_with_the_old_one(session):
    def regenerate(client, source_id):
        assert client.post(f"/sources/{source_id}/agent-token").status_code == 200

    assert _connected_then(session, regenerate) == 1008


def test_disabling_the_source_closes_its_agent_connection(session):
    def disable(client, source_id):
        response = client.patch(f"/sources/{source_id}", json={"enabled": False})
        assert response.status_code == 200

    assert _connected_then(session, disable) == 1008


def test_deleting_the_source_closes_its_agent_connection(session):
    def delete(client, source_id):
        assert client.delete(f"/sources/{source_id}").status_code == 204

    assert _connected_then(session, delete) == 1008


def test_other_changes_keep_the_agent_connected(session):
    def rename(client, source_id):
        response = client.patch(f"/sources/{source_id}", json={"name": "agent01-renamed"})
        assert response.status_code == 200

    _connected_then(session, rename, expect_closed=False)


def test_the_close_waits_for_the_commit(session):
    from app.agent_registry import disconnect_after_commit

    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    closed = []
    original = registry.disconnect
    registry.disconnect = lambda sid, reason: closed.append((sid, reason)) or True
    try:
        disconnect_after_commit(session, source.id, "source disabled")
        assert closed == []
        session.rollback()
        session.commit()
        assert closed == [(source.id, "source disabled")]
    finally:
        registry.disconnect = original


def test_a_token_regenerated_during_the_handshake_still_closes_the_connection(session, monkeypatch):
    # The admin's change lands after the token was checked but before the
    # socket registered, so its disconnect found nothing to close; the
    # check after registering has to catch it.
    from sqlalchemy import update

    source = _agent_source(session, "s3cret")
    source_id = source.id
    registry = get_agent_registry()
    original_register = registry.register
    registered = []

    def register_after_a_regeneration(sid, websocket, features=frozenset(), address=None):
        session.execute(
            update(Source).where(Source.id == sid).values(agent_token_hash=_hash_token("new"))
        )
        session.commit()
        registry.disconnect(sid, "agent token regenerated")  # finds nothing yet
        replaced = original_register(sid, websocket, features, address)
        registered.append(sid)
        return replaced

    monkeypatch.setattr(registry, "register", register_after_a_regeneration)
    client = _client(session)
    with client.websocket_connect(
        "/agent/connect", headers={"authorization": "Bearer s3cret"}
    ) as ws:
        assert _wait_until(lambda: registered)
        # Without the check it stays registered (and open) for good.
        assert _wait_until(lambda: not registry.is_connected(source_id))
        try:
            ws.receive_json()
            code = None
        except WebSocketDisconnect as exc:
            code = exc.code
    assert code == 1008


# --- keepalive (#333) ---------------------------------------------------------


def test_a_silent_agent_is_disconnected_and_its_socket_closed(session, monkeypatch):
    from app import agent_registry as registry_module

    monkeypatch.setattr(registry_module, "AGENT_PING_INTERVAL_SECONDS", 0.05)
    # Long enough after the ping interval that a slow runner still sends a
    # ping before the connection counts as dead.
    monkeypatch.setattr(registry_module, "AGENT_DEAD_AFTER_SECONDS", 1.5)
    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    client = _client(session)
    with client.websocket_connect(
        "/agent/connect", headers={"authorization": "Bearer s3cret"}
    ) as ws:
        assert _wait_until(lambda: _connected(source.id))
        # The server pings; this agent never answers.
        assert ws.receive_json()["type"] == "ping"
        assert _wait_until(lambda: not registry.is_connected(source.id), timeout=6)
        code = None
        try:
            while True:
                ws.receive_json()
        except WebSocketDisconnect as exc:
            code = exc.code
        assert code == 1001


def test_an_agent_that_answers_pings_stays_connected(session, monkeypatch):
    from app import agent_registry as registry_module

    monkeypatch.setattr(registry_module, "AGENT_PING_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(registry_module, "AGENT_DEAD_AFTER_SECONDS", 0.4)
    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    client = _client(session)
    with client.websocket_connect(
        "/agent/connect", headers={"authorization": "Bearer s3cret"}
    ) as ws:
        assert _wait_until(lambda: _connected(source.id))
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            ping = ws.receive_json()
            assert ping["type"] == "ping"
            ws.send_json({"type": "pong", "id": ping["id"]})
        assert registry.is_connected(source.id)
    assert _wait_until(lambda: not registry.is_connected(source.id))


# --- upgrades from the portal (#319) -------------------------------------------


def test_upgrade_progress_and_the_reconnect_reach_the_attempt(session):
    from app.agent_upgrades import begin_run
    from app.models import AgentUpgradeRun
    from app.version import APP_VERSION

    source = _agent_source(session, "s3cret")
    registry = get_agent_registry()
    client = _client(session)

    def status():
        session.expire_all()
        return session.get(AgentUpgradeRun, run_id).status

    headers = {"authorization": "Bearer s3cret", "x-perchtail-agent-version": "0.0.1"}
    with client.websocket_connect("/agent/connect", headers=headers) as ws:
        assert _wait_until(lambda: _connected(source.id))
        run = begin_run(session, source.id, "0.0.1", trigger="manual", user_id=None)
        run_id, command_id = run.id, run.command_id
        ws.send_json(
            {"type": "upgrade_progress", "id": command_id, "stage": "downloading", "detail": "x"}
        )
        assert _wait_until(lambda: status() == "downloading")
        ws.send_json({"type": "upgrade_progress", "id": command_id, "stage": "restarting"})
        assert _wait_until(lambda: status() == "restarting")
    assert _wait_until(lambda: not registry.is_connected(source.id))

    # The agent restarted into the new version and connects again.
    headers["x-perchtail-agent-version"] = APP_VERSION
    with client.websocket_connect("/agent/connect", headers=headers):
        assert _wait_until(lambda: _connected(source.id, 2))
        assert status() == "succeeded"


def _binaries(tmp_path, monkeypatch):
    from app.config import get_settings
    from app.version import APP_VERSION

    name = f"perchtail-agent-{APP_VERSION}-linux-amd64"
    (tmp_path / name).write_bytes(b"agent binary")
    (tmp_path / "SHA256SUMS").write_text(f"{'0' * 64}  {name}\n", encoding="utf-8")
    (tmp_path / "SHA256SUMS.sig").write_bytes(b"s" * 64)
    monkeypatch.setattr(get_settings(), "agent_binaries_dir", str(tmp_path))
    return name


def test_the_bundled_binaries_are_served_to_an_agent_with_its_token(session, tmp_path, monkeypatch):
    name = _binaries(tmp_path, monkeypatch)
    _agent_source(session, "s3cret")
    client = _client(session)
    auth = {"authorization": "Bearer s3cret"}
    response = client.get(f"/agent/binaries/{name}", headers=auth)
    assert response.status_code == 200
    assert response.content == b"agent binary"
    assert client.get("/agent/binaries/SHA256SUMS.sig", headers=auth).status_code == 200
    assert client.get("/agent/binaries/other-file", headers=auth).status_code == 404


def test_the_bundled_binaries_need_a_valid_agent_token(session, tmp_path, monkeypatch):
    name = _binaries(tmp_path, monkeypatch)
    _agent_source(session, "s3cret")
    disabled = Source(
        name="agent02",
        protocol=Protocol.agent,
        host="agent02",
        base_path="/var/log/app",
        agent_token_hash=_hash_token("disabled-token"),
        enabled=False,
    )
    session.add(disabled)
    session.commit()
    client = _client(session)
    assert client.get(f"/agent/binaries/{name}").status_code == 401
    for token in ("wrong", "disabled-token"):
        headers = {"authorization": f"Bearer {token}"}
        assert client.get(f"/agent/binaries/{name}", headers=headers).status_code == 401
