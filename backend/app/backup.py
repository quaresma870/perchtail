"""Encrypted online backups, their verification and restore.

    python -m app.backup create [--reason manual|scheduled|pre-upgrade]
    python -m app.backup verify <file>
    python -m app.backup restore <file> [--force]
    python -m app.backup list

`create` runs while PerchTail runs. On SQLite it copies the database with
SQLite's online backup API (one consistent snapshot, writers keep going).
On PostgreSQL it copies every table of the models, with their ids, into a
new SQLite file, from one `REPEATABLE READ READ ONLY` transaction (one
consistent snapshot, writers keep going; app/db_copy.py). Either way the
copy is checked with `PRAGMA quick_check` and packed in a tar with the
credential salt, SSH known_hosts and a manifest (format, database engine,
app version, Alembic revision, UTC time, reason and the SHA-256 of every
file). The tar is always encrypted before it reaches the disk, and written
under a temporary name renamed into place at the end, readable by
PerchTail's user only.

Archive format (`.ptbackup`, version 1):

- a header in clear: `PTBK`, the format version (1), which key was used
  (0: CREDENTIAL_ENCRYPTION_KEY, 1: BACKUP_ENCRYPTION_KEY), a random 16-byte
  salt and a random 8-byte nonce prefix;
- the tar, encrypted with AES-256-GCM in blocks of 1 MiB. The key is
  HKDF-SHA256 of the chosen secret with that salt and the info
  `perchtail-backup-v1`. Each block's nonce is the prefix followed by the
  block's index (4 bytes, big-endian); its associated data is the header,
  the index and a byte that is 1 on the last block only, so an archive that
  was truncated, had blocks removed or reordered, or a changed header fails
  to decrypt. The key never enters the archive or the logs.

`restore` needs PerchTail stopped (it takes the instance lock, app/
instance_lock.py), verifies the whole archive first, refuses a database at
an Alembic revision this version doesn't know, and checks that the current
CREDENTIAL_ENCRYPTION_KEY decrypts a credential stored in the backup
(`--force` skips only that check, never the archive's authentication).
Then it moves DATA_DIR aside to `<DATA_DIR>.before-restore-<time>` and puts
the backup's files in a fresh DATA_DIR. On PostgreSQL it also takes the
database's own lock (no PerchTail on that database either) and, in one
transaction, empties every table and fills it from the backup; that
transaction is committed only once DATA_DIR has been swapped, and a failure
anywhere rolls it back and puts DATA_DIR back as it was. The database must
be empty (it is migrated first) or at this version's revision, and the
backup made at this version's revision. When it refuses, nothing changes.

A backup is restored on the database engine it was made on. The manifest
says which (`database`), and its format is 1 on SQLite and 2 on PostgreSQL,
so a version without PostgreSQL support refuses a PostgreSQL backup as an
unknown format. `verify` and `restore` refuse a backup of the other engine;
moving from SQLite to PostgreSQL is `python -m app.migrate_database`.

Each action is audited (`backup.create`, `backup.verify`, `backup.restore`)
with the file name, the reason and the result. A restore replaces the
database it would be audited in, so it is logged, and the first instance
that starts on the restored database writes the audit entry.

The database part goes through a small per-engine interface
(DatabaseDialect): SqliteDialect and PostgresDialect."""

import argparse
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app import instance_lock, jobs
from app.config import Settings, get_settings
from app.logging_config import get_logger
from app.version import APP_VERSION

logger = get_logger(__name__)

REASONS = ("manual", "scheduled", "pre-upgrade")
PRE_UPGRADE_KEEP = 3
SUFFIX = ".ptbackup"

MAGIC = b"PTBK"
FORMAT_VERSION = 1
# The manifest's format follows the database engine, so a version that
# knows SQLite only refuses a PostgreSQL backup as an unknown format.
MANIFEST_FORMAT = 1
MANIFEST_FORMAT_POSTGRESQL = 2
_MANIFEST_ENGINES = {MANIFEST_FORMAT: "sqlite", MANIFEST_FORMAT_POSTGRESQL: "postgresql"}
_ENGINE_NAMES = {"sqlite": "SQLite", "postgresql": "PostgreSQL"}
KEY_CREDENTIAL = 0
KEY_BACKUP = 1
_KEY_NAMES = {KEY_CREDENTIAL: "CREDENTIAL_ENCRYPTION_KEY", KEY_BACKUP: "BACKUP_ENCRYPTION_KEY"}
HKDF_INFO = b"perchtail-backup-v1"
SALT_BYTES = 16
NONCE_PREFIX_BYTES = 8
HEADER_BYTES = len(MAGIC) + 1 + 1 + SALT_BYTES + NONCE_PREFIX_BYTES
BLOCK_BYTES = 1 << 20
TAG_BYTES = 16
_MAX_BLOCKS = 1 << 32

MANIFEST_NAME = "manifest.json"
SALT_NAME = "credential_salt"
KNOWN_HOSTS_NAME = "ssh_known_hosts"
# Left in a restored DATA_DIR for the first start to audit (record_pending_restore).
RESTORE_MARKER = ".restored.json"

ROOT_REFUSAL = "run it as the perchtail user (docker compose exec -u perchtail ...)"

_NAME = re.compile(
    r"^perchtail-(?P<version>.+)-(?P<stamp>\d{8}T\d{6}Z)-(?P<reason>manual|scheduled|pre-upgrade)"
    + re.escape(SUFFIX)
    + r"$"
)
_STAMP = "%Y%m%dT%H%M%SZ"

# One create at a time in this process (the scheduled job and nothing else
# share it; a CLI run is its own process with its own file name).
_create_lock = threading.Lock()


class BackupError(RuntimeError):
    """A backup that can't be made, verified or restored. The message says
    why, for the person running the command."""


class RestoreFailedError(BackupError):
    """A restore that failed once it had started: the database's
    transaction was rolled back and DATA_DIR put back (`undone`), or a step
    of that couldn't be undone (logged as backup.restore_undo_failed).
    `kind` is the error's type, for the log."""

    def __init__(self, detail: str, *, kind: str, undone: bool = True):
        self.kind = kind
        self.undone = undone
        if undone:
            message = (
                f"the restore failed and was undone, the database and DATA_DIR are as they "
                f"were: {detail}"
            )
        else:
            message = (
                f"the restore failed and couldn't all be undone ({detail}): before starting "
                "PerchTail, check DATA_DIR and its before-restore copy against the log's "
                "backup.restore_undo_failed"
            )
        super().__init__(message)


# --- Database dialects -----------------------------------------------------


class DatabaseDialect(Protocol):
    """What a backup needs from the database (SqliteDialect,
    PostgresDialect). The database's copy in an archive is a SQLite file on
    both engines, so the checks on it are the same."""

    engine: str  # "sqlite" or "postgresql", as the manifest names it
    manifest_format: int
    member: str  # the database's name inside the archive

    def target(self) -> Path | None:
        """The database file a restore replaces, or None for a database
        server."""

    def snapshot(self, dest: Path) -> None:
        """A consistent copy of the live database, written to dest."""

    def check(self, path: Path) -> None:
        """Raises BackupError when the copy at path is damaged."""

    def revision(self, path: Path) -> str | None:
        """The Alembic revision of the copy at path."""

    def clear_companions(self) -> None:
        """Removes files the database engine keeps next to its file."""

    def audit_chain(self, path: Path) -> tuple[bool, int | None]:
        """Whether the copy at path holds a started audit hash chain (a
        signed row or a purge anchor), and its lowest signed row."""

    def establish_chain_tip(self, path: Path, key: bytes) -> bool:
        """Stores the signed audit chain tip in the copy at path when it
        has none; whether the copy holds one afterwards."""

    def check_restorable(self, revision: str | None) -> None:
        """Raises BackupError when a copy at this revision can't be
        restored on this engine."""

    def loaded(self, path: Path, settings: Settings) -> Any:
        """A context manager: the copy at path put into the database in an
        open transaction, yielding the function that commits it. Leaving it
        without that call, or with an exception, rolls it back."""


