"""A request never holds a database connection while a source is read, nor
while its answer is sent: on a pool of one connection, a sign-in check runs
while a slow source keeps another request waiting. And a pool that is truly
full answers 503 database_busy, not 500."""

import base64
import hashlib
import os
import threading
from contextlib import contextmanager

import pytest
from app import system_settings
from app.agent_registry import get_agent_registry
from app.api.agent_ws import router as agent_ws_router
from app.api.archive import router as archive_router
from app.api.auth import SESSION_COOKIE_NAME
from app.api.auth import router as auth_router
from app.api.errors import install as install_error_handlers
from app.api.files import router as files_router
from app.api.monitoring import _require_monitoring_bearer_token
from app.api.monitoring import router as monitoring_router
from app.api.sources import router as sources_router
from app.auth.models import AuditLog, Role, User
from app.auth.sessions import create_session
from app.collectors.base import (
    DirEntry,
    DirListing,
    SourceNotAFileError,
    SourceUnreachableError,
)
from app.collectors.registry import CONNECTORS
from app.config import get_settings, normalize_database_url
from app.db import get_session
from app.models import PatternKind, Protocol, RedactionRule, Rule, RuleType, Source
from app.monitoring_access import require_monitoring_network
from app.name_index_store import ensure_name_index_schema
from app.redaction_rules import seed_builtin_redaction_rules
from app.scratch import get_scratch_store
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel, select
from structlog.testing import capture_logs

from tests.test_agent_archives_on_host import PlainAgent
from tests.test_redaction_agent import _zip_bytes

TEST_DATABASE_URL = normalize_database_url(os.environ.get("TEST_DATABASE_URL", ""))
CONTENT = b"hello\nworld\n"


class BlockingConnector:
    """An SSH-like connector whose `block_on` call waits on `release` once
    it has set `entered`; every other call answers at once."""

    RANGED_READS = False

    def __init__(self, block_on: str | None):
        self.block_on = block_on
        self.entered = threading.Event()
        self.release = threading.Event()

    def _maybe_block(self, name: str) -> None:
        if name == self.block_on:
            self.entered.set()
            assert self.release.wait(20), "the test never released the connector"

    def list_directory(self, source, rules, path=""):
        self._maybe_block("list_directory")
        prefix = f"{path}/" if path else ""
        return DirListing(
            [DirEntry(name="app.log", path=f"{prefix}app.log", is_dir=False, size=len(CONTENT))]
        )

    def fetch_file(self, source, path, destination, rules=None):
        self._maybe_block("fetch_file")
        with open(destination, "wb") as out:
            out.write(CONTENT)

    def read_range(self, source, path, offset, length, head_bytes, rules=None):
        self._maybe_block("read_range")
        return len(CONTENT), CONTENT[:head_bytes], CONTENT[offset : offset + length]


@pytest.fixture()
def engine(tmp_path, request):
    """A database whose pool has one connection, waited for 2 seconds: a
    request holding it while a source is read leaves every other request
    waiting for it."""
    if TEST_DATABASE_URL:
        url = request.getfixturevalue("empty_postgres_url")
        options = {}
    else:
        url = f"sqlite:///{tmp_path / 'pool.db'}"
        options = {"connect_args": {"check_same_thread": False}}
    engine = create_engine(url, pool_size=1, max_overflow=0, pool_timeout=2, **options)
    SQLModel.metadata.create_all(engine)
    ensure_name_index_schema(engine)
    yield engine
    engine.dispose()


class _PoolAtResponseStart:
    """Notes how many connections are out of the pool when each response
    starts, before its body is sent."""

    def __init__(self, app, engine, seen: list[int]):
        self.app = app
        self.engine = engine
        self.seen = seen

    async def __call__(self, scope, receive, send):
        async def noting(message):
            # /auth/me, which runs alongside, isn't what is looked at.
            if message["type"] == "http.response.start" and scope["path"] != "/auth/me":
                self.seen.append(self.engine.pool.checkedout())
            await send(message)

        await self.app(scope, receive, noting)


