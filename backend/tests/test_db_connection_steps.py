"""A request holds no database connection between its steps: each sync
dependency and each sync endpoint that only read ends its transaction in its
own thread before it returns (app/db.py, `ends_read_transaction`;
app/api/routing.py, `ReleasingRoute`), so with more requests in flight than
threads, no thread waits for a connection held by a request waiting for a
thread (T-0132: 503 database_busy from 70 users)."""

import inspect
import types
import typing

import anyio
import fastapi.dependencies.utils as dependency_utils
import fastapi.routing as fastapi_routing
import httpx
import pytest
from app.api.archive import router as archive_router
from app.api.auth import SESSION_COOKIE_NAME
from app.api.auth import router as auth_router
from app.api.errors import install as install_error_handlers
from app.api.routing import ReleasingRoute
from app.api.severity_patterns import global_router as severity_router
from app.api.sources import router as sources_router
from app.audit_labels import describe_target
from app.auth import rbac
from app.auth.models import (
    AuditLog,
    Capability,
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
from app.auth.rbac import PRINCIPAL_ROLE, Principal, user_access_lookup
from app.auth.sessions import create_session
from app.config import get_settings
from app.db import (
    ENDS_READ_TRANSACTION,
    end_read_transaction,
    ends_read_transaction,
    get_session,
)
from app.models import Customer, PatternKind, Protocol, Rule, RuleType, Source
from app.name_index_store import ensure_name_index_schema
from app.request_context import ClientAddressMiddleware
from app.scratch import get_scratch_store
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.routing import APIRoute, APIWebSocketRoute
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session as OrmSession
from sqlmodel import Session, SQLModel, select
from structlog.testing import capture_logs

from tests.test_db_connections_during_source_io import TEST_DATABASE_URL, _connector

REQUESTS = 40


@pytest.fixture()
def engine(tmp_path, request):
    """A pool of one connection, waited for 10 seconds (the app's wait):
    longer than the whole run takes, so only a stall answers 503."""
    if TEST_DATABASE_URL:
        url = request.getfixturevalue("empty_postgres_url")
        options = {}
    else:
        url = f"sqlite:///{tmp_path / 'pool.db'}"
        options = {"connect_args": {"check_same_thread": False}}
    engine = create_engine(url, pool_size=1, max_overflow=0, pool_timeout=10, **options)
    SQLModel.metadata.create_all(engine)
    ensure_name_index_schema(engine)
    yield engine
    engine.dispose()


def _app(engine) -> FastAPI:
    app = FastAPI()
    for router in (archive_router, auth_router, sources_router, severity_router):
        app.include_router(router)
    install_error_handlers(app)
    # The request's audit context, so a refusal is recorded as in the app.
    app.add_middleware(ClientAddressMiddleware)

    def request_session():
        # As in the app: a session of its own per request.
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = request_session
    return app


@pytest.fixture()
def api(engine, tmp_path, monkeypatch):
    """The real routers on the small pool, a super admin's session cookie,
    a viewer's (view only on the source) and an SSH source showing all."""
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("SCRATCH_DIR", str(tmp_path / "scratch"))
    get_settings.cache_clear()
    get_scratch_store.cache_clear()
    with Session(engine) as session:
        admins = Role(name="admins", is_super_admin=True)
        viewers = Role(name="viewers")
        session.add_all([admins, viewers])
        session.commit()
        admin = User(username="admin@example.com", role_id=admins.id)
        viewer = User(username="viewer@example.com", role_id=viewers.id)
        source = Source(
            name="app01",
            protocol=Protocol.ssh,
            host="app01.example.com",
            base_path="/var/log/app",
            credential_ref="encrypted",
        )
        session.add_all([admin, viewer, source])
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
            RoleGrant(
                role_id=viewers.id,
                scope_type=ScopeType.source,
                scope_id=source.id,
                capabilities=[Capability.view],
            )
        )
        session.commit()
        _, admin_token = create_session(session, admin)
        _, viewer_token = create_session(session, viewer)
        source_id = source.id
    yield _app(engine), admin_token, viewer_token, source_id
    get_settings.cache_clear()
    get_scratch_store.cache_clear()