class _SqliteCopy:
    """The checks on the database's copy in an archive, a SQLite file on
    both engines."""

    member = "perchtail.db"

    def check(self, path: Path) -> None:
        try:
            connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                rows = connection.execute("PRAGMA quick_check").fetchall()
            finally:
                connection.close()
        except sqlite3.DatabaseError as exc:
            raise BackupError(f"the database in the backup is damaged: {exc}") from None
        if [row[0] for row in rows] != ["ok"]:
            detail = "; ".join(str(row[0]) for row in rows[:3])
            raise BackupError(f"the database in the backup failed quick_check: {detail}")

    def revision(self, path: Path) -> str | None:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        except sqlite3.OperationalError:
            return None
        finally:
            connection.close()
        return row[0] if row else None

    def audit_chain(self, path: Path) -> tuple[bool, int | None]:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            first = connection.execute(
                "SELECT MIN(id) FROM auditlog WHERE row_hash IS NOT NULL"
            ).fetchone()[0]
            anchor = connection.execute(
                "SELECT 1 FROM audit_chain_state "
                "WHERE anchor_hash IS NOT NULL OR anchor_row_id IS NOT NULL LIMIT 1"
            ).fetchone()
        except sqlite3.OperationalError:
            # A database from before the chain existed.
            return False, None
        finally:
            connection.close()
        return first is not None or anchor is not None, first

    def establish_chain_tip(self, path: Path, key: bytes) -> bool:
        """Stores the signed audit chain tip (app.audit_hash_chain) in the
        copy at path when it has none (a backup made before the tip
        existed), from its newest signed row or its purge anchor, under the
        chain key `key`. Returns whether the copy holds a tip afterwards;
        False for a copy whose schema predates the tip, which the first
        start after the restore establishes once migrated."""
        from app.audit_hash_chain import compute_tip_mac

        connection = sqlite3.connect(path)
        try:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(audit_chain_state)")}
            if not {"tip_hash", "tip_mac"} <= columns:
                return False
            state = connection.execute(
                "SELECT id, tip_mac, anchor_hash FROM audit_chain_state ORDER BY id LIMIT 1"
            ).fetchone()
            if state is not None and state[1] is not None:
                return True
            newest = connection.execute(
                "SELECT row_hash FROM auditlog WHERE row_hash IS NOT NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
            tip_hash = newest[0] if newest is not None else (state[2] if state else None)
            if tip_hash is None:
                return False
            tip_mac = compute_tip_mac(key, tip_hash)
            if state is None:
                connection.execute(
                    "INSERT INTO audit_chain_state (status, race_break_count, known_break_count, "
                    "tip_hash, tip_mac) VALUES ('unknown', 0, 0, ?, ?)",
                    (tip_hash, tip_mac),
                )
            else:
                connection.execute(
                    "UPDATE audit_chain_state SET tip_hash = ?, tip_mac = ? WHERE id = ?",
                    (tip_hash, tip_mac, state[0]),
                )
            connection.commit()
            return True
        finally:
            connection.close()


_COMPANIONS = ("-wal", "-shm", "-journal")


class SqliteDialect(_SqliteCopy):
    engine = "sqlite"
    manifest_format = MANIFEST_FORMAT
    _busy_timeout = 30

    def __init__(self, path: Path):
        self._path = path

    def target(self) -> Path:
        return self._path

    def snapshot(self, dest: Path) -> None:
        if not self._path.is_file():
            raise BackupError(f"the database {self._path} doesn't exist")
        source = sqlite3.connect(self._path, timeout=self._busy_timeout)
        try:
            copy = sqlite3.connect(dest)
            try:
                # pages=-1: the whole database in one step, so the copy is one
                # consistent snapshot while writers keep going (WAL).
                source.backup(copy, pages=-1)
                # A self-contained file, without a -wal to go with it; the app
                # switches it back to WAL when it opens it.
                copy.execute("PRAGMA journal_mode=DELETE")
            finally:
                copy.close()
        finally:
            source.close()

    def clear_companions(self) -> None:
        for suffix in _COMPANIONS:
            self._path.with_name(self._path.name + suffix).unlink(missing_ok=True)

    def check_restorable(self, revision: str | None) -> None:
        """Any known revision: the file is put in place as it is, and the
        next start migrates it."""

    @contextmanager
    def loaded(self, path: Path, settings: Settings) -> Iterator[Callable[[], None]]:
        # The file is the database: it is moved into place with DATA_DIR.
        yield lambda: None


def _head_revision() -> str:
    from alembic.script import ScriptDirectory

    from app.schema_version import MIGRATIONS_DIR

    return ScriptDirectory(str(MIGRATIONS_DIR)).get_current_head()


def _failure(exc: BaseException) -> str:
    """What went wrong in a restore, without any value read from the
    database: a file error says which file, a database error its kind."""
    if isinstance(exc, OSError):
        return str(exc)
    return _database_failure(exc)


def _database_failure(exc: BaseException) -> str:
    """A database error, described without the values of the statement or
    its rows (they may be secrets or password hashes)."""
    from sqlalchemy.exc import DBAPIError

    from app import db_copy

    if isinstance(exc, db_copy.TableCopyError):
        return str(exc)
    if isinstance(exc, DBAPIError):
        return db_copy.describe_database_error(exc)
    return type(exc).__name__


class PostgresDialect(_SqliteCopy):
    """PostgreSQL: the backup holds a SQLite file with every table of the
    models (app/db_copy.py), written from one REPEATABLE READ READ ONLY
    transaction, with alembic_version at the database's revision. Rows are
    read and written through this version's models, so only a database, and
    a backup, at this version's revision is copied."""

    engine = "postgresql"
    manifest_format = MANIFEST_FORMAT_POSTGRESQL
    # A table locked by something else (a psql session left in a
    # transaction) fails the restore instead of holding it forever.
    _lock_timeout = "30s"

    def __init__(self, url: str, replace_newer_schema: bool = False):
        self._url = url
        # Restore over a database a newer PerchTail migrated: its tables are
        # dropped and this version's schema created in the restore's own
        # transaction (_drop_newer_schema). Off unless asked for.
        self.replace_newer_schema = replace_newer_schema

    def target(self) -> None:
        return None

    def _engine(self) -> Any:
        from app.migrate_database import postgresql_engine

        return postgresql_engine(self._url)

    def check_server(self, settings: Settings) -> None:
        """Refuses a server PerchTail wouldn't start on (app/db.py)."""
        from sqlalchemy.exc import SQLAlchemyError

        from app.db import DatabaseServerRefusedError, check_database_server

        engine = self._engine()
        try:
            check_database_server(engine, logger, settings)
        except DatabaseServerRefusedError as exc:
            raise BackupError(str(exc)) from None
        except SQLAlchemyError as exc:
            raise BackupError(
                f"couldn't reach the PostgreSQL database: {_database_failure(exc)}"
            ) from None
        finally:
            engine.dispose()

    def snapshot(self, dest: Path) -> None:
        from alembic.runtime.migration import MigrationContext
        from sqlalchemy import create_engine
        from sqlalchemy.exc import SQLAlchemyError
        from sqlalchemy.pool import NullPool
        from sqlmodel import SQLModel

        from app import db_copy

        # An empty file is an empty SQLite database: created first, so it is
        # readable by PerchTail's user only from the start.
        _open_private(dest).close()

        def connect():
            connection = sqlite3.connect(dest, check_same_thread=False)
            # A copy that fails half-way is deleted: it needs no journal.
            connection.execute("PRAGMA journal_mode=OFF")
            connection.execute("PRAGMA synchronous=OFF")
            return connection

        source_engine = self._engine()
        copy_engine = create_engine(
            "sqlite://", creator=connect, poolclass=NullPool, hide_parameters=True
        )
        try:
            with source_engine.connect() as source:
                # One snapshot of every table, which writers don't wait for.
                source.execution_options(
                    isolation_level="REPEATABLE READ", postgresql_readonly=True
                )
                with source.begin():
                    revision = MigrationContext.configure(source).get_current_revision()
                    head = _head_revision()
                    if revision != head:
                        raise BackupError(
                            f"the PostgreSQL database is at revision {revision}, and PerchTail "
                            f"{APP_VERSION} backs up a database at revision {head} only: run "
                            "the backup with the version that runs on this database"
                        )
                    with copy_engine.begin() as copy:
                        SQLModel.metadata.create_all(copy)
                        copy.exec_driver_sql(
                            "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, "
                            "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
                        )
                        copy.exec_driver_sql(
                            "INSERT INTO alembic_version (version_num) VALUES (?)", (revision,)
                        )
                        expected = db_copy.table_counts(source)
                        copied = db_copy.copy_tables(source, copy)
                    if copied != expected:
                        raise BackupError(
                            "the copy of the PostgreSQL database doesn't hold the rows it read"
                        )
        except (SQLAlchemyError, db_copy.TableCopyError) as exc:
            raise BackupError(
                f"couldn't copy the PostgreSQL database: {_database_failure(exc)}"
            ) from None
        finally:
            copy_engine.dispose()
            source_engine.dispose()

    def clear_companions(self) -> None:
        """Nothing next to a database server."""

    def check_restorable(self, revision: str | None) -> None:
        head = _head_revision()
        if revision != head:
            raise BackupError(
                f"the backup's database is at revision {revision}, and PerchTail {APP_VERSION} "
                f"restores a PostgreSQL backup at revision {head} only: restore it with the "
                "version that made it, into an empty database, then start this version"
            )

    @contextmanager
    def loaded(self, path: Path, settings: Settings) -> Iterator[Callable[[], None]]:
        from sqlalchemy.exc import SQLAlchemyError

        from app import db_copy
        from app.migrate_database import read_only_engine

        self.check_server(settings)
        engine = self._engine()
        source_engine = read_only_engine(path)
        try:
            try:
                database_lock = instance_lock.acquire_database(engine)
            except instance_lock.DatabaseLockHeldError as exc:
                who = ", ".join(f"{key}={value}" for key, value in exc.holder.items())
                raise BackupError(
                    f"PerchTail is running on this PostgreSQL database ({who or 'unknown'}); "
                    "stop it before restoring"
                ) from None
            except SQLAlchemyError as exc:
                raise BackupError(
                    f"couldn't reach the PostgreSQL database: {_database_failure(exc)}"
                ) from None
            try:
                with engine.connect() as target, source_engine.connect() as source:
                    transaction = target.begin()
                    try:
                        try:
                            self._replace(source, target)
                        except (SQLAlchemyError, db_copy.TableCopyError) as exc:
                            raise RestoreFailedError(
                                _database_failure(exc), kind=type(exc).__name__
                            ) from None
                        yield transaction.commit
                    finally:
                        if transaction.is_active:
                            transaction.rollback()
            finally:
                if database_lock is not None:
                    database_lock.release()
        finally:
            source_engine.dispose()
            engine.dispose()

    def _replace(self, source: Any, target: Any) -> None:
        """Every table of the models emptied and filled from the backup's
        copy, in target's open transaction; an empty database is migrated
        to this version's schema first."""
        from alembic.runtime.migration import MigrationContext
        from sqlalchemy import text

        from app import db_copy
        from app.migrate_database import upgrade_to_head

        current = MigrationContext.configure(target).get_current_revision()
        head = _head_revision()
        if self.replace_newer_schema:
            self._drop_newer_schema(target, current)
            upgrade_to_head(target)
        elif current is None:
            upgrade_to_head(target)
        elif current != head:
            from app.schema_version import is_known_revision

            hint = (
                "; it was migrated by a newer PerchTail: add --replace-newer-schema to replace it"
                if not is_known_revision(current)
                else ""
            )
            raise BackupError(
                f"the PostgreSQL database is at revision {current}, not {head}: restore into a "
                "new, empty database (drop and create it again), or start this version on it "
                f"once first{hint}"
            )
        target.execute(text(f"SET LOCAL lock_timeout = '{self._lock_timeout}'"))
        tables = db_copy.existing_tables(target)
        missing = sorted({t.name for t in db_copy.app_tables()} - {t.name for t in tables})
        if missing:
            raise BackupError(
                "the PostgreSQL database lacks PerchTail's tables " + ", ".join(missing)
            )
        quote = target.dialect.identifier_preparer.quote
        # Names from the models, quoted. No CASCADE: a table of something
        # else that points at one of PerchTail's fails the restore rather
        # than being emptied with it.
        target.execute(
            text("TRUNCATE " + ", ".join(quote(table.name) for table in tables))  # nosec B608
        )
        expected = db_copy.table_counts(source)
        copied = db_copy.copy_tables(source, target)
        db_copy.reset_sequences(target)
        if copied != expected or db_copy.table_counts(target) != expected:
            raise BackupError("the restored PostgreSQL database doesn't hold the backup's rows")

    def _drop_newer_schema(self, target: Any, current: str | None) -> None:
        """--replace-newer-schema: in target's open transaction, drops the
        tables and sequences of the current schema that the connected role
        owns, alembic_version included, so that this version's schema can be
        created in their place. Refuses, changing nothing, when the database
        isn't at a revision a newer PerchTail made (the normal restore is
        for that), or when the schema holds a table or sequence of another
        role. Objects that belong to an extension (pg_trgm's) are kept."""
        from sqlalchemy import text

        from app.schema_version import is_known_revision

        if current is None or is_known_revision(current):
            raise BackupError(
                f"the PostgreSQL database is at revision {current}, which PerchTail "
                f"{APP_VERSION} knows: restore without --replace-newer-schema"
            )
        target.execute(text(f"SET LOCAL lock_timeout = '{self._lock_timeout}'"))
        relations = target.execute(
            text(
                "SELECT c.relname, c.relkind, pg_get_userbyid(c.relowner) = current_user "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'S') "
                "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass "
                "AND d.objid = c.oid AND d.deptype = 'e') "
                "ORDER BY c.relname"
            )
        ).all()
        others = [name for name, _kind, ours in relations if not ours]
        if others:
            raise BackupError(
                "the PostgreSQL schema holds tables or sequences of another role ("
                + ", ".join(others[:10])
                + "): --replace-newer-schema drops only a schema that is PerchTail's alone"
            )
        quote = target.dialect.identifier_preparer.quote
        tables = [quote(name) for name, kind, _ours in relations if kind in ("r", "p")]
        # No CASCADE: something else that depends on these tables (a view)
        # fails the restore instead of being dropped with them.
        if tables:
            target.execute(text("DROP TABLE " + ", ".join(tables)))  # nosec B608
        left = target.execute(
            text(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = current_schema() AND c.relkind = 'S' "
                "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass "
                "AND d.objid = c.oid AND d.deptype = 'e')"
            )
        ).scalars()
        sequences = [quote(name) for name in left]
        if sequences:
            target.execute(text("DROP SEQUENCE " + ", ".join(sequences)))  # nosec B608
        logger.warning(
            "backup.restore_replaced_newer_schema",
            revision=current,
            tables=len(tables),
            sequences=len(sequences),
        )


