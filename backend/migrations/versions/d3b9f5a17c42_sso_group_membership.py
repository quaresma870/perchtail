"""identity provider groups matched to user groups

Revision ID: d3b9f5a17c42
Revises: e8c4a2f71d36
Create Date: 2026-11-28 18:00:00.000000

A user group can name an identity provider group (`user_group.idp_group`,
unique among the groups that name one), and each membership says how it came
about (`user_group_member.source`: `manual` or `idp`). Every SSO sign-in
makes the user a member, `idp`, of each group whose `idp_group` the token's
group claim names, and takes them out of each `idp` membership it no longer
names (app/auth/providers/oidc.py, `sync_idp_groups`). Existing memberships
were all added by hand, so they become `manual`; no group names an IdP group
yet, so access after the upgrade is what it was.

Runs on SQLite and PostgreSQL. Can be run again after an interruption: each
column and the index are added only when they aren't there yet.
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "d3b9f5a17c42"
down_revision: str | Sequence[str] | None = "e8c4a2f71d36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_user_group_idp_group"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if "idp_group" not in _columns("user_group"):
        op.add_column(
            "user_group",
            sa.Column("idp_group", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        )
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("user_group")}
    if _INDEX not in indexes:
        op.create_index(_INDEX, "user_group", ["idp_group"], unique=True)

    if "source" not in _columns("user_group_member"):
        # MembershipSource: manual, idp (VARCHAR, native_enum=False).
        op.add_column(
            "user_group_member",
            sa.Column("source", sa.String(length=6), nullable=False, server_default="manual"),
        )


def downgrade() -> None:
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("user_group")}
    if _INDEX in indexes:
        op.drop_index(_INDEX, table_name="user_group")
    # A plain DROP COLUMN (SQLite 3.35 and later), not a batch rebuild: the
    # tables keep AUTOINCREMENT (app.models.NO_ID_REUSE), and nothing is
    # reflected, so going down works even while an earlier revision's
    # rebuild of "user", which these tables point at, is being finished.
    if "source" in _columns("user_group_member"):
        op.drop_column("user_group_member", "source")
    if "idp_group" in _columns("user_group"):
        op.drop_column("user_group", "idp_group")