def _requests(source_id: int) -> list[tuple[str, str, dict | None]]:
    return [
        ("GET", "/auth/me", None),
        ("GET", "/sources", None),
        ("GET", "/severity-patterns", None),
        ("GET", f"/sources/{source_id}/browse", None),
        ("POST", f"/sources/{source_id}/close", {"path": "app.log"}),
    ]


async def _send(client, method, url, body):
    return await client.request(method, url, json=body)


def _client(app, token):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        cookies={SESSION_COOKIE_NAME: token},
    )


def test_light_requests_at_once_on_a_small_pool(api, monkeypatch):
    """Criterion 2: 40 light requests at once, 8 threads, one connection:
    every one answers, none waits for the pool until it gives up."""
    app, token, _viewer, source_id = api
    calls = _requests(source_id)
    statuses: list[int] = []

    async def main():
        anyio.to_thread.current_default_thread_limiter().total_tokens = 8
        async with _client(app, token) as client:

            async def one(call):
                statuses.append((await _send(client, *call)).status_code)

            async with anyio.create_task_group() as group:
                for i in range(REQUESTS):
                    group.start_soon(one, calls[i % len(calls)])

    with _connector(monkeypatch, None), capture_logs() as logs:
        anyio.run(main)
    assert len(statuses) == REQUESTS
    # /close answers 204, everything else 200.
    assert set(statuses) <= {200, 204}, statuses
    assert statuses.count(204) == REQUESTS // len(calls)
    assert not [log for log in logs if log["event"] == "database.pool_exhausted"]


@pytest.fixture()
def traced(engine, monkeypatch):
    """After each thread-pool step of a request (FastAPI's run_in_threadpool,
    for dependencies and for the endpoint and its answer's validation), how
    many connections are out of the pool, by step."""
    trace: list[tuple[str, int]] = []
    for module in (dependency_utils, fastapi_routing):
        original = module.run_in_threadpool

        async def noting(func, *args, _original=original, **kwargs):
            name = kwargs.get("function", func)
            name = getattr(name, "__qualname__", repr(name))
            try:
                return await _original(func, *args, **kwargs)
            finally:
                trace.append((name, engine.pool.checkedout()))

        monkeypatch.setattr(module, "run_in_threadpool", noting)
    return trace


def test_no_connection_is_held_between_steps(api, engine, traced, monkeypatch):
    """Criterion 1: one request at a time, no connection is out of the pool
    after any step, for the light requests and for a refusal (403), which
    is still audited as access.denied."""
    app, token, viewer_token, source_id = api
    cases = [(token, *call, {200, 204}) for call in _requests(source_id)]
    # The viewer has view but not download: a plain refusal.
    cases.append((viewer_token, "GET", f"/sources/{source_id}/download?path=app.log", None, {403}))

    async def one(cookie, method, url, body, expected):
        async with _client(app, cookie) as client:
            answer = await _send(client, method, url, body)
        assert answer.status_code in expected, (url, answer.text)

    with _connector(monkeypatch, None):
        for cookie, method, url, body, expected in cases:
            traced.clear()
            anyio.run(one, cookie, method, url, body, expected)
            assert traced, url
            held = [(name, out) for name, out in traced if out]
            assert not held, (method, url, traced)
    with Session(engine) as session:
        [denied] = session.exec(select(AuditLog).where(AuditLog.action == "access.denied")).all()
    assert denied.event_metadata["reason"] == "missing_capability:download"
    assert engine.pool.checkedout() == 0


# --- The access lookup across a request's steps -----------------------------

_GRANT_TABLES = [
    model.__tablename__
    for model in (RoleGrant, GroupGrant, UserGrant, TemporaryGrant, UserGroupMember)
]


def test_access_is_loaded_once_per_request(api, engine, monkeypatch):
    """The read transaction ending between steps doesn't forget the user's
    access lookup: a request whose dependencies and endpoint decide access
    several times loads the principals and grants once."""
    app, _token, viewer_token, source_id = api
    # The viewer is in a group with a grant of its own, so every kind of
    # grant is loaded.
    with Session(engine) as session:
        viewer = session.exec(select(User).where(User.username == "viewer@example.com")).one()
        group = UserGroup(name="ops")
        session.add(group)
        session.commit()
        session.add(UserGroupMember(group_id=group.id, user_id=viewer.id))
        session.add(
            GroupGrant(
                group_id=group.id,
                scope_type=ScopeType.source,
                scope_id=source_id,
                capabilities=[Capability.view],
            )
        )
        session.commit()
    statements: list[str] = []

    def note(_conn, _cursor, statement, *_args):
        statements.append(statement.lower())

    event.listen(engine, "before_cursor_execute", note)
    try:

        async def one():
            async with _client(app, viewer_token) as client:
                # require_capability decides in a dependency, and the
                # endpoint again for the capabilities it answers.
                return await client.get(f"/sources/{source_id}")

        with _connector(monkeypatch, None):
            answer = anyio.run(one)
    finally:
        event.remove(engine, "before_cursor_execute", note)
    assert answer.status_code == 200, answer.text
    for table in _GRANT_TABLES:
        reads = [s for s in statements if s.startswith("select") and f"from {table}" in s]
        assert len(reads) == 1, (table, reads)