def dialect_for(settings: Settings, *, replace_newer_schema: bool = False) -> DatabaseDialect:
    """The database the settings name. `replace_newer_schema` is
    PostgreSQL's only (PostgresDialect._drop_newer_schema): on SQLite a
    restore replaces the database file whatever its revision."""
    from app.config import is_postgresql_url

    url = settings.database_url
    if url.startswith("sqlite:///"):
        path = url.removeprefix("sqlite:///")
        if path and path != ":memory:":
            if replace_newer_schema:
                raise BackupError(
                    "--replace-newer-schema is for PostgreSQL: a SQLite restore replaces the "
                    "database file whatever its revision"
                )
            return SqliteDialect(Path(path))
    if is_postgresql_url(url):
        return PostgresDialect(url, replace_newer_schema=replace_newer_schema)
    raise BackupError("backups support a SQLite database file or PostgreSQL only")


# --- Encryption ------------------------------------------------------------


def _secret(settings: Settings, key_kind: int) -> str:
    if key_kind == KEY_BACKUP:
        if not settings.backup_encryption_key:
            raise BackupError(
                "this backup was encrypted with BACKUP_ENCRYPTION_KEY, which isn't set; "
                "set it to the key the backup was made with"
            )
        return settings.backup_encryption_key
    if key_kind == KEY_CREDENTIAL:
        return settings.credential_encryption_key
    raise BackupError("the backup's header names an unknown key; the file was altered")


