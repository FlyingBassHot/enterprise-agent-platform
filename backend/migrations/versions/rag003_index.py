"""retrieval index generations and retrieval metrics

Revision ID: rag003
Revises: rag002
Create Date: 2026-12-08 00:00:00.000000

Additive only. Qdrant collections are external; this migration records the
generation/physical-collection mapping and retrieval observability. The partial
unique index enforces at most one active generation per logical collection,
which is the SQLite-side CAS invariant used by ``IndexGenerationService``.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "rag003"
down_revision: str | Sequence[str] | None = "rag002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "index_generations",
        sa.Column("collection", sa.String(length=64), nullable=False),
        sa.Column("generation", sa.String(length=64), nullable=False),
        sa.Column("physical_collection", sa.String(length=160), nullable=False),
        sa.Column("provider", sa.String(length=120), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("dimension", sa.Integer(), nullable=False),
        sa.Column("index_version", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stats", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "collection", "generation", name="uq_index_generation_collection_generation"
        ),
        sa.UniqueConstraint("physical_collection"),
    )
    with op.batch_alter_table("index_generations", schema=None) as batch_op:
        batch_op.create_index(
            "ix_index_generations_collection_status",
            ["collection", "status"],
            unique=False,
        )
        batch_op.create_index(
            "uq_index_generations_active_collection",
            ["collection"],
            unique=True,
            sqlite_where=sa.text("status = 'active'"),
            postgresql_where=sa.text("status = 'active'"),
        )

    op.create_table(
        "retrieval_metrics",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=True),
        sa.Column("query_hash", sa.String(length=64), nullable=False),
        sa.Column("query_chars", sa.Integer(), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("degraded", sa.Boolean(), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("candidate_count", sa.Integer(), nullable=False),
        sa.Column("result_count", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("generation", sa.String(length=64), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("retrieval_metrics", schema=None) as batch_op:
        batch_op.create_index(
            "ix_retrieval_metrics_created_kind",
            ["created_at", "kind"],
            unique=False,
        )
        batch_op.create_index(
            "ix_retrieval_metrics_user_created",
            ["user_id", "created_at"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("retrieval_metrics", schema=None) as batch_op:
        batch_op.drop_index("ix_retrieval_metrics_user_created")
        batch_op.drop_index("ix_retrieval_metrics_created_kind")
    op.drop_table("retrieval_metrics")

    with op.batch_alter_table("index_generations", schema=None) as batch_op:
        batch_op.drop_index("uq_index_generations_active_collection")
        batch_op.drop_index("ix_index_generations_collection_status")
    op.drop_table("index_generations")
