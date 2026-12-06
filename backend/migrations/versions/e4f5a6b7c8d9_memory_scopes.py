"""add user/workspace/agent scopes to user memories

Revision ID: e4f5a6b7c8d9
Revises: f7c1a2b3d4e5
Create Date: 2026-12-06 12:00:00.000000

Back up /data/platform.db before deploying this revision. The upgrade rewrites
every existing user_memories row (scope, source ids, status, importance,
revision, scope_key); id and content are preserved. Existing rows become
agent-scoped with an "agent:legacy" scope_key when agent_id is NULL.

Downgrade drops the scope metadata and restores the old
(user_id, agent_id, fingerprint) uniqueness. Scoped rows collapse back to one
namespace, so a database holding rows that would collide can make the
downgrade fail loudly instead of silently dropping data.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4f5a6b7c8d9"
down_revision: str | Sequence[str] | None = "f7c1a2b3d4e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCOPE_CHECK = (
    "(scope = 'user' AND agent_id IS NULL AND workspace_id IS NULL) OR "
    "(scope = 'workspace' AND workspace_id IS NOT NULL AND agent_id IS NULL) OR "
    "(scope = 'agent' AND workspace_id IS NULL)"
)

BACKFILL = """
UPDATE user_memories
SET scope = 'agent',
    source_agent_id = agent_id,
    source_session_id = conversation_id,
    status = 'active',
    importance = confidence,
    revision = 1,
    scope_key = 'agent:' || COALESCE(agent_id, 'legacy')
"""

NEW_COLUMNS = (
    "scope_key",
    "revision",
    "summary",
    "importance",
    "status",
    "source_session_id",
    "source_agent_id",
    "workspace_id",
    "scope",
)


def upgrade() -> None:
    """Add scope metadata, backfill legacy rows as agent-scoped, tighten keys."""
    with op.batch_alter_table("user_memories") as batch_op:
        batch_op.add_column(
            sa.Column("scope", sa.String(length=16), server_default="agent", nullable=False)
        )
        batch_op.add_column(sa.Column("workspace_id", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column("source_agent_id", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column("source_session_id", sa.String(length=36), nullable=True))
        batch_op.add_column(
            sa.Column("status", sa.String(length=16), server_default="active", nullable=False)
        )
        batch_op.add_column(
            sa.Column("importance", sa.Float(), server_default=sa.text("0.5"), nullable=False)
        )
        batch_op.add_column(sa.Column("summary", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False)
        )
        # Added nullable so existing rows can be backfilled, then made NOT NULL.
        batch_op.add_column(sa.Column("scope_key", sa.String(length=64), nullable=True))
        batch_op.drop_constraint("uq_user_memory_agent_fingerprint", type_="unique")

    op.execute(sa.text(BACKFILL))

    with op.batch_alter_table("user_memories") as batch_op:
        batch_op.alter_column(
            "scope_key", existing_type=sa.String(length=64), nullable=False
        )
        batch_op.create_index(
            "uq_user_memory_scope_fingerprint",
            ["user_id", "scope_key", "fingerprint"],
            unique=True,
        )
        batch_op.create_index(
            "ix_user_memories_user_scope_agent",
            ["user_id", "scope", "agent_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_user_memories_user_scope_workspace",
            ["user_id", "scope", "workspace_id"],
            unique=False,
        )
        batch_op.create_check_constraint("ck_user_memory_scope", SCOPE_CHECK)

    with op.batch_alter_table("user_memory_settings") as batch_op:
        batch_op.add_column(
            sa.Column("share_user", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch_op.add_column(
            sa.Column("share_workspace", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    """Drop scope metadata and the sharing switches, restore old uniqueness."""
    with op.batch_alter_table("user_memory_settings") as batch_op:
        batch_op.drop_column("share_workspace")
        batch_op.drop_column("share_user")

    with op.batch_alter_table("user_memories") as batch_op:
        batch_op.drop_index("ix_user_memories_user_scope_workspace")
        batch_op.drop_index("ix_user_memories_user_scope_agent")
        batch_op.drop_index("uq_user_memory_scope_fingerprint")
        batch_op.drop_constraint("ck_user_memory_scope", type_="check")
        batch_op.create_unique_constraint(
            "uq_user_memory_agent_fingerprint",
            ["user_id", "agent_id", "fingerprint"],
        )
        for column in NEW_COLUMNS:
            batch_op.drop_column(column)