def _derive_key(secret: str, salt: bytes) -> bytes:
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=HKDF_INFO)
    return hkdf.derive(secret.encode("utf-8"))


def _block_nonce(prefix: bytes, index: int) -> bytes:
    return prefix + index.to_bytes(4, "big")


def _block_aad(header: bytes, index: int, final: bool) -> bytes:
    return header + index.to_bytes(4, "big") + (b"\x01" if final else b"\x00")


class _Encryptor:
    """A write-only stream that encrypts what it's given in 1 MiB blocks.
    finish() writes the last block, which may be empty."""

    def __init__(self, out: BinaryIO, settings: Settings):
        self._out = out
        key_kind = KEY_BACKUP if settings.backup_encryption_key else KEY_CREDENTIAL
        salt = secrets.token_bytes(SALT_BYTES)
        self._prefix = secrets.token_bytes(NONCE_PREFIX_BYTES)
        self._header = MAGIC + bytes([FORMAT_VERSION, key_kind]) + salt + self._prefix
        self._aead = AESGCM(_derive_key(_secret(settings, key_kind), salt))
        self._index = 0
        self._buffer = bytearray()
        out.write(self._header)

    def write(self, data: bytes) -> int:
        self._buffer += data
        # Keep at least one byte back: only finish() knows the last block.
        while len(self._buffer) > BLOCK_BYTES:
            self._emit(bytes(self._buffer[:BLOCK_BYTES]), final=False)
            del self._buffer[:BLOCK_BYTES]
        return len(data)

    def finish(self) -> None:
        self._emit(bytes(self._buffer), final=True)
        self._buffer.clear()

    def _emit(self, block: bytes, *, final: bool) -> None:
        if self._index >= _MAX_BLOCKS:
            raise BackupError("the backup is too large for one archive")
        nonce = _block_nonce(self._prefix, self._index)
        aad = _block_aad(self._header, self._index, final)
        self._out.write(self._aead.encrypt(nonce, block, aad))
        self._index += 1


class _Decryptor:
    """A read-only stream of an archive's plaintext. Every block is
    authenticated before any of it is returned; the end of the file must
    come right after the block marked last."""

    def __init__(self, fh: BinaryIO, settings: Settings):
        self._fh = fh
        header = fh.read(HEADER_BYTES)
        if len(header) < HEADER_BYTES or not header.startswith(MAGIC):
            raise BackupError("not a PerchTail backup (no PTBK header)")
        version, key_kind = header[4], header[5]
        if version != FORMAT_VERSION:
            raise BackupError(f"unknown backup format version {version}")
        salt = header[6 : 6 + SALT_BYTES]
        self._prefix = header[6 + SALT_BYTES :]
        self._header = header
        self.key_name = _KEY_NAMES.get(key_kind, "an unknown key")
        self._aead = AESGCM(_derive_key(_secret(settings, key_kind), salt))
        self._index = 0
        self._done = False
        self._plain = bytearray()
        self._next = fh.read(BLOCK_BYTES + TAG_BYTES)
        if not self._next:
            raise BackupError("the backup is truncated: it has no content after the header")

    def _decrypt_next(self) -> None:
        current = self._next
        self._next = self._fh.read(BLOCK_BYTES + TAG_BYTES)
        final = not self._next
        try:
            plain = self._aead.decrypt(
                _block_nonce(self._prefix, self._index),
                current,
                _block_aad(self._header, self._index, final),
            )
        except (InvalidTag, ValueError):
            if self._index == 0:
                raise BackupError(
                    f"the backup doesn't decrypt with the current {self.key_name}: wrong key, "
                    "or the file was altered"
                ) from None
            raise BackupError(
                f"block {self._index} of the backup failed authentication: the file is "
                "truncated, damaged or was altered"
            ) from None
        self._index += 1
        self._plain += plain
        self._done = final

    def read(self, size: int = -1) -> bytes:
        while not self._done and (size < 0 or len(self._plain) < size):
            self._decrypt_next()
        if size < 0:
            size = len(self._plain)
        out = bytes(self._plain[:size])
        del self._plain[:size]
        return out

    def drain(self) -> None:
        """Authenticates whatever the tar reader didn't need (its padding),
        up to the end of the file."""
        while not self._done:
            self._decrypt_next()
        self._plain.clear()


# --- Names, listing and retention ------------------------------------------


@dataclass(frozen=True)
class BackupInfo:
    name: str
    created_at: datetime
    size_bytes: int
    reason: str
    version: str


def _stamp(now: datetime) -> str:
    return now.astimezone(UTC).strftime(_STAMP)


def backup_name(reason: str, now: datetime) -> str:
    return f"perchtail-{APP_VERSION}-{_stamp(now)}-{reason}{SUFFIX}"


