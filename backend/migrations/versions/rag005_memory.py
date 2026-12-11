"""long-term memory lifecycle: subjects, versions, sources, consolidation, fences

Revision ID: rag005
Revises: rag004
Create Date: 2026-12-08

Additive only. Existing ``user_memories`` rows keep their content and scope;
new columns receive safe defaults (``subject_type='user'``, index pending,
observation_count=1). Downgrade drops the new tables and columns; it does not
touch memory bodies.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "rag005"
down_revision: str | Sequence[str] | None = "rag004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_COLUMNS: tuple[tuple[str, sa.Column], ...] = (
    (
        "subject_type",
        sa.Column("subject_type", sa.String(length=24), nullable=False, server_default="user"),
    ),
    ("subject_key", sa.Column("subject_key", sa.String(length=64), nullable=True)),
    ("attribute_key", sa.Column("attribute_key", sa.String(length=64), nullable=True)),
    (
        "content_version",
        sa.Column("content_version", sa.Integer(), nullable=False, server_default="1"),
    ),
    (
        "observation_count",
        sa.Column("observation_count", sa.Integer(), nullable=False, server_default="1"),
    ),
    (
        "index_status",
        sa.Column("index_status", sa.String(length=16), nullable=False, server_default="pending"),
    ),
    (
        "access_count",
        sa.Column("access_count", sa.Integer(), nullable=False, server_default="0"),
    ),
    ("last_accessed_at", sa.Column("last_accessed_at", sa.DateTime(timezone=True), nullable=True)),
    ("expires_at", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True)),
    ("superseded_by", sa.Column("superseded_by", sa.String(length=36), nullable=True)),
    ("deleted_at", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)),
)


def upgrade() -> None:
    with op.batch_alter_table("user_memories") as batch:
        for _, column in _NEW_COLUMNS:
            batch.add_column(column)
    op.create_index(
        "ix_user_memories_user_status", "user_memories", ["user_id", "status"]
    )
    op.create_index(
        "ix_user_memories_user_index_status",
        "user_memories",
        ["user_id", "index_status"],
    )
    op.create_index(
        "ix_user_memories_subject",
        "user_memories",
        ["user_id", "subject_type", "subject_key", "attribute_key"],
    )

    op.create_table(
        "memory_versions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "memory_id",
            sa.String(length=36),
            sa.ForeignKey("user_memories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
        sa.Column("importance", sa.Float(), nullable=False, server_default="0"),
        sa.Column("subject_type", sa.String(length=24), nullable=False),
        sa.Column("subject_key", sa.String(length=64), nullable=True),
        sa.Column("attribute_key", sa.String(length=64), nullable=True),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("actor_id", sa.String(length=36), nullable=True),
        sa.Column("source_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.UniqueConstraint("memory_id", "revision", name="uq_memory_version_revision"),
    )
    op.create_index("ix_memory_versions_memory_id", "memory_versions", ["memory_id"])
    op.create_index(
        "ix_memory_versions_memory_created",
        "memory_versions",
        ["memory_id", "created_at"],
    )

    op.create_table(
        "memory_sources",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "memory_id",
            sa.String(length=36),
            sa.ForeignKey("user_memories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("source_type", sa.String(length=16), nullable=False),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=True),
        sa.Column("message_id", sa.String(length=36), nullable=True),
        sa.Column("excerpt", sa.Text(), nullable=True),
        sa.Column(
            "verified", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.UniqueConstraint(
            "memory_id", "source_type", "source_id", name="uq_memory_source_origin"
        ),
    )
    op.create_index("ix_memory_sources_memory_id", "memory_sources", ["memory_id"])
    op.create_index("ix_memory_sources_memory", "memory_sources", ["memory_id"])

    op.create_table(
        "memory_deletion_fences",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column(
            "source_type", sa.String(length=16), nullable=False, server_default="message"
        ),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=True),
        sa.Column("memory_id", sa.String(length=36), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.UniqueConstraint(
            "user_id", "source_type", "source_id", name="uq_memory_deletion_fence"
        ),
    )
    op.create_index(
        "ix_memory_deletion_fences_user_id",
        "memory_deletion_fences",
        ["user_id"],
    )
    op.create_index(
        "ix_memory_deletion_fences_user",
        "memory_deletion_fences",
        ["user_id"],
    )

    op.create_table(
        "memory_consolidation_runs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column(
            "trigger", sa.String(length=16), nullable=False, server_default="manual"
        ),
        sa.Column(
            "status", sa.String(length=16), nullable=False, server_default="pending"
        ),
        sa.Column("scope", sa.String(length=16), nullable=True),
        sa.Column("agent_id", sa.String(length=36), nullable=True),
        sa.Column("workspace_id", sa.String(length=36), nullable=True),
        sa.Column(
            "candidate_count", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("added", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("merged", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("archived", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("conflicted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index(
        "ix_memory_consolidation_runs_user_id",
        "memory_consolidation_runs",
        ["user_id"],
    )
    op.create_index(
        "ix_memory_consolidation_runs_user_status",
        "memory_consolidation_runs",
        ["user_id", "status"],
    )

    op.create_table(
        "memory_consolidation_actions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(length=36),
            sa.ForeignKey("memory_consolidation_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "memory_id",
            sa.String(length=36),
            sa.ForeignKey("user_memories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("before_revision", sa.Integer(), nullable=True),
        sa.Column("after_revision", sa.Integer(), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index(
        "ix_memory_consolidation_actions_run_id",
        "memory_consolidation_actions",
        ["run_id"],
    )
    op.create_index(
        "ix_memory_consolidation_actions_run",
        "memory_consolidation_actions",
        ["run_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_memory_consolidation_actions_run",
        table_name="memory_consolidation_actions",
    )
    op.drop_index(
        "ix_memory_consolidation_actions_run_id",
        table_name="memory_consolidation_actions",
    )
    op.drop_table("memory_consolidation_actions")

    op.drop_index(
        "ix_memory_consolidation_runs_user_status",
        table_name="memory_consolidation_runs",
    )
    op.drop_index(
        "ix_memory_consolidation_runs_user_id",
        table_name="memory_consolidation_runs",
    )
    op.drop_table("memory_consolidation_runs")

    op.drop_index(
        "ix_memory_deletion_fences_user", table_name="memory_deletion_fences"
    )
    op.drop_index(
        "ix_memory_deletion_fences_user_id", table_name="memory_deletion_fences"
    )
    op.drop_table("memory_deletion_fences")

    op.drop_index("ix_memory_sources_memory", table_name="memory_sources")
    op.drop_index("ix_memory_sources_memory_id", table_name="memory_sources")
    op.drop_table("memory_sources")

    op.drop_index(
        "ix_memory_versions_memory_created", table_name="memory_versions"
    )
    op.drop_index("ix_memory_versions_memory_id", table_name="memory_versions")
    op.drop_table("memory_versions")

    op.drop_index("ix_user_memories_subject", table_name="user_memories")
    op.drop_index(
        "ix_user_memories_user_index_status", table_name="user_memories"
    )
    op.drop_index("ix_user_memories_user_status", table_name="user_memories")
    with op.batch_alter_table("user_memories") as batch:
        for name, _ in reversed(_NEW_COLUMNS):
            batch.drop_column(name)