def _role_user_source(engine) -> tuple[int, int, int]:
    with Session(engine) as session:
        role = Role(name="viewers")
        source = Source(
            name="s",
            protocol=Protocol.ssh,
            host="h",
            base_path="/var/log",
            credential_ref="encrypted",
        )
        session.add_all([role, source])
        session.commit()
        user = User(username="u", role_id=role.id)
        session.add(user)
        session.commit()
        return role.id, user.id, source.id


def test_a_commit_that_wrote_forgets_the_access_lookup(engine):
    role_id, user_id, _source_id = _role_user_source(engine)
    with Session(engine) as session:
        user = session.get(User, user_id)
        first = user_access_lookup(session, user)
        # A read transaction ended keeps it.
        end_read_transaction(session, "test")
        assert user_access_lookup(session, user) is first
        # A commit that wrote forgets it.
        session.add(Customer(name="c"))
        session.commit()
        assert user_access_lookup(session, user) is not first


def test_a_grant_changed_elsewhere_is_seen_after_the_lookup_max_age(engine, monkeypatch):
    role_id, user_id, source_id = _role_user_source(engine)
    role = Principal(PRINCIPAL_ROLE, role_id)
    with Session(engine) as session:
        user = session.get(User, user_id)
        first = user_access_lookup(session, user)
        end_read_transaction(session, "test")
        with Session(engine) as other:
            other.add(
                RoleGrant(
                    role_id=role_id,
                    scope_type=ScopeType.source,
                    scope_id=source_id,
                    capabilities=[Capability.view],
                )
            )
            other.commit()
        assert user_access_lookup(session, user) is first
        assert first.find_grant(role, ScopeType.source, source_id) is None
        later = rbac.utcnow() + rbac.LOOKUP_MAX_AGE
        monkeypatch.setattr(rbac, "utcnow", lambda: later)
        fresh = user_access_lookup(session, user)
        assert fresh is not first
        assert fresh.find_grant(role, ScopeType.source, source_id) is not None


# --- The decorator and the route class on a minimal app ---------------------


def _minimal(engine):
    """A dependency and endpoints that write without committing, or fail;
    `seen` notes, in the step after each, whether a connection is out."""
    seen: dict[str, object] = {}

    def session_dep():
        with Session(engine) as session:
            yield session

    @ends_read_transaction
    def writes(session: Session = Depends(session_dep)) -> None:
        session.add(Customer(name="from-dependency"))
        session.flush()

    @ends_read_transaction
    def refuses(session: Session = Depends(session_dep)) -> None:
        session.exec(select(Customer)).all()
        raise HTTPException(status_code=403, detail="no")

    def after(session: Session = Depends(session_dep)) -> None:
        seen["after"] = engine.pool.checkedout()

    router = APIRouter(route_class=ReleasingRoute)

    @router.post("/dependency-writes")
    def dependency_writes(_=Depends(writes), session: Session = Depends(session_dep)):
        return {"ok": True}

    @router.post("/endpoint-writes")
    def endpoint_writes(session: Session = Depends(session_dep)):
        session.add(Customer(name="from-endpoint"))
        session.flush()
        return {"ok": True}

    @router.post("/endpoint-executes")
    def endpoint_executes(session: Session = Depends(session_dep)):
        session.execute(text("INSERT INTO customer (name) VALUES ('from-statement')"))
        return {"ok": True}

    @router.get("/dependency-refuses")
    def dependency_refuses(_=Depends(refuses), session: Session = Depends(session_dep)):
        return {"ok": True}

    @router.get("/endpoint-fails")
    def endpoint_fails(session: Session = Depends(session_dep)):
        session.add(Customer(name="before-failing"))
        session.flush()
        raise HTTPException(status_code=409, detail="conflict")

    @router.get("/reads")
    def reads(session: Session = Depends(session_dep), _after=Depends(after)):
        session.exec(select(Customer)).all()
        return {"ok": True}

    app = FastAPI()
    app.include_router(router)

    @app.exception_handler(HTTPException)
    async def noting(request, exc):
        from fastapi.exception_handlers import http_exception_handler

        seen["at_handler"] = engine.pool.checkedout()
        return await http_exception_handler(request, exc)

    return app, seen