@pytest.fixture()
def api(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("SCRATCH_DIR", str(tmp_path / "scratch"))
    get_settings.cache_clear()
    get_scratch_store.cache_clear()
    app = FastAPI()
    for router in (
        archive_router,
        auth_router,
        files_router,
        sources_router,
        agent_ws_router,
        monitoring_router,
    ):
        app.include_router(router)
    install_error_handlers(app)
    # /monitoring/health without its token and network checks, so its own
    # database work is the first the request does.
    app.dependency_overrides[require_monitoring_network] = lambda: None
    app.dependency_overrides[_require_monitoring_bearer_token] = lambda: None
    seen: list[int] = []
    app.add_middleware(_PoolAtResponseStart, engine=engine, seen=seen)

    def request_session():
        # As in the app: a session of its own per request.
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = request_session
    with Session(engine) as session:
        role = Role(name="admins", is_super_admin=True)
        session.add(role)
        session.commit()
        user = User(username="admin@example.com", role_id=role.id)
        session.add(user)
        source = Source(
            name="app01",
            protocol=Protocol.ssh,
            host="app01.example.com",
            base_path="/var/log/app",
            credential_ref="encrypted",
        )
        session.add(source)
        session.commit()
        session.add(
            Rule(
                source_id=source.id,
                order=0,
                type=RuleType.include,
                pattern="**",
                pattern_kind=PatternKind.glob,
            )
        )
        session.commit()
        _, token = create_session(session, user)
        source_id = source.id
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, token)
    yield client, source_id, seen
    get_settings.cache_clear()
    get_scratch_store.cache_clear()


def _enable_redaction(engine) -> None:
    with Session(engine) as session:
        seed_builtin_redaction_rules(session)
        for rule in session.exec(select(RedactionRule)).all():
            rule.enabled = True
            session.add(rule)
        system_settings.set_bool(session, "redaction_enabled", True)
        system_settings.set_bool(session, "redaction_downloads", True)
        session.commit()


@contextmanager
def _connector(monkeypatch, block_on: str | None):
    connector = BlockingConnector(block_on)
    monkeypatch.setitem(CONNECTORS, Protocol.ssh, connector)
    try:
        yield connector
    finally:
        connector.release.set()


def _actions(engine) -> list[str]:
    with Session(engine) as session:
        return [row.action for row in session.exec(select(AuditLog).order_by(AuditLog.id)).all()]


# (name, connector call that blocks, method, URL under the source or the API,
# JSON body, redacted, the audit entry it leaves)
CASES = [
    ("browse root", "list_directory", "GET", "browse", None, False, "source.open"),
    ("browse folder", "list_directory", "GET", "browse?path=logs", None, False, "source.browse"),
    ("open", "fetch_file", "GET", "open?path=app.log", None, False, "file.open"),
    ("open redacted", "fetch_file", "GET", "open?path=app.log", None, True, "file.open"),
    ("follow", "read_range", "GET", "follow?path=app.log&offset=0", None, False, "file.follow"),
    (
        "follow redacted",
        "read_range",
        "GET",
        "follow?path=app.log&offset=0",
        None,
        True,
        "file.follow",
    ),
    ("download", "fetch_file", "GET", "download?path=app.log", None, False, "file.download"),
    (
        "download redacted",
        "fetch_file",
        "GET",
        "download?path=app.log",
        None,
        True,
        "file.download",
    ),
    ("zip listing", "list_directory", "GET", "download-zip", None, False, "folder.download"),
    ("zip streaming", "fetch_file", "GET", "download-zip", None, False, "folder.download"),
    (
        "zip redacted listing",
        "list_directory",
        "GET",
        "download-zip",
        None,
        True,
        "folder.download",
    ),
    ("zip redacted streaming", "fetch_file", "GET", "download-zip", None, True, "folder.download"),
    ("connection check", "list_directory", "POST", "check", None, False, None),
    (
        "folder picker",
        "list_directory",
        "POST",
        "/sources/pick-folder",
        {"path": ""},
        False,
        "source.pick_folder",
    ),
    (
        "bulk credential test",
        "list_directory",
        "POST",
        "/sources/credentials",
        {"credential": {"username": "svc", "password": "Unrelated-Horse-9"}},
        False,
        "source.credential_update",
    ),
]


