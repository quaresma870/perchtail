"""A per-process cache of each user's resolved access between requests.

`app.auth.rbac.user_access_lookup` builds a `UserAccessLookup` (a user's
principals, every grant they hold and the folder tree, in a fixed number of
queries) once per session. Every authenticated request that decides access
paid those queries again. This module keeps the built lookups between
requests, keyed by user and role, and serves one only while nothing that
decides access has been committed since it was built:

- a process-wide **generation**, raised in `after_commit` of every
  transaction that wrote to a table that decides access (`ACCESS_TABLES`), so
  any such write invalidates every cached lookup at once, before the commit
  returns to the code that asked for it (and so before the response of the
  request that revoked an access);
- an entry is stored with the generation read when its session's
  transaction began (or, with no transaction open, just before it is built),
  never with the one current when it is stored: a lookup whose reads may
  predate a commit is never served after that commit;
- `UserAccessLookup.still_current` still applies: a lookup holding a
  temporary grant that has expired, or older than `LOOKUP_MAX_AGE`, is built
  again;
- a session that wrote to an access table in its current transaction
  neither reads nor fills the cache, so a request deciding with its own
  uncommitted change sees it.

What counts as a write to an access table: inserting or deleting a row of any
table in `ACCESS_TABLES`; updating a row of a table listed with every column
(`ALL_COLUMNS`); updating one of the listed access columns of `user`,
`source` or `folder` (whose other columns, `STATE_COLUMNS`, are written all
the time by sign-ins, source checks, the file-name index and agents). Writes
are seen through the mapper's flush events (`after_insert`, `after_update`,
`after_delete`, which also see ORM cascades) and, for statements, through
`do_orm_execute` (bulk INSERT, UPDATE and DELETE on those tables, and any
text statement naming one).

Only writes made through a SQLAlchemy session of this process are seen. With
one PerchTail process per database, that is every write except SQL run by
hand while PerchTail runs, which is seen after `LOOKUP_MAX_AGE`
(docs/troubleshooting.md).

`ACCESS_CACHE_ENABLED=false` turns the cache off: lookups are built once per
session, as before (the startup log warns).
"""

import re
import threading
from collections import OrderedDict
from collections.abc import Hashable
from typing import Any

from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Mapper, object_session
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.sql.dml import Delete, Insert, Update
from sqlalchemy.sql.elements import TextClause

# Every column of the table decides access.
ALL_COLUMNS = None

# Table -> the columns that decide access, or ALL_COLUMNS. Inserting or
# deleting a row of any of these tables always invalidates. By table name, so
# bulk statements are matched by their table too; tests/test_access_cache.py
# checks the names against the models.
ACCESS_TABLES: dict[str, frozenset[str] | None] = {
    "role": ALL_COLUMNS,  # is_super_admin, global capabilities
    "rolegrant": ALL_COLUMNS,
    "group_grant": ALL_COLUMNS,
    "user_grant": ALL_COLUMNS,
    "temporary_grant": ALL_COLUMNS,
    # Members change on group edits and on every SSO sign-in's group sync.
    "user_group_member": ALL_COLUMNS,
    # Deleting a group deletes its members and grants.
    "user_group": ALL_COLUMNS,
    # Deleting a customer deletes its folders, sources and grants.
    "customer": ALL_COLUMNS,
    "user": frozenset({"role_id", "active"}),
    "source": frozenset({"folder_id", "customer_id", "is_system", "enabled"}),
    "folder": frozenset({"parent_folder_id", "customer_id"}),
}