def parse_name(name: str) -> tuple[str, datetime, str] | None:
    """(version, created_at, reason) for a backup's file name, or None."""
    match = _NAME.match(name)
    if match is None:
        return None
    try:
        created = datetime.strptime(match["stamp"], _STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None
    return match["version"], created, match["reason"]


def list_backups(settings: Settings | None = None) -> list[BackupInfo]:
    """The backups in BACKUP_DIR, newest first."""
    settings = settings or get_settings()
    directory = Path(settings.backup_dir)
    found: list[BackupInfo] = []
    try:
        entries = list(directory.iterdir())
    except OSError:
        return []
    for path in entries:
        parsed = parse_name(path.name)
        if parsed is None or not path.is_file():
            continue
        version, created, reason = parsed
        try:
            size = path.stat().st_size
        except OSError:
            continue
        found.append(BackupInfo(path.name, created, size, reason, version))
    found.sort(key=lambda info: (info.created_at, info.name), reverse=True)
    return found


def apply_retention(settings: Settings | None = None) -> list[str]:
    """Keeps the last BACKUP_KEEP manual and scheduled backups and the last
    PRE_UPGRADE_KEEP pre-upgrade ones, deleting only the oldest of each
    kind. Returns the names deleted."""
    settings = settings or get_settings()
    groups: dict[str, list[BackupInfo]] = {"regular": [], "pre-upgrade": []}
    for info in list_backups(settings):
        groups["pre-upgrade" if info.reason == "pre-upgrade" else "regular"].append(info)
    keep = {"regular": max(settings.backup_keep, 1), "pre-upgrade": PRE_UPGRADE_KEEP}
    deleted: list[str] = []
    for kind, infos in groups.items():
        for info in infos[keep[kind] :]:  # newest first
            try:
                (Path(settings.backup_dir) / info.name).unlink()
                deleted.append(info.name)
            except FileNotFoundError:
                pass
    if deleted:
        logger.info("backup.retention_deleted", files=deleted)
    return deleted


# --- Audit -----------------------------------------------------------------


def _audit(action: str, *, file: str, reason: str | None, result: str, error: str | None = None):
    """Best effort: an audit write that fails (no database yet, say) is
    logged and never fails the backup itself. Never the key, never content."""
    metadata: dict[str, Any] = {"file": file, "reason": reason, "result": result}
    if error:
        metadata["error"] = error
    try:
        from sqlmodel import Session

        from app.audit import record_audit_event
        from app.db import engine  # deferred, so tests can patch app.db.engine

        with Session(engine) as session:
            record_audit_event(
                session, user_id=None, action=action, target_type="backup", metadata=metadata
            )
            session.commit()
    except Exception as exc:  # noqa: BLE001 - see docstring
        logger.warning("backup.audit_not_saved", action=action, file=file, error=str(exc))


def record_pending_restore(session, settings: Settings | None = None) -> bool:
    """At startup: audits a restore that left its marker in DATA_DIR, then
    removes the marker. The caller commits."""
    from app.audit import record_audit_event

    settings = settings or get_settings()
    marker = Path(settings.data_dir) / RESTORE_MARKER
    if not marker.is_file():
        return False
    try:
        details = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        details = {}
    if not isinstance(details, dict):
        details = {}
    metadata = {key: details.get(key) for key in ("file", "reason", "result", "restored_at")}
    metadata["result"] = metadata.get("result") or "ok"
    record_audit_event(
        session, user_id=None, action="backup.restore", target_type="backup", metadata=metadata
    )
    marker.unlink(missing_ok=True)
    return True


# --- Create ----------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(BLOCK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sys.platform != "win32":
        os.chmod(path, 0o700)


def _open_private(path: Path) -> BinaryIO:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, "wb")


def _tar_member(tar: tarfile.TarFile, name: str, fh: BinaryIO, size: int, mtime: float) -> None:
    info = tarfile.TarInfo(name)
    info.size = size
    info.mode = 0o600
    info.mtime = int(mtime)
    tar.addfile(info, fh)


def create_backup(reason: str = "manual", settings: Settings | None = None) -> Path:
    """Writes a new encrypted backup to BACKUP_DIR and returns its path."""
    if reason not in REASONS:
        raise BackupError(f"reason must be one of {', '.join(REASONS)}")
    settings = settings or get_settings()
    with _create_lock:
        try:
            path = _create(reason, settings)
        except Exception as exc:
            _audit("backup.create", file="", reason=reason, result="failed", error=str(exc))
            logger.error("backup.create_failed", reason=reason, error=str(exc))
            raise
    _audit("backup.create", file=path.name, reason=reason, result="ok")
    logger.info("backup.created", file=path.name, reason=reason, size=path.stat().st_size)
    apply_retention(settings)
    return path


def _create(reason: str, settings: Settings) -> Path:
    dialect = dialect_for(settings)
    directory = Path(settings.backup_dir)
    _private_dir(directory)
    now = datetime.now(UTC)
    final = directory / backup_name(reason, now)
    if final.exists():
        raise BackupError(f"{final.name} already exists; try again in a second")

    work = Path(tempfile.mkdtemp(prefix=".backup-", dir=directory))
    tmp_archive = directory / f".{final.name}.tmp"
    try:
        db_copy = work / dialect.member
        dialect.snapshot(db_copy)
        dialect.check(db_copy)

        files: list[tuple[str, Path]] = [(dialect.member, db_copy)]
        salt = Path(settings.credential_salt_path)
        if not salt.is_file():
            raise BackupError(f"the credential salt {salt} doesn't exist")
        files.append((SALT_NAME, salt))
        known_hosts = Path(settings.ssh_known_hosts_path)
        if known_hosts.is_file():
            files.append((KNOWN_HOSTS_NAME, known_hosts))

        # Read each file once into the work dir, so what's hashed is what's packed.
        staged: list[tuple[str, Path]] = []
        for name, path in files:
            if path != db_copy:
                copy = work / name
                shutil.copyfile(path, copy)
                path = copy
            staged.append((name, path))

        manifest = {
            "format": dialect.manifest_format,
            "database": dialect.engine,
            "app_version": APP_VERSION,
            "alembic_revision": dialect.revision(db_copy),
            "created_at": now.isoformat(timespec="seconds"),
            "reason": reason,
            "files": {name: _sha256(path) for name, path in staged},
        }
        manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")

        with _open_private(tmp_archive) as out:
            encryptor = _Encryptor(out, settings)
            with tarfile.open(fileobj=encryptor, mode="w|", format=tarfile.PAX_FORMAT) as tar:
                _tar_member(
                    tar, MANIFEST_NAME, io.BytesIO(manifest_bytes), len(manifest_bytes), time.time()
                )
                for name, path in staged:
                    with open(path, "rb") as fh:
                        _tar_member(tar, name, fh, path.stat().st_size, path.stat().st_mtime)
            encryptor.finish()
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp_archive, final)
    finally:
        tmp_archive.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)
    return final


# --- Verify ----------------------------------------------------------------


@dataclass
class Opened:
    manifest: dict
    files: dict[str, Path]
    key_name: str


