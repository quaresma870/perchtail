import functools
import ipaddress
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Select, event, func
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select as sa_select
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import InstanceState
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.sql.elements import TextClause
from sqlmodel import Session, SQLModel, create_engine

from app import models  # noqa: F401  registers tables on SQLModel.metadata
from app.auth import models as auth_models  # noqa: F401  registers tables on SQLModel.metadata
from app.config import Settings, get_settings, is_postgresql_url
from app.logging_config import get_logger

logger = get_logger(__name__)

# How long a write waits for another writer to finish before failing with
# "database is locked" (#188). Writers hold the lock only briefly (the
# file-name index commits in batches), so this is a backstop, not the fix.
SQLITE_BUSY_TIMEOUT_SECONDS = 30
# What the WAL file is cut back to after a checkpoint (#346): without a
# limit it keeps the size of its biggest burst of writes.
SQLITE_JOURNAL_SIZE_LIMIT_BYTES = 64 * 1024 * 1024

# PostgreSQL (#306): the oldest server accepted (server_version_num), how
# long connecting may take, and how long a pooled connection is kept before
# it is replaced (a firewall or proxy may drop idle ones silently).
POSTGRESQL_MIN_SERVER_VERSION = 180000
POSTGRESQL_CONNECT_TIMEOUT_SECONDS = 10
POSTGRESQL_POOL_RECYCLE_SECONDS = 1800
# libpq's TCP keepalive options: probe after 30 s idle, every 10 s, 3 misses.
POSTGRESQL_KEEPALIVES = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}
# libpq's sslmode values that check the server's certificate.
VERIFIED_SSLMODES = frozenset({"verify-ca", "verify-full"})
# How long a request waits for a free pooled connection, on either engine,
# before it gives up (answered 503 database_busy, app/api/errors.py).
# Connections are only held while the database is worked on, never while a
# source is read (end_transaction), so a long wait means the pool is truly
# full.
POOL_TIMEOUT_SECONDS = 10


def _sqlite_in_memory(url: str) -> bool:
    path = url.split("://", 1)[-1].removeprefix("/")
    return path in ("", ":memory:") or "mode=memory" in url


def engine_options(url: str, settings: Settings | None = None) -> dict[str, Any]:
    """create_engine's keyword arguments for this URL, shared by the app's
    engine and the migrations (migrations/env.py), which only replace the
    pool. Both engines get the same pool (DATABASE_POOL_SIZE,
    DATABASE_MAX_OVERFLOW, POOL_TIMEOUT_SECONDS); an in-memory SQLite
    database keeps SQLAlchemy's own pool, which has no size."""
    settings = settings or get_settings()
    if url.startswith("sqlite"):
        options: dict[str, Any] = {
            "connect_args": {"check_same_thread": False, "timeout": SQLITE_BUSY_TIMEOUT_SECONDS},
            # An error's message (logged, or in a health check's error)
            # never carries a statement's values, such as a password hash.
            "hide_parameters": True,
        }
        if not _sqlite_in_memory(url):
            options.update(
                pool_size=settings.database_pool_size,
                max_overflow=settings.database_max_overflow,
                pool_timeout=POOL_TIMEOUT_SECONDS,
            )
        return options
    if is_postgresql_url(url):
        return {
            # application_name shows PerchTail in pg_stat_activity; the URL's
            # own options (sslmode, sslrootcert, ...) are kept.
            # TCP keepalives notice a dead server or a cut connection, above
            # all on the idle one holding the instance lock (app/instance_lock.py).
            "connect_args": {
                "application_name": "perchtail",
                "connect_timeout": POSTGRESQL_CONNECT_TIMEOUT_SECONDS,
                **POSTGRESQL_KEEPALIVES,
            },
            "pool_pre_ping": True,
            "pool_recycle": POSTGRESQL_POOL_RECYCLE_SECONDS,
            "hide_parameters": True,
            "pool_size": settings.database_pool_size,
            "max_overflow": settings.database_max_overflow,
            "pool_timeout": POOL_TIMEOUT_SECONDS,
        }
    return {}


settings = get_settings()
_sqlite_file = False
if settings.database_url.startswith("sqlite"):
    db_path = settings.database_url.removeprefix("sqlite:///")
    if db_path and db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        _sqlite_file = True
engine = create_engine(settings.database_url, **engine_options(settings.database_url, settings))


