"""Alerts off on new installs only

Revision ID: f3a7c1e5d928
Revises: d3b9f5a17c42
Create Date: 2026-11-29 12:00:00.000000

`alerts_enabled` is new and defaults to off (app/system_settings.py). An
existing install keeps its alerts running: when its database already has
users and no stored value, on is stored. A new install runs this on an empty
database, with no users yet, and gets the default. The same pattern as
b4d8e2f61a93.

It can run again after an interruption. Going down leaves the stored value.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f3a7c1e5d928"
down_revision: str | Sequence[str] | None = "d3b9f5a17c42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    has_users = bind.execute(sa.text('SELECT 1 FROM "user" LIMIT 1')).first() is not None
    stored = bind.execute(
        sa.text("SELECT 1 FROM system_setting WHERE key = 'alerts_enabled'")
    ).first()
    if has_users and stored is None:
        bind.execute(
            sa.text("INSERT INTO system_setting (key, value) VALUES ('alerts_enabled', 'true')")
        )


def downgrade() -> None:
    pass
