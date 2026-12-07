"""compaction entries

Revision ID: a8b9c0d1e2f3
Revises: e4f5a6b7c8d9
Create Date: 2026-12-07

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a8b9c0d1e2f3"
down_revision: str | Sequence[str] | None = "e4f5a6b7c8d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "compaction_entries",
        sa.Column("execution_id", sa.String(length=36), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("first_kept_entry_id", sa.String(length=128), nullable=True),
        sa.Column("boundary_index", sa.Integer(), nullable=False),
        sa.Column("tokens_before", sa.Integer(), nullable=False),
        sa.Column("tokens_after", sa.Integer(), nullable=False),
        sa.Column("usage", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(
            ["execution_id"], ["agent_executions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("compaction_entries", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_compaction_entries_execution_id"),
            ["execution_id"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("compaction_entries", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_compaction_entries_execution_id"))
    op.drop_table("compaction_entries")
