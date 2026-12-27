"""notification channels: alerts notify channels instead of holding a webhook URL

Revision ID: c8d2f6a91e47
Revises: a9e4c7d21b58
Create Date: 2026-12-12 09:00:00.000000

- `notification_channel`: where notifications go, one owner each, with its
  configuration encrypted (`config`; for a webhook, the URL).
- `alert_channel`: an alert's channels.
- `notification_delivery`: the queue, one delivery per channel, replacing
  `alert_delivery`.

Every alert gets a `webhook` channel of its owner, named "<alert name>
webhook", holding the encrypted URL exactly as it was stored (copied, never
decrypted), linked to it; its pending deliveries move to the new queue with
that channel; then `alert_delivery` and `alert.webhook_url` go. A webhook
channel sends the same payload to the same URL, so receivers see no change.

Runs on SQLite and PostgreSQL. Can be run again after an interruption:
tables and indexes are created only when missing, an alert already linked to
a channel isn't copied again, and each pending delivery is deleted as it
is moved. Going down puts the URL of each alert's first webhook channel back
on the alert (an alert without one is deleted, as the previous version can't
run it) and moves the pending deliveries of those channels back.
"""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "c8d2f6a91e47"
down_revision: str | Sequence[str] | None = "a9e4c7d21b58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NO_ID_REUSE = {"sqlite_autoincrement": True}
MAX_NAME_CHARS = 120

logger = logging.getLogger("alembic.runtime.migration")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in _inspector().get_indexes(table)}


def _index(name: str, table: str, columns: list[str]) -> None:
    if name not in _indexes(table):
        op.create_index(name, table, columns, unique=False)


