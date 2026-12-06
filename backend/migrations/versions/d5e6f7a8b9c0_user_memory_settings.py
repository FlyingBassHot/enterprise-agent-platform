"""add per-user long-term memory switches

Revision ID: d5e6f7a8b9c0
Revises: c26a0c0de006
Create Date: 2026-12-06 10:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d5e6f7a8b9c0"
down_revision: Union[str, Sequence[str], None] = "c26a0c0de006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Store the runtime read/write switches per user (default: enabled)."""
    op.create_table(
        "user_memory_settings",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("read_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("write_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("user_id"),
    )


def downgrade() -> None:
    """Drop the per-user memory switches."""
    op.drop_table("user_memory_settings")
