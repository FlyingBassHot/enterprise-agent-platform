"""scope user memories by agent

Revision ID: e9f0a1b2c3d4
Revises: a7b8c9d0e1f2
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e9f0a1b2c3d4"
down_revision: str | Sequence[str] | None = "a7b8c9d0e1f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing rows keep agent_id NULL and stay visible only through the
    # legacy (agent_id=None) read path. SQLite rebuilds the table here; other
    # dialects issue plain ALTER statements.
    with op.batch_alter_table("user_memories") as batch_op:
        batch_op.add_column(sa.Column("agent_id", sa.String(length=36), nullable=True))
        batch_op.drop_constraint("uq_user_memory_fingerprint", type_="unique")
        batch_op.create_unique_constraint(
            "uq_user_memory_agent_fingerprint",
            ["user_id", "agent_id", "fingerprint"],
        )
        batch_op.create_index(
            "ix_user_memories_agent_id",
            ["agent_id"],
            unique=False,
        )


def downgrade() -> None:
    # Collapses per-agent duplicates only if the old (user_id, fingerprint)
    # uniqueness can be restored; conflicting data makes this fail loudly.
    with op.batch_alter_table("user_memories") as batch_op:
        batch_op.drop_index("ix_user_memories_agent_id")
        batch_op.drop_constraint("uq_user_memory_agent_fingerprint", type_="unique")
        batch_op.create_unique_constraint(
            "uq_user_memory_fingerprint",
            ["user_id", "fingerprint"],
        )
        batch_op.drop_column("agent_id")
