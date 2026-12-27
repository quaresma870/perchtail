"""system event notifications: subscriptions, event state, event deliveries

Revision ID: e6b2d8f4a173
Revises: d5a1e8b37c62
Create Date: 2026-12-14 12:00:00.000000

- `notification_subscription`: a system channel's subscription to one of
  PerchTail's own events, one per channel and event.
- `notification_event_state`: where each event stands for each subject
  (open since, last announced, closed), one per event and subject.
- `notification_delivery.event` and `.recipient_address_encrypted`: a
  system event's delivery, and the one address a system email channel's
  delivery goes to, encrypted.

Nothing is subscribed, and `system_notifications_enabled` keeps its default
(off), so nothing new is sent after the upgrade.

Runs on SQLite and PostgreSQL. Can be run again after an interruption:
tables, indexes and columns are created only when missing. Going down drops
the system events' pending deliveries, the system channels (which the
previous version has no use for), both columns and both tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "e6b2d8f4a173"
down_revision: str | Sequence[str] | None = "d5a1e8b37c62"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_channel = sa.table("notification_channel", sa.column("id"), sa.column("system"))
_delivery = sa.table("notification_delivery", sa.column("channel_id"), sa.column("event"))


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def upgrade() -> None:
    tables = _tables()
    if "notification_subscription" not in tables:
        op.create_table(
            "notification_subscription",
            sa.Column("channel_id", sa.Integer(), nullable=False),
            sa.Column("event", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
            sa.ForeignKeyConstraint(["channel_id"], ["notification_channel.id"]),
            sa.PrimaryKeyConstraint("channel_id", "event"),
        )
    if "notification_event_state" not in tables:
        op.create_table(
            "notification_event_state",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("event", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
            sa.Column("subject", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
            sa.Column("active", sa.Boolean(), nullable=False),
            sa.Column("first_at", sa.DateTime(), nullable=False),
            sa.Column("last_notified_at", sa.DateTime(), nullable=True),
            sa.Column("resolved_at", sa.DateTime(), nullable=True),
            sa.Column("fingerprint", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
            sa.Column("data", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("event", "subject", name="uq_notification_event_state"),
        )
    columns = _columns("notification_delivery")
    if "event" not in columns:
        op.add_column(
            "notification_delivery",
            sa.Column("event", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        )
    if "recipient_address_encrypted" not in columns:
        op.add_column(
            "notification_delivery",
            sa.Column(
                "recipient_address_encrypted", sqlmodel.sql.sqltypes.AutoString(), nullable=True
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = _columns("notification_delivery")
    if "event" in columns:
        bind.execute(_delivery.delete().where(_delivery.c.event.is_not(None)))
    system = sa.select(_channel.c.id).where(_channel.c.system == sa.true()).scalar_subquery()
    bind.execute(_delivery.delete().where(_delivery.c.channel_id.in_(system)))
    if "notification_subscription" in _tables():
        op.drop_table("notification_subscription")
    # A system channel is never linked to an alert.
    bind.execute(_channel.delete().where(_channel.c.system == sa.true()))
    if "notification_event_state" in _tables():
        op.drop_table("notification_event_state")
    if "recipient_address_encrypted" in columns:
        op.drop_column("notification_delivery", "recipient_address_encrypted")
    if "event" in columns:
        op.drop_column("notification_delivery", "event")
