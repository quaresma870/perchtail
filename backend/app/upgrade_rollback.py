"""`python -m app.upgrade_rollback`: run by the image's entrypoint before
`alembic upgrade head`, with PerchTail stopped.

When DATA_DIR holds the marker of an upgrade *from* this version
(`upgrade-in-progress.json`, app/upgrade.py), the updater has gone back to
this version after the new one failed to start or to become ready: this
restores the `pre-upgrade` backup the marker names, always, whatever state
the database was left in. The previous DATA_DIR, marker included, is kept
aside as `<DATA_DIR>.before-restore-<time>`, as any restore does. On
PostgreSQL a database the new version already migrated is replaced
(`--replace-newer-schema`); one still at this version's revision is
restored as usual. Then it leaves `upgrade-rolled-back.json` in the
restored DATA_DIR for the start that follows to audit
`system.upgrade_rolled_back`.

Any other marker, or none, is left to the server (app/upgrade.py,
at_startup), and this exits 0 having done nothing.

Exit codes: 0 nothing to do or restored; 1 the restore failed (logged
`upgrade.rollback_restore` at CRITICAL, and PerchTail must not start on the
data as it is: see Rolling back in docs/upgrade.md); 2 refused to run as
root."""

from __future__ import annotations

import sys
from pathlib import Path

from app.config import get_settings, is_postgresql_url
from app.logging_config import configure_logging, get_logger
from app.version import APP_VERSION

logger = get_logger(__name__)

ROOT_REFUSAL = (
    "run it as the perchtail user, so that the restored files belong to the user PerchTail "
    "runs as"
)


def _database_is_newer(settings) -> bool:
    """On PostgreSQL: whether the database is at a revision this version
    doesn't know, that is, one the new version migrated it to."""
    from sqlalchemy import create_engine

    from app.schema_version import database_revision, is_known_revision

    engine = create_engine(settings.database_url)
    try:
        return not is_known_revision(database_revision(engine))
    finally:
        engine.dispose()


def run(settings=None) -> int:
    from app import upgrade
    from app.backup import BackupError, restore_backup

    settings = settings or get_settings()
    try:
        marker = upgrade.read_marker(Path(settings.data_dir))
    except upgrade.InvalidMarkerError:
        # The server moves it aside and audits it.
        return 0
    if marker is None or marker.from_version != APP_VERSION:
        return 0

    logger.warning(
        "upgrade.marker_found",
        attempt_id=marker.attempt_id,
        from_version=marker.from_version,
        to_version=marker.to_version,
        action="rollback",
    )
    path = Path(settings.backup_dir) / marker.backup
    if not path.is_file():
        logger.critical(
            "upgrade.rollback_restore",
            attempt_id=marker.attempt_id,
            backup=marker.backup,
            result="failed",
            error="backup_missing",
        )
        return 1
    try:
        replace = is_postgresql_url(settings.database_url) and _database_is_newer(settings)
        result = restore_backup(path, settings=settings, replace_newer_schema=replace)
    except Exception as exc:
        logger.critical(
            "upgrade.rollback_restore",
            attempt_id=marker.attempt_id,
            backup=marker.backup,
            result="failed",
            error=str(exc) if isinstance(exc, BackupError) else type(exc).__name__,
        )
        return 1
    try:
        upgrade.write_rolled_back(marker, Path(settings.data_dir))
    except Exception as exc:
        # The backup is back in place, but the start that follows couldn't
        # audit the rollback: stop here, like the other failures.
        logger.critical(
            "upgrade.rollback_restore",
            attempt_id=marker.attempt_id,
            backup=marker.backup,
            result="failed",
            error="note_not_written",
            detail=type(exc).__name__,
            previous=str(result.previous),
        )
        return 1
    logger.warning(
        "upgrade.rollback_restore",
        attempt_id=marker.attempt_id,
        backup=marker.backup,
        result="ok",
        previous=str(result.previous),
        replaced_newer_schema=replace,
    )
    return 0


def _is_root() -> bool:
    from app.backup import _is_root as backup_is_root

    return backup_is_root()


def main(argv: list[str] | None = None) -> int:
    if _is_root():
        print(f"ERROR: refusing to run as root: {ROOT_REFUSAL}", file=sys.stderr)
        return 2
    configure_logging()
    return run()


if __name__ == "__main__":
    sys.exit(main())
