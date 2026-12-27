"""audit chain signed tip: detect deletion of the most recent audit rows

Revision ID: e14026ef2ae5
Revises: e6b2d8f4a173
Create Date: 2026-12-15 12:00:00.000000

Adds the signed tip of the audit hash chain to `audit_chain_state`:
`tip_hash` (the row hash of the chain's newest signed row) and `tip_mac`
(an HMAC-SHA256 of it under the chain key). The
tip lives outside the audit rows, so verification can catch deletion of the
most recent rows: the newest surviving row no longer matches the signed
tip, and no one without the key can repoint it.

The two columns are added null. A migration has no chain key, so it can't
sign the tip; the next start backfills it from the newest signed row
(app/main.py, app.audit_hash_chain.update_chain_tip), the same pattern the
chain backfill and the audit outbox already use. Nothing else changes after
the upgrade.

Runs on SQLite and PostgreSQL. Can be run again after an interruption: the
columns are added only when missing. Going down drops them.
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "e14026ef2ae5"
down_revision: str | Sequence[str] | None = "e6b2d8f4a173"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    columns = _columns("audit_chain_state")
    if "tip_hash" not in columns:
        op.add_column(
            "audit_chain_state",
            sa.Column("tip_hash", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        )
    if "tip_mac" not in columns:
        op.add_column(
            "audit_chain_state",
            sa.Column("tip_mac", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        )


def downgrade() -> None:
    columns = _columns("audit_chain_state")
    if "tip_mac" in columns:
        op.drop_column("audit_chain_state", "tip_mac")
    if "tip_hash" in columns:
        op.drop_column("audit_chain_state", "tip_hash")
