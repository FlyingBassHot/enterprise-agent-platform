"""add knowledge embedding index version

Revision ID: f7c1a2b3d4e5
Revises: d5e6f7a8b9c0
Create Date: 2026-12-06 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f7c1a2b3d4e5"
down_revision: Union[str, Sequence[str], None] = "d5e6f7a8b9c0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Track the embedding index version on bases and records."""
    for table in ("knowledge_bases", "embedding_records"):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(
                sa.Column(
                    "index_version",
                    sa.String(length=64),
                    nullable=False,
                    server_default="1",
                )
            )


def downgrade() -> None:
    """Drop the embedding index version columns."""
    for table in ("embedding_records", "knowledge_bases"):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_column("index_version")
