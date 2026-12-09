"""RAG model role bindings (chat/vision/embedding/memory/reranker)

Revision ID: rag006
Revises: rag005
Create Date: 2026-12-08

Additive only: one row per administered RAG role, pointing at an existing
``model_configs`` row. Credentials stay on ``model_providers``. Downgrade drops
only this binding table; it never touches providers, configs or user data.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "rag006"
down_revision: str | Sequence[str] | None = "rag005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "rag_model_roles"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column(
            "config_id",
            sa.String(length=36),
            sa.ForeignKey("model_configs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "enabled", sa.Boolean(), nullable=False, server_default=sa.text("1")
        ),
        sa.Column("embedding_dimensions", sa.Integer(), nullable=True),
        sa.Column("max_input_tokens", sa.Integer(), nullable=True),
        sa.Column("batch_size", sa.Integer(), nullable=True),
        sa.Column("updated_by", sa.String(length=36), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_rag_model_roles_role", TABLE, ["role"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_rag_model_roles_role", table_name=TABLE)
    op.drop_table(TABLE)