@pytest.mark.parametrize(
    "block_on, method, url, body, redacted, action",
    [case[1:] for case in CASES],
    ids=[case[0] for case in CASES],
)
def test_no_connection_is_held_while_the_source_is_read(
    api, engine, monkeypatch, block_on, method, url, body, redacted, action
):
    client, source_id, seen = api
    if redacted:
        _enable_redaction(engine)
    if url.startswith("/"):
        body = dict(body)
        if "credentials" in url:
            body["source_ids"] = [source_id]
        else:
            body["source_id"] = source_id
    else:
        url = f"/sources/{source_id}/{url}"
    answers = {}
    with _connector(monkeypatch, block_on) as connector:

        def call():
            answers["slow"] = client.request(method, url, json=body)

        slow = threading.Thread(target=call)
        slow.start()
        try:
            assert connector.entered.wait(10), "the request never reached the connector"
            # The slow request waits on the source without a connection, so
            # the only one in the pool is free for everyone else.
            assert engine.pool.checkedout() == 0
            me = client.get("/auth/me")
            assert me.status_code == 200, me.text
        finally:
            connector.release.set()
            slow.join(20)
    assert answers["slow"].status_code == 200, answers["slow"].text
    if action is not None:
        assert action in _actions(engine)
    # And none was out when its answer started to be sent.
    assert seen == [0]


@pytest.mark.parametrize("redacted", [False, True], ids=["plain", "redacted"])
@pytest.mark.parametrize(
    "url",
    [
        "browse?path=logs",
        "open?path=app.log",
        "follow?path=app.log&offset=0",
        "download?path=app.log",
        "download-zip",
    ],
)
def test_no_connection_is_held_while_the_answer_is_sent(api, engine, monkeypatch, url, redacted):
    client, source_id, seen = api
    if redacted:
        _enable_redaction(engine)
    with _connector(monkeypatch, None):
        answer = client.get(f"/sources/{source_id}/{url}")
    assert answer.status_code == 200, answer.text
    assert seen == [0]


def test_the_file_name_search_holds_no_connection_while_it_answers(api, engine):
    client, _source_id, seen = api
    with Session(engine) as session:
        system_settings.set_bool(session, "name_index_enabled", True)
        session.commit()
    answer = client.get("/files", params={"q": "app"})
    assert answer.status_code == 200, answer.text
    assert [s["source_id"] for s in answer.json()["sources"]] == [_source_id]
    assert seen == [0]
    assert "files.search" in _actions(engine)


def test_an_alert_pass_holds_no_connection_while_it_reads_the_sources(
    engine, tmp_path, monkeypatch
):
    # Two sources, so the second one's reads come after the first one's
    # positions were saved.
    from app.alerts import run_alert_pass
    from app.collectors import local
    from app.crypto import encrypt_secret
    from app.models import Alert, FileNameEntry
    from app.timeutils import utcnow

    monkeypatch.setattr("app.alerts.post_webhook", lambda *a, **k: None)
    with Session(engine) as session:
        system_settings.set_bool(session, "alerts_enabled", True)
        role = Role(name="alerting", is_super_admin=True, global_capabilities=["manage_alerts"])
        session.add(role)
        session.commit()
        user = User(username="owner", role_id=role.id)
        session.add(user)
        session.commit()
        for name in ("one", "two"):
            base = tmp_path / name
            base.mkdir()
            (base / "app.log").write_text("")
            source = Source(
                name=name, protocol=Protocol.local, host="localhost", base_path=str(base)
            )
            session.add(source)
            session.commit()
            session.add(
                Rule(
                    source_id=source.id,
                    order=0,
                    type=RuleType.include,
                    pattern="**",
                    pattern_kind=PatternKind.glob,
                )
            )
            session.add(
                FileNameEntry(source_id=source.id, path="app.log", size=0, seen_at=utcnow())
            )
        session.add(
            Alert(
                user_id=user.id,
                name="refusals",
                query="refused",
                webhook_url_encrypted=encrypt_secret("https://example.com/hook"),
                created_at=utcnow(),
            )
        )
        session.commit()
    run_alert_pass(engine, force=True)  # positions start at the ends
    for name in ("one", "two"):
        with open(tmp_path / name / "app.log", "a") as log:
            log.write("connection refused\n")

    out_while_reading = []
    for name in ("list_directory", "read_range"):
        original = getattr(local, name)

        def noting(*args, _original=original, **kwargs):
            out_while_reading.append(engine.pool.checkedout())
            return _original(*args, **kwargs)

        monkeypatch.setattr(local, name, noting)
    stats = run_alert_pass(engine, force=True)
    assert stats.hits == 2
    assert out_while_reading and set(out_while_reading) == {0}


