"""Scratch's disk filling up during a copy, an extraction, a redaction or a
rebuild, after ensure_room let it start: answered 507 `scratch_full`, like a
copy refused before it started, with a WARNING and no error in the log, and
nothing left in scratch. Any other OSError is handled as before."""

import errno
import io
import threading
import zipfile
from contextlib import contextmanager

import app.api.archive as archive_module
import app.api.errors as errors_module
import app.archives as archives_module
import pytest
from app.agent_registry import AgentError, AgentRegistry
from app.api.archive import router as archive_router
from app.api.auth import get_current_active_user
from app.api.errors import install as install_error_handlers
from app.auth.models import Role, User
from app.collectors.base import SourceError
from app.collectors.errors import translate_ssh, translated
from app.config import get_settings
from app.db import get_session
from app.models import PatternKind, Protocol, Rule, RuleType, Source
from app.scratch import get_scratch_store
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_agent_registry import (
    FakeWebSocket,
    _chunk,
    _end,
    _wait_until,
    loop_in_thread,  # noqa: F401 - a fixture
)
from tests.test_redaction_agent import agent_source  # noqa: F401 - a fixture
from tests.test_redaction_endpoints import SAMPLE, _enable_redaction

SAMPLE_BYTES = SAMPLE.encode()


def _disk_full(*_args, **_kwargs):
    raise OSError(errno.ENOSPC, "No space left on device")


class _Recorder:
    """Stands in for a module's structlog logger: structlog caches loggers
    on first use, so structlog.testing.capture_logs misses those already
    used earlier in the test session."""

    def __init__(self, events: list):
        self._events = events

    def __getattr__(self, level):
        def log(event, *args, **fields):
            self._events.append({"event": event, "log_level": level, **fields})

        return log


@contextmanager
def capture_logs():
    events: list = []
    modules = (errors_module, archive_module)
    saved = [module.logger for module in modules]
    for module in modules:
        module.logger = _Recorder(events)
    try:
        yield events
    finally:
        for module, logger in zip(modules, saved, strict=True):
            module.logger = logger


