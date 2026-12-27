"""email notification channels: one delivery per recipient

Revision ID: d5a1e8b37c62
Revises: c8d2f6a91e47
Create Date: 2026-12-12 12:00:00.000000

`notification_delivery.recipient_user_id`: for an email channel, the user a
delivery goes to; one delivery per recipient, each sent and retried on its
own. Empty for the other channels. No foreign key: a deleted user's
deliveries are dropped when they are sent.

Runs on SQLite and PostgreSQL. Can be run again after an interruption: the
column is added only when it isn't there yet. Going down drops the email
channels' pending deliveries, the column, and the email channels (taken off
their alerts first; an alert left with none is turned off).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d5a1e8b37c62"
down_revision: str | Sequence[str] | None = "c8d2f6a91e47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_channel = sa.table("notification_channel", sa.column("id"), sa.column("kind"))
_link = sa.table("alert_channel", sa.column("alert_id"), sa.column("channel_id"))
_delivery = sa.table("notification_delivery", sa.column("channel_id"))
_alert = sa.table("alert", sa.column("id"), sa.column("enabled"), sa.column("last_error"))


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if "recipient_user_id" not in _columns("notification_delivery"):
        op.add_column(
            "notification_delivery", sa.Column("recipient_user_id", sa.Integer(), nullable=True)
        )


def downgrade() -> None:
    bind = op.get_bind()
    email = sa.select(_channel.c.id).where(_channel.c.kind == "email").scalar_subquery()
    bind.execute(_delivery.delete().where(_delivery.c.channel_id.in_(email)))
    affected = sorted(
        bind.execute(
            sa.select(_link.c.alert_id).where(_link.c.channel_id.in_(email)).distinct()
        ).scalars()
    )
    bind.execute(_link.delete().where(_link.c.channel_id.in_(email)))
    for alert_id in affected:
        left = bind.execute(
            sa.select(sa.func.count()).select_from(_link).where(_link.c.alert_id == alert_id)
        ).scalar_one()
        if left == 0:
            bind.execute(
                _alert.update()
                .where(_alert.c.id == alert_id)
                .values(enabled=False, last_error="Its only notification channel was deleted")
            )
    bind.execute(_channel.delete().where(_channel.c.kind == "email"))
    if "recipient_user_id" in _columns("notification_delivery"):
        op.drop_column("notification_delivery", "recipient_user_id")
