"""add conversation branch provenance

Revision ID: b8c9d0e1f2a3
Revises: d4e5f6a7b8c9
Create Date: 2026-12-04 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8c9d0e1f2a3"
down_revision: str | Sequence[str] | None = "d4e5f6a7b8c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Record which conversation/message a branch was forked from."""
    with op.batch_alter_table("conversations", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("parent_conversation_id", sa.String(length=36), nullable=True)
        )
        batch_op.add_column(
            sa.Column("branch_from_message_id", sa.String(length=36), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_conversations_parent_conversation_id_conversations",
            "conversations",
            ["parent_conversation_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(
            batch_op.f("ix_conversations_parent_conversation_id"),
            ["parent_conversation_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_conversations_branch_from_message_id"),
            ["branch_from_message_id"],
            unique=False,
        )


def downgrade() -> None:
    """Drop branch provenance, leaving conversations and messages intact."""
    with op.batch_alter_table("conversations", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_conversations_branch_from_message_id"))
        batch_op.drop_index(batch_op.f("ix_conversations_parent_conversation_id"))
        batch_op.drop_constraint(
            "fk_conversations_parent_conversation_id_conversations",
            type_="foreignkey",
        )
        batch_op.drop_column("branch_from_message_id")
        batch_op.drop_column("parent_conversation_id")