def _check_manifest(raw: bytes) -> dict:
    try:
        manifest = json.loads(raw)
    except ValueError:
        raise BackupError("the backup's manifest isn't valid JSON") from None
    if not isinstance(manifest, dict):
        raise BackupError("the backup's manifest isn't an object")
    engine = _MANIFEST_ENGINES.get(manifest.get("format"))
    if engine is None:
        raise BackupError(f"unknown manifest format {manifest.get('format')!r}")
    # Backups made before PostgreSQL support don't name the engine: SQLite.
    if manifest.setdefault("database", "sqlite") != engine:
        raise BackupError(
            f"the backup's manifest names the database {manifest.get('database')!r} for "
            f"format {manifest.get('format')}"
        )
    files = manifest.get("files")
    if not isinstance(files, dict) or not all(
        isinstance(name, str) and isinstance(digest, str) for name, digest in files.items()
    ):
        raise BackupError("the backup's manifest has no valid file list")
    return manifest


def _check_engine(manifest: dict, dialect: DatabaseDialect) -> None:
    """A backup is restored on the engine it was made on."""
    made_on = manifest["database"]
    if made_on != dialect.engine:
        raise BackupError(
            f"this backup was made on {_ENGINE_NAMES[made_on]} and PerchTail runs on "
            f"{_ENGINE_NAMES[dialect.engine]} here: a backup is restored on the database "
            "engine it was made on (to move from SQLite to PostgreSQL, use "
            "python -m app.migrate_database)"
        )


def _copy_hashed(reader: BinaryIO | None, target: Path) -> str:
    """Writes reader to a new private file at target; returns its SHA-256."""
    digest = hashlib.sha256()
    with _open_private(target) as out:
        while reader is not None and (chunk := reader.read(BLOCK_BYTES)):
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def _open_archive(path: Path, settings: Settings, into: Path, dialect: DatabaseDialect) -> Opened:
    """Decrypts the archive at path into the directory `into`, checking the
    manifest, every file's SHA-256 and the database. Raises BackupError."""
    allowed = {dialect.member, SALT_NAME, KNOWN_HOSTS_NAME}
    try:
        fh = open(path, "rb")
    except OSError as exc:
        raise BackupError(f"can't read {path}: {exc.strerror}") from None
    with fh:
        decryptor = _Decryptor(fh, settings)
        manifest: dict | None = None
        extracted: dict[str, Path] = {}
        digests: dict[str, str] = {}
        try:
            with tarfile.open(fileobj=decryptor, mode="r|") as tar:
                for member in tar:
                    if manifest is None:
                        if member.name != MANIFEST_NAME or not member.isreg():
                            raise BackupError("the backup doesn't start with its manifest")
                        reader = tar.extractfile(member)
                        manifest = _check_manifest(reader.read() if reader else b"")
                        _check_engine(manifest, dialect)
                        continue
                    if not member.isreg() or member.name not in allowed:
                        raise BackupError(f"unexpected entry {member.name!r} in the backup")
                    if member.name in extracted:
                        raise BackupError(f"{member.name!r} appears twice in the backup")
                    target = into / member.name
                    digests[member.name] = _copy_hashed(tar.extractfile(member), target)
                    extracted[member.name] = target
        except tarfile.TarError as exc:
            raise BackupError(f"the backup's content isn't a valid archive: {exc}") from None
        decryptor.drain()

    if manifest is None:
        raise BackupError("the backup has no manifest")
    expected = manifest["files"]
    if set(expected) != set(digests):
        raise BackupError("the backup's files don't match its manifest")
    for name, digest in digests.items():
        if expected[name] != digest:
            raise BackupError(f"{name} doesn't match its SHA-256 in the manifest")
    for required in (dialect.member, SALT_NAME):
        if required not in extracted:
            raise BackupError(f"the backup has no {required}")
    dialect.check(extracted[dialect.member])
    return Opened(manifest=manifest, files=extracted, key_name=decryptor.key_name)


def _reason_of(path: Path) -> str | None:
    parsed = parse_name(path.name)
    return parsed[2] if parsed else None


def verify_backup(path: Path | str, settings: Settings | None = None) -> dict:
    """Decrypts and checks the whole backup without restoring anything.
    Returns its manifest; raises BackupError."""
    settings = settings or get_settings()
    path = Path(path)
    try:
        dialect = dialect_for(settings)
        _private_dir(Path(settings.backup_dir))
        with tempfile.TemporaryDirectory(prefix=".verify-", dir=settings.backup_dir) as work:
            opened = _open_archive(path, settings, Path(work), dialect)
    except BackupError as exc:
        _audit(
            "backup.verify",
            file=path.name,
            reason=_reason_of(path),
            result="failed",
            error=str(exc),
        )
        logger.warning("backup.verify_failed", file=path.name, error=str(exc))
        raise
    _audit("backup.verify", file=path.name, reason=opened.manifest.get("reason"), result="ok")
    logger.info("backup.verified", file=path.name)
    return opened.manifest


# --- Restore ---------------------------------------------------------------


def _first_encrypted_value(db: Path) -> str | None:
    """A Fernet token stored in the database (a source credential, an SSO
    provider's settings, an MFA secret, the SMTP password, a notification
    channel's configuration or, in a backup from before channels, an
    alert's webhook URL), or None if it holds none."""
    from app.auth.models import SSOProviderConfig, User
    from app.models import NotificationChannel, SmtpSettings, Source

    queries = (
        (Source.__tablename__, "credential_ref"),
        (SSOProviderConfig.__tablename__, "config"),
        (User.__tablename__, "mfa_secret_encrypted"),
        (SmtpSettings.__tablename__, "password_encrypted"),
        # NotificationChannel.config_encrypted is stored in the "config" column.
        (NotificationChannel.__tablename__, "config"),
        # Before notification channels, an alert held its webhook URL.
        ("alert", "webhook_url"),
    )
    connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        for table, column in queries:
            try:
                row = connection.execute(
                    f'SELECT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL LIMIT 1'  # nosec B608 - names from the models
                ).fetchone()
            except sqlite3.OperationalError:
                continue
            if row and row[0]:
                return str(row[0])
    finally:
        connection.close()
    return None


def credential_key_matches(db: Path, salt: bytes, secret: str) -> bool | None:
    """Whether CREDENTIAL_ENCRYPTION_KEY `secret` with the backup's salt
    decrypts a credential stored in the backup's database; None when it
    holds nothing encrypted."""
    from app.crypto import fernet_key_for_salt

    token = _first_encrypted_value(db)
    if token is None:
        return None
    try:
        Fernet(fernet_key_for_salt(secret, salt)).decrypt(token.encode("utf-8"))
    except InvalidToken:
        return False
    return True


def _inside(path: Path, directory: Path) -> Path | None:
    """path relative to directory, or None when it's outside."""
    try:
        return path.resolve().relative_to(directory.resolve())
    except ValueError:
        return None


def _move_children(source: Path, dest: Path) -> None:
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    for child in list(source.iterdir()):
        shutil.move(str(child), str(dest / child.name))


def _place_file(source: Path, target: Path) -> None:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.restoring")
    tmp.unlink(missing_ok=True)
    with open(source, "rb") as fh, _open_private(tmp) as out:
        shutil.copyfileobj(fh, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, target)


