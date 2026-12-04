"""user memories

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-12-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3d4e5f6a7b8"
down_revision: str | Sequence[str] | None = "b2c3d4e5f6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Databases upgraded from the old memory-only branch were stamped
    # a1b2c3d4e5f6 and already contain this table. Keep their rows untouched.
    if "user_memories" in sa.inspect(op.get_bind()).get_table_names():
        return

    op.create_table(
        "user_memories",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "fingerprint", name="uq_user_memory_fingerprint"),
    )
    op.create_index("ix_user_memories_user_id", "user_memories", ["user_id"], unique=False)
    op.create_index(
        "ix_user_memories_conversation_id",
        "user_memories",
        ["conversation_id"],
        unique=False,
    )


def downgrade() -> None:
    # WARNING: a database that already had user_memories before this revision
    # (the old memory-only branch) loses those pre-existing rows here. Alembic
    # cannot distinguish them from rows this revision would have created.
    op.drop_index("ix_user_memories_conversation_id", table_name="user_memories")
    op.drop_index("ix_user_memories_user_id", table_name="user_memories")
    op.drop_table("user_memories")
