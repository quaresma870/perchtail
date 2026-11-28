"""groups, user grants and temporary access

Revision ID: e8c4a2f71d36
Revises: b4d8e2f61a93
Create Date: 2026-11-28 12:00:00.000000

User groups with their members and grants, grants given to one user, and
temporary grants to a user or a group with an expiry and a reason (#246,
#247; app/auth/models.py). A user's access becomes the union of their role,
their groups, their own grants and their active temporary grants
(app/auth/rbac.py, `resolve_user_access`). Only new tables: nothing that
exists changes, so access after the upgrade is what it was.

Every table is AUTOINCREMENT on SQLite (app.models.NO_ID_REUSE), so an id the
audit log names is never handed out again. Runs on SQLite and PostgreSQL.
Can be run again after an interruption: SQLite DDL isn't transactional, so
each table is created only when it isn't there yet, and then each index
only when it isn't there yet, whether or not its table was just created.
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "e8c4a2f71d36"
down_revision: str | Sequence[str] | None = "b4d8e2f61a93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NO_ID_REUSE = {"sqlite_autoincrement": True}

# Each table's indexes: (column, unique), named ix_<table>_<column>.
_INDEXES = (
    ("user_group", (("name", True),)),
    ("user_group_member", (("group_id", False), ("user_id", False))),
    ("group_grant", (("group_id", False),)),
    ("user_grant", (("user_id", False),)),
    ("temporary_grant", (("user_id", False), ("group_id", False), ("expires_at", False))),
)


def _scope_columns() -> list:
    return [
        # ScopeType: customer, folder, source.
        sa.Column("scope_type", sa.String(length=8), nullable=False),
        sa.Column("scope_id", sa.Integer(), nullable=False),
        sa.Column("capabilities", sa.JSON(), nullable=True),
    ]


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())

    if "user_group" not in existing:
        op.create_table(
            "user_group",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
            sa.Column("description", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            **NO_ID_REUSE,
        )

    if "user_group_member" not in existing:
        op.create_table(
            "user_group_member",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("group_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(["group_id"], ["user_group.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("group_id", "user_id", name="uq_groupmember"),
            **NO_ID_REUSE,
        )

    if "group_grant" not in existing:
        op.create_table(
            "group_grant",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("group_id", sa.Integer(), nullable=False),
            *_scope_columns(),
            sa.ForeignKeyConstraint(["group_id"], ["user_group.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("group_id", "scope_type", "scope_id", name="uq_groupgrant_scope"),
            **NO_ID_REUSE,
        )

    if "user_grant" not in existing:
        op.create_table(
            "user_grant",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            *_scope_columns(),
            sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "scope_type", "scope_id", name="uq_usergrant_scope"),
            **NO_ID_REUSE,
        )

    if "temporary_grant" not in existing:
        op.create_table(
            "temporary_grant",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("group_id", sa.Integer(), nullable=True),
            *_scope_columns(),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("reason", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
            sa.Column("created_by_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint(
                "(user_id IS NULL AND group_id IS NOT NULL)"
                " OR (user_id IS NOT NULL AND group_id IS NULL)",
                name="ck_temporarygrant_one_principal",
            ),
            sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
            sa.ForeignKeyConstraint(["group_id"], ["user_group.id"]),
            sa.ForeignKeyConstraint(["created_by_id"], ["user.id"]),
            sa.PrimaryKeyConstraint("id"),
            **NO_ID_REUSE,
        )

    # Each index on its own, whether or not its table was just created: an
    # interruption between a table and its indexes is completed by the next
    # run instead of leaving the table without them (the unique index on a
    # group's name above all).
    for table, columns in _INDEXES:
        present = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}
        for column, unique in columns:
            name = f"ix_{table}_{column}"
            if name not in present:
                op.create_index(name, table, [column], unique=unique)


def downgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    for table in (
        "temporary_grant",
        "user_grant",
        "group_grant",
        "user_group_member",
        "user_group",
    ):
        if table in existing:
            op.drop_table(table)