def test_an_agent_upgrade_holds_no_connection_while_the_agent_answers(engine, monkeypatch):
    from app import agent_upgrades

    with Session(engine) as session:
        source = Source(
            name="agent01", protocol=Protocol.agent, host="agent01", base_path="/var/log"
        )
        session.add(source)
        session.commit()
        targets = [(source.id, "0.6.0")]
        out_while_waiting = []

        def send_upgrade(source_id, command_id):
            out_while_waiting.append(engine.pool.checkedout())
            return "refused", "not now"

        monkeypatch.setattr(agent_upgrades, "send_upgrade", send_upgrade)
        [started] = agent_upgrades.start_upgrades(session, targets, trigger="manual", user_id=None)
    assert started.result == "refused"
    assert out_while_waiting == [0]


def test_a_full_pool_answers_503_database_busy(api, engine):
    client, _source_id, _seen = api
    held = engine.connect()
    try:
        with capture_logs() as logs:
            answer = client.get("/auth/me")
    finally:
        held.close()
    assert answer.status_code == 503
    assert answer.headers["Retry-After"] == "5"
    assert answer.json()["detail"]["error_code"] == "database_busy"
    [event] = [log for log in logs if log["event"] == "database.pool_exhausted"]
    assert event["path"] == "/auth/me"
    assert event["log_level"] == "warning"
    # Free again: the same request works.
    assert client.get("/auth/me").status_code == 200


def test_a_full_pool_is_database_busy_on_the_health_report_too(api, engine):
    """A full pool isn't a database that is down: /monitoring/health answers
    503 database_busy, as every other route, not 200 with the database
    unreachable."""
    client, _source_id, _seen = api
    held = engine.connect()
    try:
        with capture_logs() as logs:
            answer = client.get("/monitoring/health")
    finally:
        held.close()
    assert answer.status_code == 503, answer.text
    assert answer.headers["Retry-After"] == "5"
    assert answer.json()["detail"]["error_code"] == "database_busy"
    events = [log["event"] for log in logs]
    assert "database.pool_exhausted" in events
    assert "monitoring.health.db_check_failed" not in events
    free = client.get("/monitoring/health")
    assert free.status_code == 200, free.text
    assert free.json()["database"]["reachable"] is True


def _add_source(engine, **fields) -> int:
    """A source showing everything, added next to the api fixture's."""
    with Session(engine) as session:
        source = Source(**fields)
        session.add(source)
        session.commit()
        session.add(
            Rule(
                source_id=source.id,
                order=0,
                type=RuleType.include,
                pattern="**",
                pattern_kind=PatternKind.glob,
            )
        )
        session.commit()
        return source.id


def _while_blocked(client, engine, blocker, method: str, url: str, json=None):
    """Sends the request on a thread, checks that no connection is out of the
    pool while `blocker` waits and that /auth/me still answers, then lets it
    go and returns its answer."""
    answers = {}

    def call():
        answers["slow"] = client.request(method, url, json=json)

    slow = threading.Thread(target=call)
    slow.start()
    try:
        assert blocker.entered.wait(10), "the request never reached the source"
        assert engine.pool.checkedout() == 0
        me = client.get("/auth/me")
        assert me.status_code == 200, me.text
    finally:
        blocker.release.set()
        slow.join(20)
    return answers["slow"]