@pytest.fixture()
def scratch_store(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRATCH_DIR", str(tmp_path / "scratch"))
    get_settings.cache_clear()
    get_scratch_store.cache_clear()
    yield get_scratch_store()
    get_settings.cache_clear()
    get_scratch_store.cache_clear()


@pytest.fixture()
def local(session, tmp_path, scratch_store):
    """(client, source, folder): a local source over `folder` showing
    everything, used by a super admin, with the app's error handlers. An
    exception no handler answers is raised in the test, as it would reach
    the server's error log with its traceback."""
    folder = tmp_path / "logs"
    folder.mkdir()
    app = FastAPI()
    app.include_router(archive_router)
    install_error_handlers(app)
    app.dependency_overrides[get_session] = lambda: session
    role = Role(name="super", is_super_admin=True)
    session.add(role)
    session.commit()
    user = User(username="admin", role_id=role.id)
    session.add(user)
    source = Source(name="local", protocol=Protocol.local, host="localhost", base_path=str(folder))
    session.add(source)
    session.commit()
    session.add(
        Rule(
            source_id=source.id,
            order=0,
            type=RuleType.include,
            pattern="**/*",
            pattern_kind=PatternKind.glob,
        )
    )
    session.commit()
    app.dependency_overrides[get_current_active_user] = lambda: user
    return TestClient(app), source, folder


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buffer.getvalue()


def _files(store) -> list:
    return [p for p in store.root.rglob("*") if p.is_file()]


def _assert_disk_full(response, logs, store):
    assert response.status_code == 507, response.text
    assert response.json()["detail"]["error_code"] == "scratch_full"
    assert "disk ran out of space" in response.json()["detail"]["message"]
    assert _files(store) == []
    assert [e for e in logs if e["log_level"] in ("error", "critical")] == []
    [warning] = [e for e in logs if e["event"] == "scratch.disk_full"]
    assert warning["log_level"] == "warning"
    assert warning["errno"] == "ENOSPC"


def _open(client, source, path, **params):
    return client.get(f"/sources/{source.id}/open", params={"path": path, **params})


def _download(client, source, path, **params):
    return client.get(f"/sources/{source.id}/download", params={"path": path, **params})


# --- the server ---------------------------------------------------------------


def test_redacting_an_open_on_a_full_disk_answers_507(session, local, scratch_store, monkeypatch):
    client, source, folder = local
    (folder / "app.log").write_bytes(SAMPLE_BYTES)
    _enable_redaction(session)

    def redact_until_full(src, dst, *args, **kwargs):
        dst.write(b"partly redacted")
        _disk_full()

    monkeypatch.setattr(archive_module, "redact_stream", redact_until_full)
    with capture_logs() as logs:
        response = _open(client, source, "app.log")

    _assert_disk_full(response, logs, scratch_store)
    [warning] = [e for e in logs if e["event"] == "scratch.disk_full"]
    assert warning["source_id"] == str(source.id)
    assert warning["operation"] == "open_file"


def test_extracting_an_archive_member_on_a_full_disk_answers_507(local, scratch_store, monkeypatch):
    client, source, folder = local
    (folder / "bundle.zip").write_bytes(_zip({"app.log": SAMPLE_BYTES}))

    def extract_until_full(archive, filename, member, destination, limit):
        destination.write_bytes(b"part of the member")
        _disk_full()

    monkeypatch.setattr(archive_module, "extract_member", extract_until_full)
    with capture_logs() as logs:
        response = _download(client, source, "bundle.zip", member="app.log")

    _assert_disk_full(response, logs, scratch_store)


def test_redacting_a_member_for_a_download_on_a_full_disk_answers_507(
    session, local, scratch_store, monkeypatch
):
    client, source, folder = local
    import gzip

    (folder / "bundle.zip").write_bytes(_zip({"old.log.gz": gzip.compress(SAMPLE_BYTES)}))
    _enable_redaction(session)
    real = archive_module.Redactor

    class FillingRedactor(real):
        def feed(self, block):
            _disk_full()

    monkeypatch.setattr(archive_module, "Redactor", FillingRedactor)
    with capture_logs() as logs:
        response = _download(client, source, "bundle.zip", member="old.log.gz")

    _assert_disk_full(response, logs, scratch_store)


@pytest.mark.parametrize(
    ("name", "rebuilder"),
    [("bundle.zip", "_rebuild_zip"), ("bundle.tar.gz", "_rebuild_tar_gz")],
)
def test_rebuilding_an_archive_on_a_full_disk_answers_507(
    session, local, scratch_store, monkeypatch, name, rebuilder
):
    client, source, folder = local
    if name.endswith(".zip"):
        (folder / name).write_bytes(_zip({"app.log": SAMPLE_BYTES}))
    else:
        import tarfile

        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tf:
            info = tarfile.TarInfo("app.log")
            info.size = len(SAMPLE_BYTES)
            tf.addfile(info, io.BytesIO(SAMPLE_BYTES))
        (folder / name).write_bytes(buffer.getvalue())
    _enable_redaction(session)

    def rebuild_until_full(path, destination, *args, **kwargs):
        destination.write_bytes(b"half an archive")
        _disk_full()

    monkeypatch.setattr(archives_module, rebuilder, rebuild_until_full)
    with capture_logs() as logs:
        response = _download(client, source, name)

    _assert_disk_full(response, logs, scratch_store)


def test_another_os_error_is_still_a_server_error(session, local, scratch_store, monkeypatch):
    client, source, folder = local
    (folder / "app.log").write_bytes(SAMPLE_BYTES)
    _enable_redaction(session)

    def broken(*_args, **_kwargs):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(archive_module, "redact_stream", broken)
    with capture_logs() as logs:
        response = _open(TestClient(client.app, raise_server_exceptions=False), source, "app.log")

    assert response.status_code == 500
    assert [e for e in logs if e["event"] == "scratch.disk_full"] == []


def test_a_connector_leaves_a_full_disk_to_the_507():
    """A guard: no connector translation turns a full disk into an error of
    the source, so it reaches the 507 handler."""
    with pytest.raises(OSError) as raised, translated(translate_ssh):
        _disk_full()
    assert raised.value.errno == errno.ENOSPC
    assert not isinstance(raised.value, SourceError)
    # Any other OSError is translated as before.
    with pytest.raises(SourceError), translated(translate_ssh):
        raise OSError(errno.ECONNREFUSED, "Connection refused")


# --- push agents ----------------------------------------------------------------


def test_rebuilding_an_agents_archive_on_a_full_disk_answers_507(
    agent_source, scratch_store, monkeypatch  # noqa: F811
):
    client, source, agent = agent_source
    agent.files["bundle.zip"] = _zip({"app.log": SAMPLE_BYTES})

    def write_until_full(filename, destination, *args, **kwargs):
        destination.write_bytes(b"half an archive")
        _disk_full()

    monkeypatch.setattr(archive_module, "write_archive", write_until_full)
    with capture_logs() as logs:
        response = client.get(f"/sources/{source.id}/download", params={"path": "bundle.zip"})

    _assert_disk_full(response, logs, scratch_store)


@pytest.mark.parametrize(
    ("error", "expected"),
    [(errno.ENOSPC, OSError), (errno.EIO, AgentError)],
)
def test_a_chunk_the_server_cant_write_is_the_servers_disk_not_the_agent(
    loop_in_thread, error, expected  # noqa: F811
):
    """A full disk while a fetched chunk is written goes up as it is (507);
    any other write failure is still reported as the agent's stream failing."""
    registry = AgentRegistry()
    registry.bind_loop(loop_in_thread)
    ws = FakeWebSocket()
    registry.register(1, ws)

    class Sink:
        def write(self, data):
            raise OSError(error, "write failed")

    def agent():
        assert _wait_until(lambda: len(ws.sent) > 0)
        request_id = ws.sent[0]["id"]
        import asyncio

        asyncio.run_coroutine_threadsafe(
            registry.receive_chunk(1, _chunk(0, b"abcd")(request_id)), loop_in_thread
        ).result(timeout=2)
        loop_in_thread.call_soon_threadsafe(registry.resolve_response, 1, _end(1, 4)(request_id))

    thread = threading.Thread(target=agent)
    thread.start()
    try:
        with pytest.raises(Exception) as raised:
            registry.send_command_sync(
                1, "fetch", timeout=2, sink=Sink(), limit=None, path="big.log", chunk_size=4
            )
    finally:
        thread.join(timeout=5)
        registry.unregister(1)
    assert type(raised.value) is expected or (
        expected is AgentError and isinstance(raised.value, AgentError)
    )
    if expected is OSError:
        assert raised.value.errno == errno.ENOSPC