def _create_tables() -> None:
    tables = _tables()
    if "notification_channel" not in tables:
        op.create_table(
            "notification_channel",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
            sa.Column("kind", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False),
            sa.Column("system", sa.Boolean(), nullable=False),
            sa.Column("config", sa.String(), nullable=False),
            sa.Column("include_names", sa.Boolean(), nullable=False),
            sa.Column("include_lines", sa.Boolean(), nullable=False),
            sa.Column("last_delivered_at", sa.DateTime(), nullable=True),
            sa.Column("last_error", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
            sa.Column("failed_deliveries", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
            sa.PrimaryKeyConstraint("id"),
            **NO_ID_REUSE,
        )
    _index("ix_notification_channel_user_id", "notification_channel", ["user_id"])
    if "alert_channel" not in tables:
        op.create_table(
            "alert_channel",
            sa.Column("alert_id", sa.Integer(), nullable=False),
            sa.Column("channel_id", sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(["alert_id"], ["alert.id"]),
            sa.ForeignKeyConstraint(["channel_id"], ["notification_channel.id"]),
            sa.PrimaryKeyConstraint("alert_id", "channel_id"),
        )
    _index("ix_alert_channel_channel_id", "alert_channel", ["channel_id"])
    if "notification_delivery" not in tables:
        op.create_table(
            "notification_delivery",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("channel_id", sa.Integer(), nullable=False),
            sa.Column("alert_id", sa.Integer(), nullable=True),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("next_attempt_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["alert_id"], ["alert.id"]),
            sa.ForeignKeyConstraint(["channel_id"], ["notification_channel.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
    _index("ix_notification_delivery_channel_id", "notification_delivery", ["channel_id"])
    _index("ix_notification_delivery_alert_id", "notification_delivery", ["alert_id"])


_meta = sa.MetaData()
_channel = sa.Table(
    "notification_channel",
    _meta,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("user_id", sa.Integer),
    sa.Column("name", sa.String),
    sa.Column("kind", sa.String),
    sa.Column("enabled", sa.Boolean),
    sa.Column("system", sa.Boolean),
    sa.Column("config", sa.String),
    sa.Column("include_names", sa.Boolean),
    sa.Column("include_lines", sa.Boolean),
    sa.Column("failed_deliveries", sa.Integer),
    sa.Column("created_at", sa.DateTime),
    sa.Column("updated_at", sa.DateTime),
)
_link = sa.Table(
    "alert_channel", _meta, sa.Column("alert_id", sa.Integer), sa.Column("channel_id", sa.Integer)
)
_delivery = sa.Table(
    "notification_delivery",
    _meta,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("channel_id", sa.Integer),
    sa.Column("alert_id", sa.Integer),
    sa.Column("payload", sa.JSON),
    sa.Column("created_at", sa.DateTime),
    sa.Column("attempts", sa.Integer),
    sa.Column("next_attempt_at", sa.DateTime),
)
_old_delivery = sa.Table(
    "alert_delivery",
    _meta,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("alert_id", sa.Integer),
    sa.Column("payload", sa.JSON),
    sa.Column("created_at", sa.DateTime),
    sa.Column("attempts", sa.Integer),
    sa.Column("next_attempt_at", sa.DateTime),
)


def _copy_alerts() -> None:
    """Each alert not linked to a channel yet gets its webhook channel, and
    its pending deliveries move to it."""
    bind = op.get_bind()
    has_old_queue = "alert_delivery" in _tables()
    linked = {row[0] for row in bind.execute(sa.select(_link.c.alert_id))}
    alerts = bind.execute(
        sa.text('SELECT id, user_id, name, webhook_url FROM alert ORDER BY id')
    ).fetchall()
    for alert_id, user_id, name, webhook_url in alerts:
        if alert_id in linked:
            continue
        now = _now()
        channel_id = bind.execute(
            _channel.insert()
            .values(
                user_id=user_id,
                name=f"{name} webhook"[:MAX_NAME_CHARS],
                kind="webhook",
                enabled=True,
                system=False,
                config=webhook_url,
                include_names=True,
                include_lines=True,
                failed_deliveries=0,
                created_at=now,
                updated_at=now,
            )
            .returning(_channel.c.id)
        ).scalar_one()
        bind.execute(_link.insert().values(alert_id=alert_id, channel_id=channel_id))
        if not has_old_queue:
            continue
        for row in bind.execute(
            sa.select(_old_delivery).where(_old_delivery.c.alert_id == alert_id)
        ).fetchall():
            bind.execute(
                _delivery.insert().values(
                    channel_id=channel_id,
                    alert_id=alert_id,
                    payload=row.payload,
                    created_at=row.created_at,
                    attempts=row.attempts,
                    next_attempt_at=row.next_attempt_at,
                )
            )
            bind.execute(_old_delivery.delete().where(_old_delivery.c.id == row.id))


def upgrade() -> None:
    _create_tables()
    if "webhook_url" in _columns("alert"):
        _copy_alerts()
    if "alert_delivery" in _tables():
        op.drop_table("alert_delivery")
    if "webhook_url" in _columns("alert"):
        # A plain DROP COLUMN (SQLite 3.35 and later), not a batch rebuild,
        # so the table keeps what it has.
        op.drop_column("alert", "webhook_url")


def downgrade() -> None:
    bind = op.get_bind()
    if "alert_delivery" not in _tables():
        op.create_table(
            "alert_delivery",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("alert_id", sa.Integer(), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("next_attempt_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["alert_id"], ["alert.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_alert_delivery_alert_id", "alert_delivery", ["alert_id"], unique=False)
    if "webhook_url" not in _columns("alert"):
        # NOT NULL, as it was; SQLite adds such a column only with a default.
        op.add_column(
            "alert",
            sa.Column("webhook_url", sa.String(), nullable=False, server_default=sa.text("''")),
        )
    if "notification_channel" in _tables():
        first = {}
        for alert_id, channel_id, config in bind.execute(
            sa.select(_link.c.alert_id, _channel.c.id, _channel.c.config)
            .join(_channel, _channel.c.id == _link.c.channel_id)
            .where(_channel.c.kind == "webhook")
            .order_by(_link.c.alert_id, _channel.c.id)
        ).fetchall():
            first.setdefault(alert_id, (channel_id, config))
        for alert_id, (channel_id, config) in first.items():
            bind.execute(
                sa.text("UPDATE alert SET webhook_url = :url WHERE id = :id"),
                {"url": config, "id": alert_id},
            )
            for row in bind.execute(
                sa.select(_delivery).where(
                    _delivery.c.alert_id == alert_id, _delivery.c.channel_id == channel_id
                )
            ).fetchall():
                bind.execute(
                    _old_delivery.insert().values(
                        alert_id=alert_id,
                        payload=row.payload,
                        created_at=row.created_at,
                        attempts=row.attempts,
                        next_attempt_at=row.next_attempt_at,
                    )
                )
    orphans = [
        row[0]
        for row in bind.execute(
            sa.text("SELECT id FROM alert WHERE webhook_url IS NULL OR webhook_url = ''")
        )
    ]
    if orphans:
        tables = _tables()
        file_state = sa.table("alert_file_state", sa.column("alert_id"))
        for table in (file_state, _link, _delivery):
            if table.name in tables:
                bind.execute(table.delete().where(table.c.alert_id.in_(orphans)))
        alert = sa.table("alert", sa.column("id"))
        bind.execute(alert.delete().where(alert.c.id.in_(orphans)))
        logger.warning(
            "Deleted %d alert(s) without a webhook channel: the previous version can't run them.",
            len(orphans),
        )
    for table in ("notification_delivery", "alert_channel", "notification_channel"):
        if table in _tables():
            op.drop_table(table)
    if bind.dialect.name != "sqlite":
        op.alter_column("alert", "webhook_url", server_default=None)