# The other columns of the tables listed by column: updating them doesn't
# invalidate. Every column of those tables is in exactly one of the two lists
# (tests/test_access_cache.py), so a new column has to be classified. `id`
# never changes; a row's insert or delete invalidates anyway.
STATE_COLUMNS: dict[str, frozenset[str]] = {
    "user": frozenset(
        {
            "id",
            "username",
            "password_hash",
            "display_name",
            "email",
            "preferences",
            "auth_provider",
            "external_issuer",
            "external_id",
            "last_login_at",
            "sso_role_group",
            "must_change_password",
            "password_changed_at",
            "mfa_enabled",
            "mfa_secret_encrypted",
            "mfa_enrolled_at",
            "mfa_last_used_step",
        }
    ),
    "source": frozenset(
        {
            "id",
            "name",
            "protocol",
            "host",
            "port",
            "credential_ref",
            "credential_updated_at",
            "base_path",
            "roots",
            "winrm_scheme",
            "winrm_configuration",
            "tls_ca_pem",
            "smb_require_signing",
            "smb_encrypt",
            "agent_token_hash",
            "agent_last_seen_at",
            "agent_os",
            "agent_version",
            "agent_features",
            "agent_upgrade_policy",
            "agent_upgrade_failures",
            "status",
            "status_checked_at",
            "status_message",
            "check_failures",
            "check_backoff_until",
            "name_index_enabled",
            "name_indexed_at",
            "name_index_files",
            "name_index_message",
        }
    ),
    "folder": frozenset({"id", "name"}),
}

ACCESS_CACHE_MAX_USERS = 1000

# session.info keys: the current transaction wrote to an access table; the
# generation when the current transaction began.
_WROTE_ACCESS = "perchtail_wrote_access"
_GENERATION_AT_BEGIN = "perchtail_access_generation_at_begin"


class AccessCache:
    """Built `UserAccessLookup`s by key, valid for one generation. Thread
    safe: the lock guards the entries and the counters, never a query. The
    lookups themselves are immutable once built and are shared between
    threads."""

    def __init__(self, max_entries: int = ACCESS_CACHE_MAX_USERS) -> None:
        self._lock = threading.Lock()
        self._entries: OrderedDict[Hashable, tuple[int, Any]] = OrderedDict()
        self._generation = 0
        self._max_entries = max_entries
        self.hits = 0
        self.misses = 0
        self.invalidations = 0

    def generation(self) -> int:
        with self._lock:
            return self._generation

    def invalidate(self) -> None:
        with self._lock:
            self._generation += 1
            self.invalidations += 1
            self._entries.clear()

    def get(self, key: Hashable, still_current) -> Any | None:
        """The lookup stored under `key` for the current generation, if
        `still_current(lookup)` says it may still be used; counts a hit or a
        miss."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry[0] == self._generation:
                lookup = entry[1]
                if still_current(lookup):
                    self._entries.move_to_end(key)
                    self.hits += 1
                    return lookup
            if entry is not None:
                del self._entries[key]
            self.misses += 1
            return None

    def put(self, key: Hashable, generation: int, lookup: Any, servable) -> None:
        """Stores `lookup`, built from reads made at `generation` or later;
        dropped when the generation has moved on since. First drops, from
        the least recently used on, the entries `servable(lookup)` says can
        no longer be served (older than `LOOKUP_MAX_AGE`), stopping at the
        first that can: entries are kept in the order they were last stored
        or served, and one served was young then, so what stays behind a
        servable entry is at most twice `LOOKUP_MAX_AGE` old."""
        with self._lock:
            if generation != self._generation:
                return
            while self._entries:
                oldest_key, (_generation, oldest) = next(iter(self._entries.items()))
                if servable(oldest):
                    break
                del self._entries[oldest_key]
            self._entries[key] = (generation, lookup)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {
                "entries": len(self._entries),
                "hits": self.hits,
                "misses": self.misses,
                "invalidations": self.invalidations,
            }


_cache = AccessCache()


def get_access_cache() -> AccessCache:
    return _cache


def enabled() -> bool:
    from app.config import get_settings

    return get_settings().access_cache_enabled


def wrote_access(session: OrmSession) -> bool:
    """Whether the session's current transaction wrote to an access table."""
    return bool(session.info.get(_WROTE_ACCESS))


def generation_for_build(session: OrmSession) -> int | None:
    """The generation a lookup built now in `session` may be stored with:
    the one when its transaction began (its reads may see nothing newer), or
    the current one when no transaction is open (the build's first query
    begins one, after this). None when it can't be told."""
    if session.in_transaction():
        return session.info.get(_GENERATION_AT_BEGIN)
    return _cache.generation()