def _customers(engine) -> list[str]:
    with Session(engine) as session:
        return [c.name for c in session.exec(select(Customer)).all()]


def _call(app, method, url):
    async def main():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.request(method, url)

    return anyio.run(main)


@pytest.mark.parametrize(
    "url, step",
    [
        ("/dependency-writes", "writes"),
        ("/endpoint-writes", "endpoint_writes"),
        ("/endpoint-executes", "endpoint_executes"),
    ],
)
def test_written_but_uncommitted_is_left_alone(engine, url, step):
    """Criterion 3: a step that wrote without committing keeps its
    transaction (said at DEBUG), nothing is committed by this change, and
    the session's close rolls it back."""
    app, _seen = _minimal(engine)
    with capture_logs() as logs:
        answer = _call(app, "POST", url)
    assert answer.status_code == 200, answer.text
    kept = [log for log in logs if log["event"] == "db.transaction_kept_open"]
    assert kept and kept[0]["log_level"] == "debug"
    assert any(log["step"].endswith(step) for log in kept)
    assert _customers(engine) == []
    assert engine.pool.checkedout() == 0


@pytest.mark.parametrize(
    "url, status_code", [("/dependency-refuses", 403), ("/endpoint-fails", 409)]
)
def test_exception_rolls_back(engine, traced, url, status_code):
    """Criterion 4: a dependency or an endpoint that raises is rolled back in
    its own step, with what it wrote, so no connection waits with the
    exception for the steps that follow (the session's close, the handler)."""
    app, seen = _minimal(engine)
    answer = _call(app, "GET", url)
    assert answer.status_code == status_code
    # The step that raised is the last one; nothing was out after it.
    assert traced and traced[-1][1] == 0, traced
    assert seen["at_handler"] == 0
    assert _customers(engine) == []


def test_a_read_is_ended_before_the_next_step(engine):
    app, seen = _minimal(engine)
    with Session(engine) as session:
        session.add(Customer(name="existing"))
        session.commit()
    with capture_logs() as logs:
        assert _call(app, "GET", "/reads").status_code == 200
    # `after` ran after the endpoint's session dependency, in its own step.
    assert seen["after"] == 0
    assert engine.pool.checkedout() == 0
    assert not [log for log in logs if log["event"] == "db.transaction_kept_open"]


def test_a_model_argument_ends_its_session_transaction(engine):
    """A dependency given a User, not a Session, ends the transaction its
    lazy loads opened on the User's session."""
    with Session(engine) as session:
        role = Role(name="r")
        session.add(role)
        session.commit()
        session.add(User(username="u", role_id=role.id))
        session.commit()

    @ends_read_transaction
    def role_name(user: User) -> str:
        return user.role.name

    with Session(engine) as session:
        user = session.exec(select(User)).one()
        session.commit()
        assert not session.in_transaction()
        assert role_name(user) == "r"
        assert not session.in_transaction()
        assert engine.pool.checkedout() == 0


def test_describe_target_lets_a_full_pool_through(engine):
    """S1: no connection came free; the request answers database_busy at
    once instead of waiting again to write an entry without a name."""

    class Full(Session):
        def get(self, *args, **kwargs):
            raise PoolTimeoutError("QueuePool limit reached")

        def exec(self, *args, **kwargs):
            raise PoolTimeoutError("QueuePool limit reached")

    with Full(engine) as session, pytest.raises(PoolTimeoutError):
        describe_target(session, "source", 1)

    # Any other failure still leaves the entry without a name.
    class Broken(Session):
        def get(self, *args, **kwargs):
            raise RuntimeError("no")

        def exec(self, *args, **kwargs):
            raise RuntimeError("no")

    with Broken(engine) as broken:
        assert describe_target(broken, "source", 1) == {}


