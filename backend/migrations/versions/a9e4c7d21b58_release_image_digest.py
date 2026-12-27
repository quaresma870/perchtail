"""the latest release's verified image digest

Revision ID: a9e4c7d21b58
Revises: f3a7c1e5d928
Create Date: 2026-12-12 01:00:00.000000

`update_check_state.latest_digest` and `latest_verified_with`: the image
digest from the latest release's signed `perchtail-image.json` and the
release key that signed it (app/release_keys.py). Both start empty; the next
release check fills them.

Runs on SQLite and PostgreSQL. Can be run again after an interruption: each
column is added only when it isn't there yet.
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "a9e4c7d21b58"
down_revision: str | Sequence[str] | None = "f3a7c1e5d928"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "update_check_state"
_COLUMNS = ("latest_digest", "latest_verified_with")


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    present = _columns()
    for name in _COLUMNS:
        if name not in present:
            op.add_column(
                _TABLE, sa.Column(name, sqlmodel.sql.sqltypes.AutoString(), nullable=True)
            )


def downgrade() -> None:
    # A plain DROP COLUMN (SQLite 3.35 and later), not a batch rebuild.
    present = _columns()
    for name in reversed(_COLUMNS):
        if name in present:
            op.drop_column(_TABLE, name)