def reset_for_tests() -> None:
    """Forgets every cached lookup: for test suites that empty or replace the
    database without going through a session (a TRUNCATE on a connection,
    a new database file under the same ids)."""
    _cache.clear()


def _mark(session: OrmSession | None) -> None:
    if session is not None:
        session.info[_WROTE_ACCESS] = True


# --- Seeing the writes -------------------------------------------------------


def _changed_access_column(target: Any, columns: frozenset[str]) -> bool:
    attrs = sa_inspect(target).attrs
    return any(attrs[name].history.has_changes() for name in columns if name in attrs)


def _table(mapper) -> str | None:
    table = getattr(mapper, "local_table", None)
    return getattr(table, "name", None)


# Listened on every mapper and filtered by table, so this module needs no
# model imported.
@event.listens_for(Mapper, "after_insert")
@event.listens_for(Mapper, "after_delete")
def _after_insert_or_delete(mapper, _connection, target) -> None:
    if _table(mapper) in ACCESS_TABLES:
        _mark(object_session(target))


@event.listens_for(Mapper, "after_update")
def _after_update(mapper, _connection, target) -> None:
    table = _table(mapper)
    if table not in ACCESS_TABLES:
        return
    columns = ACCESS_TABLES[table]
    if columns is ALL_COLUMNS or _changed_access_column(target, columns):
        _mark(object_session(target))


_TABLE_NAME_IN_TEXT = re.compile(
    r"\b(" + "|".join(re.escape(name) for name in sorted(ACCESS_TABLES)) + r")\b", re.IGNORECASE
)


def _set_columns(statement: Update) -> set[str]:
    names: set[str] = set()
    values = getattr(statement, "_values", None) or {}
    ordered = getattr(statement, "_ordered_values", None) or ()
    for key in [*values, *(k for k, _ in ordered)]:
        names.add(key if isinstance(key, str) else getattr(key, "key", str(key)))
    return names


def statement_writes_access(statement: Any) -> bool:
    """Whether a statement run through a session writes to an access table:
    any INSERT or DELETE on one; an UPDATE on a table listed with every
    column, or setting one of its access columns (an UPDATE whose columns
    can't be told counts); a text statement other than a SELECT naming one."""
    if isinstance(statement, TextClause):
        text = statement.text.lstrip()
        if text[:6].upper() == "SELECT":
            return False
        return _TABLE_NAME_IN_TEXT.search(text) is not None
    if not isinstance(statement, Insert | Update | Delete):
        return False
    table = getattr(statement.table, "name", None)
    if table not in ACCESS_TABLES:
        return False
    if isinstance(statement, Insert | Delete):
        return True
    columns = ACCESS_TABLES[table]
    if columns is ALL_COLUMNS:
        return True
    set_columns = _set_columns(statement)
    return not set_columns or bool(set_columns & columns)


@event.listens_for(OrmSession, "do_orm_execute")
def _note_statement(state) -> None:
    if state.is_select:
        return
    if statement_writes_access(state.statement):
        _mark(state.session)


@event.listens_for(OrmSession, "after_transaction_create")
def _note_begin(session, transaction) -> None:
    # The session's transaction is created before it takes a connection and
    # before its first read, so no read of it predates this generation.
    if transaction.parent is None:
        session.info[_GENERATION_AT_BEGIN] = _cache.generation()


@event.listens_for(OrmSession, "after_commit")
def _invalidate_after_commit(session) -> None:
    # Runs before after_transaction_end, where the mark is forgotten, and
    # before commit() returns to its caller.
    if session.info.pop(_WROTE_ACCESS, None):
        _cache.invalidate()


@event.listens_for(OrmSession, "after_transaction_end")
def _forget_transaction(session, transaction) -> None:
    if transaction.parent is None:
        session.info.pop(_WROTE_ACCESS, None)
        session.info.pop(_GENERATION_AT_BEGIN, None)