# --- Coverage ---------------------------------------------------------------


def _is_session_type(hint) -> bool:
    """A Session or a table model, or a union (`X | None`, `Optional[X]`,
    `Union[...]`) with one among its members."""
    if typing.get_origin(hint) in (typing.Union, types.UnionType):
        return any(_is_session_type(member) for member in typing.get_args(hint))
    return isinstance(hint, type) and (
        issubclass(hint, OrmSession) or (issubclass(hint, SQLModel) and hasattr(hint, "__table__"))
    )


def _holds_a_session(call) -> bool:
    """A parameter typed as a Session or as a table model (a User, a
    Source...), whose lazy loads open a transaction on its session."""
    target = inspect.unwrap(call)
    if not (inspect.isfunction(target) or inspect.ismethod(target)):
        # A callable instance (a security scheme): its class's __call__.
        target = type(target).__call__
    try:
        hints = typing.get_type_hints(target)
    except Exception:  # noqa: BLE001 - an annotation that can't be resolved
        hints = {}
    return any(_is_session_type(hints.get(name)) for name in inspect.signature(target).parameters)


def _plain_sync(call) -> bool:
    target = inspect.unwrap(call)
    if not (inspect.isfunction(target) or inspect.ismethod(target)):
        target = type(target).__call__
    return not (
        inspect.iscoroutinefunction(target)
        or inspect.isgeneratorfunction(target)
        or inspect.isasyncgenfunction(target)
    )


def _routes(container):
    for route in container.routes:
        if isinstance(route, (APIRoute, APIWebSocketRoute)):
            yield route
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _routes(inner)


def test_every_sync_step_with_a_session_is_covered():
    """Criterion 6: every sync callable of every route of the app, endpoint
    or dependency at any level, given a Session or a table model, is
    wrapped by the decorator or the route class."""
    from app.main import app

    assert len(list(_routes(app))) > 100
    missing = _uncovered(app)
    assert not missing, "\n".join(sorted(missing))


async def _nothing() -> None:
    return None


def _optional_user(user: User | None = Depends(_nothing)) -> None:
    pass


def _optional_session(
    session: typing.Optional[Session] = Depends(_nothing),  # noqa: UP045
) -> None:
    pass


def _union_user(user: typing.Union[User, int, None] = Depends(_nothing)) -> None:  # noqa: UP007
    pass


def test_coverage_sees_a_union_annotation():
    """A dependency given `User | None` (or an Optional or Union holding a
    Session or a model) without the decorator is caught."""
    router = APIRouter(route_class=ReleasingRoute)

    @router.get("/optional")
    def optional(
        _a=Depends(_optional_user), _b=Depends(_optional_session), _c=Depends(_union_user)
    ):
        return {}

    app = FastAPI()
    app.include_router(router)
    missing = _uncovered(app)
    assert len(missing) == 3, missing
    for name in ("_optional_user", "_optional_session", "_union_user"):
        assert any(f".{name} (" in line for line in missing), missing
    assert not _holds_a_session(lambda count=None: None)

    # Wrapped, they are covered.
    covered = APIRouter(route_class=ReleasingRoute)

    @covered.get("/optional")
    def wrapped(_a=Depends(ends_read_transaction(_optional_user))):
        return {}

    app = FastAPI()
    app.include_router(covered)
    assert not _uncovered(app)


def _uncovered(app) -> set[str]:
    missing: set[str] = set()
    seen: set[int] = set()
    routes = list(_routes(app))

    def walk(dependant, where):
        for sub in dependant.dependencies:
            walk(sub, where)
        call = dependant.call
        if call is None or id(dependant) in seen:
            return
        seen.add(id(dependant))
        if (
            _plain_sync(call)
            and _holds_a_session(call)
            and not getattr(call, ENDS_READ_TRANSACTION, False)
        ):
            missing.add(f"{getattr(call, '__module__', '?')}.{call.__qualname__} ({where})")

    for route in routes:
        if isinstance(route, APIRoute):
            walk(route.dependant, f"{sorted(route.methods)} {route.path}")
        else:
            # A WebSocket endpoint is left as it is; its dependencies aren't.
            for sub in route.dependant.dependencies:
                walk(sub, route.path)
    return missing