def _swap_data_dir(
    data_dir: Path, staging: Path, previous: Path, undo: list[Callable[[], None]]
) -> None:
    """Moves DATA_DIR to `previous` and `staging` in its place, adding to
    undo what puts it back. Each step's undo is added before the step when
    the step can stop half-way (moving a mount point's content)."""
    if data_dir.exists():
        try:
            os.rename(data_dir, previous)
            undo.append(lambda: os.rename(previous, data_dir))
        except OSError:
            # DATA_DIR is a mount point (its own volume): move what's in it.
            undo.append(lambda: (_move_children(previous, data_dir), previous.rmdir()))
            _move_children(data_dir, previous)
    else:
        previous.mkdir(mode=0o700)
        undo.append(previous.rmdir)
    if data_dir.exists():
        undo.append(lambda: _move_children(data_dir, staging))
        _move_children(staging, data_dir)
        staging.rmdir()
    else:
        os.rename(staging, data_dir)
        undo.append(lambda: os.rename(data_dir, staging))


def _undo(undo: list[Callable[[], None]], path: Path) -> bool:
    """Puts DATA_DIR and the files outside it back after a restore that
    failed half-way, last step first. A step that fails is logged and the
    others still run. Returns whether every step worked."""
    undone = True
    for step in reversed(undo):
        try:
            step()
        except Exception as exc:  # noqa: BLE001 - every other step still runs
            undone = False
            logger.error("backup.restore_undo_failed", file=path.name, error=str(exc))
    return undone


@dataclass
class RestoreResult:
    previous: Path
    manifest: dict
    key_check: bool | None
    forced: bool


def restore_backup(
    path: Path | str,
    force: bool = False,
    settings: Settings | None = None,
    *,
    replace_newer_schema: bool = False,
) -> RestoreResult:
    """Restores the backup at path into DATA_DIR, with PerchTail stopped.
    The previous DATA_DIR is kept as `<DATA_DIR>.before-restore-<time>`.
    `replace_newer_schema` (PostgreSQL only) restores over a database a
    newer PerchTail migrated (PostgresDialect._drop_newer_schema).
    Raises BackupError, having changed nothing, when it refuses, and
    RestoreFailedError when it fails once started (undone as far as it
    could be). Both are logged only: neither changed the current database,
    so its audit log doesn't get an entry either."""
    settings = settings or get_settings()
    path = Path(path)
    try:
        return _restore(path, force, settings, replace_newer_schema)
    except RestoreFailedError as exc:
        logger.error(
            "backup.restore",
            file=path.name,
            reason=_reason_of(path),
            result="failed",
            error=exc.kind,
            undone=exc.undone,
        )
        raise
    except BackupError as exc:
        # Logged only: a refused restore changes nothing, not even the
        # current database's audit log.
        logger.warning(
            "backup.restore",
            file=path.name,
            reason=_reason_of(path),
            result="refused",
            error=str(exc),
        )
        raise
    except Exception as exc:
        # Before DATA_DIR was touched (reading the archive, laying out the
        # new DATA_DIR, reaching the database): nothing to undo.
        logger.error(
            "backup.restore",
            file=path.name,
            reason=_reason_of(path),
            result="failed",
            error=type(exc).__name__,
            undone=True,
        )
        raise RestoreFailedError(_failure(exc), kind=type(exc).__name__) from None


def _restore(
    path: Path, force: bool, settings: Settings, replace_newer_schema: bool = False
) -> RestoreResult:
    dialect = dialect_for(settings, replace_newer_schema=replace_newer_schema)
    data_dir = Path(settings.data_dir)
    try:
        lock = instance_lock.acquire(settings)
    except instance_lock.InstanceLockHeldError as exc:
        raise BackupError(
            f"PerchTail is running on this DATA_DIR ({exc.holder or exc.content}); stop it "
            "before restoring"
        ) from None
    staging_lock = None
    backup_dir = Path(settings.backup_dir)
    _private_dir(backup_dir)
    work = Path(tempfile.mkdtemp(prefix=".restore-", dir=backup_dir))
    stamp = _stamp(datetime.now(UTC))
    staging = data_dir.with_name(f"{data_dir.name}.restoring-{stamp}")
    try:
        opened = _open_archive(path, settings, work, dialect)
        manifest = opened.manifest

        from app.schema_version import is_known_revision

        revision = manifest.get("alembic_revision")
        if not is_known_revision(revision):
            raise BackupError(
                f"the backup's database is at revision {revision}, which PerchTail "
                f"{APP_VERSION} doesn't know (it was made by version "
                f"{manifest.get('app_version')}); restore it with that version or newer"
            )
        dialect.check_restorable(revision)

        key_check = credential_key_matches(
            opened.files[dialect.member],
            opened.files[SALT_NAME].read_bytes(),
            settings.credential_encryption_key,
        )
        if key_check is False and not force:
            raise BackupError(
                "the current CREDENTIAL_ENCRYPTION_KEY doesn't decrypt the credentials in this "
                "backup: set the key it was made with (after a key rotation, the old key), or "
                "use --force to restore anyway and re-enter every credential"
            )
        if key_check is False:
            logger.warning("backup.restore_forced", file=path.name)
        chain_started, chain_first_row = dialect.audit_chain(opened.files[dialect.member])
        # A restored chain keeps its signed tip; one from a backup made
        # before the tip existed gets it here, with the backup's salt, so
        # the restored marker can say it was established.
        tip_established = False
        if chain_started:
            from app.crypto import audit_chain_key_for_salt

            tip_established = dialect.establish_chain_tip(
                opened.files[dialect.member],
                audit_chain_key_for_salt(
                    settings.credential_encryption_key, opened.files[SALT_NAME].read_bytes()
                ),
            )

        # Lay out the new DATA_DIR next to the current one, then swap.
        targets = {
            dialect.member: dialect.target(),
            SALT_NAME: Path(settings.credential_salt_path),
            KNOWN_HOSTS_NAME: Path(settings.ssh_known_hosts_path),
        }
        if staging.exists():
            raise BackupError(f"{staging} already exists; try again in a second")
        _private_dir(staging)
        outside: list[tuple[Path, Path]] = []
        for name, extracted in opened.files.items():
            target = targets[name]
            if target is None:
                continue  # a database server's copy: loaded into it below
            relative = _inside(target, data_dir)
            if relative is None:
                outside.append((extracted, target))
                continue
            dest = staging / relative
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.move(str(extracted), str(dest))
        restored_at = datetime.now(UTC).isoformat(timespec="seconds")
        marker = {
            "file": path.name,
            "reason": manifest.get("reason"),
            "result": "forced" if key_check is False else "ok",
            "restored_at": restored_at,
        }
        (staging / RESTORE_MARKER).write_text(json.dumps(marker), encoding="utf-8")
        # The audit chain marker (app.audit_hash_chain.ChainMarker) belongs
        # with the database it vouches for: put back when the restored one
        # has a chain, so a restored chain whose hashes are taken away is
        # still caught; left out when it has none (a backup from before the
        # chain), so the first start signs its rows once, as on an upgrade.
        # It says the tip was established when the restored database holds
        # one (ChainMarker.tip_established).
        if chain_started:
            from app.audit_hash_chain import CHAIN_MARKER_NAME, write_chain_marker

            write_chain_marker(
                staging / CHAIN_MARKER_NAME, chain_first_row, tip_established=tip_established
            )
        staging_lock = instance_lock.acquire(settings.model_copy(update={"data_dir": str(staging)}))

        previous = data_dir.with_name(f"{data_dir.name}.before-restore-{stamp}")
        if previous.exists():
            raise BackupError(f"{previous} already exists; try again in a second")
        # On PostgreSQL the backup is now in the database, in a transaction
        # committed only once DATA_DIR is in place.
        with dialect.loaded(opened.files[dialect.member], settings) as commit_database:
            undo: list[Callable[[], None]] = []
            try:
                # From here on the current data is being replaced.
                _swap_data_dir(data_dir, staging, previous, undo)
                for extracted, target in outside:
                    aside = [target]
                    if target == dialect.target():
                        aside += [target.with_name(target.name + suffix) for suffix in _COMPANIONS]
                    for old in aside:
                        if old.exists():
                            kept = old.with_name(f"{old.name}.before-restore-{stamp}")
                            os.replace(old, kept)
                            undo.append(lambda old=old, kept=kept: os.replace(kept, old))
                    undo.append(lambda target=target: target.unlink(missing_ok=True))
                    _place_file(extracted, target)
                dialect.clear_companions()
                commit_database()
            except Exception as exc:
                undone = _undo(undo, path)
                raise RestoreFailedError(
                    _failure(exc), kind=type(exc).__name__, undone=undone
                ) from None
            except BaseException:
                _undo(undo, path)
                raise
    finally:
        if staging_lock is not None:
            staging_lock.release()
        lock.release()
        shutil.rmtree(work, ignore_errors=True)
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)

    logger.info(
        "backup.restore",
        file=path.name,
        database=dialect.engine,
        reason=manifest.get("reason"),
        result=marker["result"],
        previous=str(previous),
        alembic_revision=revision,
    )
    return RestoreResult(previous=previous, manifest=manifest, key_check=key_check, forced=force)