class BlockingAgent(PlainAgent):
    """A push agent that lists and extracts archives on its host, answers
    read_range, and waits on `release` in the command `block_on`."""

    def __init__(self, files: dict[str, bytes], block_on: str):
        super().__init__(files)
        self.block_on = block_on
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, source_id, command_type, timeout=30.0, **kwargs):
        if command_type == self.block_on:
            self.entered.set()
            assert self.release.wait(20), "the test never released the agent"
        if command_type == "read_range":
            self.commands.append((command_type, kwargs))
            content = self.files[kwargs["path"]]
            offset, length = kwargs["offset"], kwargs["length"]
            return {
                "size": len(content),
                "head_b64": base64.b64encode(content[: kwargs["head_length"]]).decode(),
                "data_b64": base64.b64encode(content[offset : offset + length]).decode(),
            }
        return super().__call__(source_id, command_type, timeout, **kwargs)


AGENT_CASES = [
    ("open", "fetch", "open?path=app.log", "file.open"),
    ("follow", "read_range", "follow?path=app.log&offset=0", "file.follow"),
    ("archive listing", "list_archive", "browse?path=logs.zip", "source.browse"),
    ("archive member", "fetch", "open?path=logs.zip&member=app.log", "file.open"),
]


@pytest.mark.parametrize(
    "block_on, url, action",
    [case[1:] for case in AGENT_CASES],
    ids=[case[0] for case in AGENT_CASES],
)
def test_no_connection_is_held_while_an_agent_answers(
    api, engine, monkeypatch, block_on, url, action
):
    client, _source_id, seen = api
    source_id = _add_source(
        engine, name="agent01", protocol=Protocol.agent, host="agent01", base_path="/var/log"
    )
    files = {"app.log": CONTENT, "logs.zip": _zip_bytes({"app.log": CONTENT})}
    agent = BlockingAgent(files, block_on)
    registry = get_agent_registry()
    monkeypatch.setattr(registry, "send_command_sync", agent)
    # It lists and extracts archives on its host (redaction/1).
    monkeypatch.setattr(registry, "redacts_on_host", lambda source_id: True)
    try:
        answer = _while_blocked(client, engine, agent, "GET", f"/sources/{source_id}/{url}")
    finally:
        agent.release.set()
    assert answer.status_code == 200, answer.text
    assert block_on in [kind for kind, _ in agent.commands]
    assert action in _actions(engine)
    assert seen == [0]


class _RangedZip:
    """A remote .zip read in place (collectors/ranged.py)."""

    def __init__(self, data: bytes):
        self.data = data
        self.size = len(data)

    def read_at(self, offset: int, length: int) -> bytes:
        return self.data[offset : offset + length]

    def copy_range(self, offset: int, length: int, dst) -> None:
        dst.write(self.data[offset : offset + length])


class BlockingRangedConnector(BlockingConnector):
    """An SSH-like connector that reads a .zip in place, waiting on
    `release` when the archive is opened."""

    RANGED_READS = True

    def __init__(self, data: bytes):
        super().__init__("open_ranged")
        self.data = data

    @contextmanager
    def open_ranged(self, source, path, rules=None):
        self._maybe_block("open_ranged")
        yield _RangedZip(self.data)


def test_no_connection_is_held_while_a_zip_is_listed_in_place(api, engine, monkeypatch):
    client, source_id, seen = api
    connector = BlockingRangedConnector(_zip_bytes({"app.log": CONTENT}))
    monkeypatch.setitem(CONNECTORS, Protocol.ssh, connector)
    try:
        answer = _while_blocked(
            client, engine, connector, "GET", f"/sources/{source_id}/browse?path=logs.zip"
        )
    finally:
        connector.release.set()
    assert answer.status_code == 200, answer.text
    assert [entry["name"] for entry in answer.json()] == ["app.log"]
    assert "source.browse" in _actions(engine)
    assert seen == [0]