def configure_sqlite_connection(dbapi_connection, _record=None) -> None:
    """WAL lets requests read while a write is in progress, and a writer no
    longer blocks readers at commit (#188). The setting is stored in the
    database file, so this only changes something on the first connection
    to a database that was still in rollback-journal mode."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_SECONDS * 1000}")
        cursor.execute(f"PRAGMA journal_size_limit={SQLITE_JOURNAL_SIZE_LIMIT_BYTES}")
    finally:
        cursor.close()


if _sqlite_file:
    event.listen(engine, "connect", configure_sqlite_connection)


def sqlite_file() -> Path | None:
    """The SQLite database file, or None for another database or an
    in-memory one."""
    url = get_settings().database_url
    if not url.startswith("sqlite:///"):
        return None
    path = url.removeprefix("sqlite:///")
    return Path(path) if path and path != ":memory:" else None


def run_wal_checkpoint() -> None:
    """The hourly job (#346): copies the WAL back into the database and
    truncates it, so the WAL file doesn't keep growing between SQLite's own
    automatic checkpoints, which never shrink it. A checkpoint that can't
    finish because readers are busy is tried again next hour."""
    from app.db import engine as current  # deferred, so tests can patch app.db.engine

    if current.dialect.name != "sqlite":
        return
    with current.connect() as connection:
        busy, wal_pages, moved = connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)").one()
    log = logger.warning if busy else logger.info
    log("db.wal_checkpoint", busy=bool(busy), wal_pages=wal_pages, checkpointed=moved)


WAL_CHECKPOINT_INTERVAL = timedelta(hours=1)


def register_upkeep_jobs(scheduler) -> None:
    """Database upkeep (#346), registered at startup (app/main.py)."""
    from app.jobs import register

    register(
        scheduler,
        "wal_checkpoint",
        "Database WAL checkpoint",
        run_wal_checkpoint,
        WAL_CHECKPOINT_INTERVAL,
    )


@dataclass(frozen=True)
class DatabaseServer:
    """What a PostgreSQL connection says about the server and how it was
    reached: `host` is where libpq connected (a name, an address, or a Unix
    socket's directory) and `sslmode` the mode it used, from the URL, PGSSLMODE
    or libpq's default (prefer, which checks nothing)."""

    version_num: int
    encoding: str
    host: str
    sslmode: str
    # The address libpq connected to when hostaddr was given; "" otherwise.
    hostaddr: str = ""


class DatabaseServerRefusedError(RuntimeError):
    """The database server can't be used (#306): too old, not UTF8, or
    reached without a verified certificate while that is required."""


def database_server(target: Engine) -> DatabaseServer | None:
    """The PostgreSQL server behind the engine, or None for SQLite."""
    if target.dialect.name != "postgresql":
        return None
    with target.connect() as connection:
        raw = connection.connection.dbapi_connection
        info = raw.info
        sslmode = next(
            (
                option.val.decode()
                for option in raw.pgconn.info
                if option.keyword == b"sslmode" and option.val
            ),
            "prefer",
        )
        return DatabaseServer(
            version_num=info.server_version,
            encoding=info.parameter_status("server_encoding") or "",
            host=info.host or "",
            sslmode=sslmode,
            hostaddr=getattr(info, "hostaddr", "") or "",
        )


def is_local_host(host: str) -> bool:
    """A Unix socket (a directory, or an abstract socket starting with @),
    localhost or a loopback address: a connection that never leaves this
    host, so TLS can't protect anything there."""
    if not host or host.startswith(("/", "@")) or host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def is_loopback_address(address: str) -> bool:
    """A libpq hostaddr (always a numeric address) on this host."""
    try:
        return ipaddress.ip_address(address.strip("[]")).is_loopback
    except ValueError:
        return False


def is_local_connection(hosts: tuple[str, ...], hostaddrs: tuple[str, ...]) -> bool:
    """Every host libpq may try is local and, when hostaddr is given (where
    libpq really connects, whatever the host says), every hostaddr is a
    loopback address. No host at all is libpq's default Unix socket."""
    return all(is_local_host(host) for host in hosts) and all(
        is_loopback_address(address) for address in hostaddrs
    )


@dataclass(frozen=True)
class PlannedConnection:
    """Where libpq will connect and with which sslmode, read from the URL
    and libpq's environment variables before any connection is opened."""

    hosts: tuple[str, ...]
    hostaddrs: tuple[str, ...]
    sslmode: str

    @property
    def unverified(self) -> bool:
        return self.sslmode not in VERIFIED_SSLMODES and not is_local_connection(
            self.hosts, self.hostaddrs
        )

    @property
    def shown_host(self) -> str:
        return ",".join(self.hostaddrs or self.hosts) or "the local socket"


def _without_port(entry: str) -> str:
    """A host of a multi-host query (host=db1:5432) without its port."""
    if entry.startswith("["):
        return entry[: entry.find("]") + 1] if "]" in entry else entry
    if entry.count(":") == 1:
        return entry.split(":", 1)[0]
    return entry


def _listed(raw: str | None) -> tuple[str, ...]:
    return tuple(part.strip() for part in (raw or "").split(",") if part.strip())


def _query_values(url: URL, key: str) -> tuple[str, ...]:
    value = url.query.get(key)
    if value is None:
        return ()
    items = (value,) if isinstance(value, str) else tuple(value)
    return tuple(part for item in items for part in _listed(item))


def planned_connection(url: URL, environ=os.environ) -> PlannedConnection | None:
    """The hosts, hostaddrs and sslmode libpq will use for this URL: its own
    values first, then PGHOST, PGHOSTADDR and PGSSLMODE, then libpq's
    defaults (the local socket, prefer). None when a libpq service names
    the server, which only the connection itself can tell."""
    if "service" in url.query or environ.get("PGSERVICE"):
        return None
    hosts = _listed(url.host) + _query_values(url, "host")
    hosts = tuple(_without_port(host) for host in hosts) or _listed(environ.get("PGHOST"))
    hostaddrs = _query_values(url, "hostaddr") or _listed(environ.get("PGHOSTADDR"))
    sslmodes = _query_values(url, "sslmode")
    sslmode = sslmodes[-1] if sslmodes else environ.get("PGSSLMODE") or "prefer"
    return PlannedConnection(hosts=hosts, hostaddrs=hostaddrs, sslmode=sslmode)


# Whether this process runs on a connection that doesn't verify the server's
# certificate (DATABASE_REQUIRE_VERIFIED_TLS=false), for the warning at the
# top of the system settings pages (app/api/system_settings.py).
_tls_not_verified = False


def database_tls_not_verified() -> bool:
    return _tls_not_verified


TLS_ADVICE = (
    "Add sslmode=verify-full and sslrootcert=<the CA's certificate> to DATABASE_URL "
    "(see docs/configuration.md), then remove DATABASE_REQUIRE_VERIFIED_TLS=false."
)


def _refuse_unverified(log, host: str, sslmode: str) -> None:
    log.critical(
        "startup.database_tls_not_verified",
        host=host,
        sslmode=sslmode,
        hint=TLS_ADVICE,
    )
    raise DatabaseServerRefusedError(
        f"the database on {host} is reached with sslmode={sslmode}, which "
        "doesn't verify the server's certificate, and DATABASE_REQUIRE_VERIFIED_TLS is "
        "true -- refusing to start. " + TLS_ADVICE
    )


def check_database_server(target: Engine, log, settings: Settings | None = None) -> None:
    """Refuses a PostgreSQL server older than 18 or not in UTF8, and one
    reached over the network without a verified certificate unless
    DATABASE_REQUIRE_VERIFIED_TLS is false, which only warns. The certificate
    rule is checked twice: on the engine's URL before any connection is
    opened (planned_connection), and on what the connection reports. Every
    host and hostaddr must be local for the rule not to apply. Each refusal
    logs a CRITICAL event (docs/monitoring.md) and raises
    DatabaseServerRefusedError. Nothing to check on SQLite."""
    global _tls_not_verified
    settings = settings or get_settings()
    # Decided before connecting: with sslmode prefer (libpq's default), a
    # connection to a server that refuses TLS sends the password in clear
    # before the server can be checked.
    url = getattr(target, "url", None)
    if isinstance(url, URL) and target.dialect.name == "postgresql":
        planned = planned_connection(url)
        if planned is not None and planned.unverified and settings.database_require_verified_tls:
            _refuse_unverified(log, planned.shown_host, planned.sslmode)
    server = database_server(target)
    if server is None:
        return
    if server.version_num < POSTGRESQL_MIN_SERVER_VERSION:
        log.critical(
            "startup.database_version_unsupported",
            server_version_num=server.version_num,
            minimum_version_num=POSTGRESQL_MIN_SERVER_VERSION,
            hint="PerchTail needs PostgreSQL 18 or later",
        )
        raise DatabaseServerRefusedError(
            f"the PostgreSQL server is version {server.version_num}; PerchTail needs "
            f"{POSTGRESQL_MIN_SERVER_VERSION} (PostgreSQL 18) or later -- refusing to start."
        )
    if server.encoding != "UTF8":
        log.critical(
            "startup.database_encoding_unsupported",
            server_encoding=server.encoding,
            hint="create the database with ENCODING 'UTF8' (see docs/configuration.md)",
        )
        raise DatabaseServerRefusedError(
            f"the PostgreSQL database's encoding is {server.encoding}; PerchTail needs UTF8 "
            "-- refusing to start. Create the database with ENCODING 'UTF8'."
        )
    hostaddrs = (server.hostaddr,) if server.hostaddr else ()
    unverified = server.sslmode not in VERIFIED_SSLMODES and not is_local_connection(
        (server.host,), hostaddrs
    )
    if unverified and settings.database_require_verified_tls:
        _refuse_unverified(log, server.hostaddr or server.host, server.sslmode)
    if unverified:
        log.warning(
            "startup.database_tls_not_verified",
            host=server.host,
            sslmode=server.sslmode,
            hint="DATABASE_REQUIRE_VERIFIED_TLS is false: only on a private network. " + TLS_ADVICE,
        )
    _tls_not_verified = unverified


def init_db() -> None:
    from app.name_index_store import ensure_name_index_schema

    SQLModel.metadata.create_all(engine)
    ensure_name_index_schema(engine)


def get_session():
    with Session(engine) as session:
        yield session


def end_transaction(session: Session) -> None:
    """Ends the session's transaction, if one is open, so its connection
    goes back to the pool before work that doesn't need the database: a
    connector or an agent reading a source, or a response being sent. A
    request's connection would otherwise stay out of the pool for as long
    as the source takes, and enough slow reads leave every other request,
    sign-in included, waiting for one.

    It commits: whatever was written goes in (also what a query already
    flushed, which a rollback would lose), and with nothing written the
    COMMIT only ends the read transaction, as a rollback would. What the
    session loaded is kept as it is, not expired, so reading it afterwards
    doesn't go back to the database and take a connection again; only
    something it never loaded (a relationship not read yet) would. The next
    query opens a new, short transaction."""
    if not session.in_transaction():
        return
    expire = session.expire_on_commit
    session.expire_on_commit = False
    try:
        session.commit()
    finally:
        session.expire_on_commit = expire


# --- Reading many rows at once on SQLite ------------------------------------
#
# Python's sqlite3 module lets go of the interpreter lock (the GIL) around
# each step of a statement, that is for every row, and takes it back after.
# While other threads run Python, taking it back means waiting for another
# thread to hand it over, so a thread reading 871 rows waits 871 times: in a
# load test, one thread read the source table 277 times a second, 5 threads
# at once 29 times a second between them, and 25 threads 4 times a second,
# which is how a few dozen users polling GET /sources stalled the whole
# process. Read as one JSON array, the rows come back from a single step.
# psycopg reads a PostgreSQL result whole, so there a plain select is used.


def all_rows(session: Session, statement: Select) -> list[tuple]:
    """Every row of `statement`, a select of columns (not of ORM entities),
    as tuples with the values the columns' types give, as a plain select
    would return them; on SQLite, read in one step (see above). The rows
    come in no particular order: sort them. Not for BLOB columns, which a
    JSON array can't hold."""
    dialect = session.get_bind().dialect
    if dialect.name != "sqlite":
        return [tuple(row) for row in session.execute(statement).all()]
    subquery = statement.subquery()
    columns = list(subquery.c)
    packed = session.execute(
        sa_select(func.json_group_array(func.json_array(*columns)))
    ).scalar_one()
    processors = [
        column.type.dialect_impl(dialect).result_processor(dialect, None) for column in columns
    ]
    return [
        tuple(
            value if process is None or value is None else process(value)
            for process, value in zip(processors, row, strict=True)
        )
        for row in json.loads(packed)
    ]


def all_detached[M: SQLModel](session: Session, model: type[M], *where: Any) -> list[M]:
    """Every row of `model`'s table matching `where`, read with `all_rows`,
    as new instances outside the session: their columns are set, their
    relationships aren't loaded (reading one gives None or nothing), and
    nothing done to them is saved. For read-only listings of many rows.

    Built as the ORM builds the instances it loads (the mapper's class
    manager's `new_instance`, as `sqlalchemy.orm.loading` does, then the
    values put in the instance's dict), not through the model's
    constructor, which sets each column through its instrumented attribute:
    for a list of hundreds of sources, most of the time of GET /sources went
    there."""
    columns = list(model.__table__.columns)  # type: ignore[attr-defined]
    rows = all_rows(session, sa_select(*columns).where(*where))
    keys = [column.key for column in columns]
    new_instance = sa_inspect(model).class_manager.new_instance
    instances = []
    for row in rows:
        instance = new_instance()
        instance.__dict__.update(zip(keys, row, strict=True))
        instances.append(instance)
    return instances


# --- Releasing a request's connection between its steps --------------------
#
# A synchronous request runs in several steps on the thread pool (each sync
# dependency, the endpoint, the response's validation), waiting for a thread
# between them. A transaction left open by one step keeps its connection out
# of the pool while the request waits for the next thread, and with more
# requests in flight than threads, every thread ends up waiting for a
# connection held by a request waiting for a thread, until the pool's wait
# runs out (503 database_busy). So each sync step that only read ends its
# transaction in its own thread before it returns (`ends_read_transaction`
# for dependencies, `app/api/routing.py` for endpoints).

# session.info key: the session sent a write to the database in its current
# transaction (a flush, or an INSERT, UPDATE or DELETE statement).
_WROTE = "perchtail_wrote"


@event.listens_for(OrmSession, "after_flush")
def _note_flush(session: OrmSession, _flush_context) -> None:
    session.info[_WROTE] = True


@event.listens_for(OrmSession, "do_orm_execute")
def _note_statement(state) -> None:
    if state.is_select:
        return
    statement = state.statement
    if isinstance(statement, TextClause) and statement.text.lstrip()[:6].upper() == "SELECT":
        return
    # Anything else that isn't a plain SELECT is counted as a write.
    state.session.info[_WROTE] = True


@event.listens_for(OrmSession, "after_transaction_end")
def _forget_writes(session: OrmSession, transaction) -> None:
    if transaction.parent is None:
        session.info.pop(_WROTE, None)


def wrote_in_transaction(session: Session) -> bool:
    """Whether the session has writes pending (new, changed or deleted
    objects) or already sent in its current transaction."""
    return bool(session.new or session.dirty or session.deleted or session.info.get(_WROTE))


def end_read_transaction(session: Session, name: str) -> None:
    """Ends the session's transaction, as `end_transaction`, when it wrote
    nothing: its connection goes back to the pool and what it loaded is kept.
    A transaction that wrote is left as it is, so this change commits
    nothing: the step's caller commits it, or the session's close rolls it
    back. `name` is the step's, for the DEBUG line saying so."""
    if not session.in_transaction():
        return
    if wrote_in_transaction(session):
        logger.debug("db.transaction_kept_open", step=name)
        return
    end_transaction(session)


def sessions_of(values) -> list[Session]:
    """The sessions among `values`: each Session, and the session each
    loaded model (a User, a Source...) belongs to, once each."""
    found: dict[int, Session] = {}
    for value in values:
        if isinstance(value, OrmSession):
            found.setdefault(id(value), value)
            continue
        state = sa_inspect(value, raiseerr=False)
        owner = getattr(state, "session", None) if isinstance(state, InstanceState) else None
        if isinstance(owner, OrmSession):
            found.setdefault(id(owner), owner)
    return list(found.values())


def run_step(call: Callable[..., Any], name: str, args: tuple, kwargs: dict) -> Any:
    """Runs a synchronous dependency or endpoint, then ends the read
    transaction of every session among its arguments; when it raises, rolls
    them back first, as the session's close would, so no connection waits
    with the exception for the next step."""
    try:
        result = call(*args, **kwargs)
    except BaseException:
        for session in sessions_of([*args, *kwargs.values()]):
            session.rollback()
        raise
    for session in sessions_of([*args, *kwargs.values()]):
        end_read_transaction(session, name)
    return result


# Marks a callable wrapped by `ends_read_transaction` (or by the route class
# of app/api/routing.py), for tests/test_db_connection_steps.py.
ENDS_READ_TRANSACTION = "__perchtail_ends_read_transaction__"


def ends_read_transaction(call: Callable[..., Any]) -> Callable[..., Any]:
    """Decorator for a synchronous FastAPI dependency given a Session, or a
    model loaded by one (a User whose relationships it reads): when it
    returns, the read transaction of each such session ends in the
    dependency's own thread (`end_read_transaction`); when it raises, they
    are rolled back. FastAPI reads the signature through `__wrapped__`."""
    if getattr(call, ENDS_READ_TRANSACTION, False):
        return call
    name = getattr(call, "__qualname__", repr(call))

    @functools.wraps(call)
    def wrapper(*args, **kwargs):
        return run_step(call, name, args, kwargs)

    setattr(wrapper, ENDS_READ_TRANSACTION, True)
    return wrapper