# --- Scheduled job ---------------------------------------------------------

SCHEDULE_TICK = timedelta(minutes=5)
RETRY_AFTER_FAILURE = timedelta(hours=1)

# When the last scheduled attempt failed, so a backup that keeps failing is
# tried at most every min(interval, RETRY_AFTER_FAILURE) rather than every
# tick. In memory only: a restart tries again straight away.
_last_failed_attempt: datetime | None = None


def run_scheduled_backup(
    settings: Settings | None = None, now: Callable[[], datetime] | None = None
) -> Path | jobs.JobSkipped:
    """The job (every SCHEDULE_TICK): a `scheduled` backup once the
    interval set in Settings -> Backups and updates has gone by since the last one. Off
    (jobs.TURNED_OFF) with an interval of 0, which also closes an open
    `backup.failed` system event without a message. After a failed attempt, the next
    one waits min(interval, RETRY_AFTER_FAILURE); a success clears that wait.
    A tick with no backup to make (jobs.NOTHING_TO_DO) leaves the job's record
    as the last attempt left it."""
    global _last_failed_attempt
    from sqlmodel import Session

    from app import system_settings
    from app.db import engine  # deferred, so tests can patch app.db.engine
    from app.notifications import events

    settings = settings or get_settings()
    with Session(engine) as session:
        hours = system_settings.get_int(session, "backup_interval_hours")
    if hours <= 0:
        # Silently: nothing succeeded, there is just nothing to fail any more.
        events.resolve_event(events.BACKUP_FAILED, engine=engine, silent=True)
        return jobs.TURNED_OFF
    interval = timedelta(hours=hours)
    current = (now or (lambda: datetime.now(UTC)))()
    failed = _last_failed_attempt
    if failed is not None and current - failed < min(interval, RETRY_AFTER_FAILURE):
        return jobs.NOTHING_TO_DO
    latest = next((b for b in list_backups(settings) if b.reason == "scheduled"), None)
    if latest is not None and current - latest.created_at < interval:
        return jobs.NOTHING_TO_DO

    try:
        path = create_backup("scheduled", settings)
    except Exception as exc:
        _last_failed_attempt = current
        # The `backup.failed` system event (never raises), with a short
        # reason that holds no path.
        events.raise_event(
            events.BACKUP_FAILED, engine=engine, data={"reason": events.short_reason(exc)}
        )
        raise
    _last_failed_attempt = None
    events.resolve_event(events.BACKUP_FAILED, engine=engine)
    return path


# --- CLI -------------------------------------------------------------------


def _is_root() -> bool:
    geteuid = getattr(os, "geteuid", None)
    return geteuid is not None and geteuid() == 0


def _human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.backup",
        description="Encrypted online backups of PerchTail's database, credential salt and "
        "SSH known_hosts (docs/backup-and-restore.md).",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="make a backup now (PerchTail may be running)")
    create.add_argument("--reason", choices=REASONS, default="manual")
    verify = commands.add_parser("verify", help="decrypt and check a backup, restoring nothing")
    verify.add_argument("file")
    restore = commands.add_parser("restore", help="restore a backup (PerchTail stopped)")
    restore.add_argument("file")
    restore.add_argument(
        "--force",
        action="store_true",
        help="restore even if the current CREDENTIAL_ENCRYPTION_KEY doesn't decrypt the "
        "backup's credentials (they then have to be re-entered)",
    )
    restore.add_argument(
        "--replace-newer-schema",
        action="store_true",
        help="PostgreSQL: restore over a database a newer PerchTail migrated, dropping its "
        "tables in the restore's transaction (to roll an upgrade back)",
    )
    commands.add_parser("list", help="list the backups in BACKUP_DIR")
    args = parser.parse_args(argv)

    if _is_root():
        print(f"ERROR: refusing to run as root: {ROOT_REFUSAL}", file=sys.stderr)
        return 2

    from app.logging_config import configure_logging

    configure_logging()
    settings = get_settings()
    try:
        if args.command == "create":
            dialect = dialect_for(settings)
            if isinstance(dialect, PostgresDialect):
                # The app checks its server when it starts; this run is its own.
                dialect.check_server(settings)
            path = create_backup(args.reason, settings)
            print(f"Backup written: {path}")
        elif args.command == "verify":
            manifest = verify_backup(args.file, settings)
            print(
                f"OK: {Path(args.file).name} decrypts and checks out (PerchTail "
                f"{manifest.get('app_version')}, revision {manifest.get('alembic_revision')}, "
                f"{manifest.get('created_at')}, {manifest.get('reason')})."
            )
        elif args.command == "restore":
            result = restore_backup(
                args.file,
                force=args.force,
                settings=settings,
                replace_newer_schema=args.replace_newer_schema,
            )
            if result.manifest.get("database") == "postgresql":
                print(
                    f"Restored {Path(args.file).name} into the PostgreSQL database, whose "
                    f"previous content was replaced. The previous DATA_DIR is in {result.previous}."
                )
            else:
                print(
                    f"Restored {Path(args.file).name}. The previous data is in {result.previous}."
                )
            if result.key_check is False:
                print(
                    "The current CREDENTIAL_ENCRYPTION_KEY doesn't decrypt the restored "
                    "credentials: re-enter them, or set the key they were encrypted with."
                )
            print("Start PerchTail again.")
        else:
            backups = list_backups(settings)
            if not backups:
                print(f"No backups in {settings.backup_dir}.")
            for info in backups:
                print(
                    f"{info.name}  {info.created_at.isoformat(timespec='seconds')}  "
                    f"{_human(info.size_bytes)}  {info.reason}"
                )
    except BackupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