@pytest.mark.parametrize(
    "error, status_code, denied",
    [
        (SourceUnreachableError("connection refused"), 502, None),
        (SourceNotAFileError("is a directory"), 404, "not_a_file"),
    ],
    ids=["unreachable", "not a file"],
)
def test_a_failed_read_after_the_transaction_ended_is_answered_and_audited_as_before(
    api, engine, monkeypatch, error, status_code, denied
):
    """The source fails once the request's transaction has ended: the answer
    and the audit are those of before (a refused read recorded as
    file.open_denied with its reason, an unreachable source not as a read),
    and no connection is left out of the pool."""
    client, source_id, seen = api

    class Failing(BlockingConnector):
        def fetch_file(self, source, path, destination, rules=None):
            assert engine.pool.checkedout() == 0
            raise error

    monkeypatch.setitem(CONNECTORS, Protocol.ssh, Failing(None))
    answer = client.get(f"/sources/{source_id}/open", params={"path": "app.log"})
    assert answer.status_code == status_code, answer.text
    assert engine.pool.checkedout() == 0
    assert seen == [0]
    with Session(engine) as session:
        rows = session.exec(select(AuditLog).order_by(AuditLog.id)).all()
    actions = [row.action for row in rows]
    assert "file.open" not in actions
    if denied is None:
        assert "file.open_denied" not in actions
    else:
        [refusal] = [row for row in rows if row.action == "file.open_denied"]
        assert refusal.event_metadata["reason"] == denied


def test_an_agent_binary_is_sent_without_a_connection(api, engine, tmp_path, monkeypatch):
    client, _source_id, seen = api
    token = "agent-token"
    _add_source(
        engine,
        name="agent01",
        protocol=Protocol.agent,
        host="agent01",
        base_path="/var/log",
        agent_token_hash=hashlib.sha256(token.encode()).hexdigest(),
    )
    binary = tmp_path / "perchtail-agent-linux-amd64"
    binary.write_bytes(b"\x7fELF" + b"\0" * 4096)
    monkeypatch.setattr("app.api.agent_ws.binary_path", lambda name: binary)
    answer = client.get(
        f"/agent/binaries/{binary.name}", headers={"Authorization": f"Bearer {token}"}
    )
    assert answer.status_code == 200, answer.text
    assert answer.content == binary.read_bytes()
    # None was out when the file started to be sent.
    assert seen == [0]


def test_bulk_credentials_save_source_by_source(api, engine, monkeypatch):
    """A source that fails to save is reported failed, without the error's
    text, and undoes nothing of the others, each saved with its audit entry."""
    client, first, _seen = api
    second, third = (
        _add_source(
            engine,
            name=name,
            protocol=Protocol.ssh,
            host=f"{name}.example.com",
            base_path="/var/log",
            credential_ref="encrypted",
        )
        for name in ("app02", "app03")
    )
    from app.api import sources as sources_api

    original = sources_api.record_audit_event

    def failing_on_the_second(session, **kwargs):
        if kwargs.get("target_id") == second and kwargs["action"] == "source.credential_update":
            raise RuntimeError("database said no to secret-value")
        return original(session, **kwargs)

    monkeypatch.setattr(sources_api, "record_audit_event", failing_on_the_second)
    with capture_logs() as logs:
        answer = client.post(
            "/sources/credentials",
            json={
                "source_ids": [first, second, third],
                "credential": {"username": "svc", "password": "Unrelated-Horse-9"},
                "test_first": False,
            },
        )
    assert answer.status_code == 200, answer.text
    results = {row["source_id"]: row for row in answer.json()}
    assert [results[i]["status"] for i in (first, second, third)] == [
        "updated",
        "failed",
        "updated",
    ]
    assert results[second]["name"] == "app02"
    assert "secret-value" not in answer.text and "RuntimeError" not in answer.text
    with Session(engine) as session:
        saved = {s.id: s.credential_ref for s in session.exec(select(Source)).all()}
        audited = [
            row.target_id
            for row in session.exec(select(AuditLog).order_by(AuditLog.id)).all()
            if row.action == "source.credential_update"
        ]
    assert saved[first] != "encrypted" and saved[third] != "encrypted"
    assert saved[second] == "encrypted"
    assert audited == [first, third]
    [event] = [log for log in logs if log["event"] == "sources.credential_update_failed"]
    assert event["source_id"] == second
    assert event["error_type"] == "RuntimeError"
    assert "secret-value" not in str(event)
    assert engine.pool.checkedout() == 0
