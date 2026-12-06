"""add conversation workspace folder path

Revision ID: c26a0c0de006
Revises: f19a0c0de005
Create Date: 2026-12-05 14:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c26a0c0de006"
down_revision: Union[str, Sequence[str], None] = "f19a0c0de005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Attach each conversation to an optional virtual workspace folder."""
    with op.batch_alter_table("conversations", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "workspace_path",
                sa.String(length=512),
                nullable=False,
                server_default="",
            )
        )


def downgrade() -> None:
    """Drop the virtual workspace folder binding."""
    with op.batch_alter_table("conversations", schema=None) as batch_op:
        batch_op.drop_column("workspace_path")
