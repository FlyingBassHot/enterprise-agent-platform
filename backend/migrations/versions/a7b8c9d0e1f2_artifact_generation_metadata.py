"""artifact generation metadata

Revision ID: a7b8c9d0e1f2
Revises: d4e5f6a7b8c9
Create Date: 2026-12-04 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a7b8c9d0e1f2"
down_revision: Union[str, Sequence[str], None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("artifacts", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("format", sa.String(length=16), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column(
                "status", sa.String(length=16), nullable=False, server_default="ready"
            )
        )
        batch_op.add_column(
            sa.Column("version", sa.Integer(), nullable=False, server_default="1")
        )
        batch_op.add_column(sa.Column("execution_id", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column("message_id", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column("tool_call_id", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("checksum", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("error", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "tenant_id", sa.String(length=64), nullable=False, server_default="default"
            )
        )
        batch_op.add_column(sa.Column("agent_id", sa.String(length=36), nullable=True))
    with op.batch_alter_table("artifacts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_artifacts_status"), ["status"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_artifacts_execution_id"), ["execution_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_artifacts_message_id"), ["message_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_artifacts_agent_id"), ["agent_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("artifacts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_artifacts_agent_id"))
        batch_op.drop_index(batch_op.f("ix_artifacts_message_id"))
        batch_op.drop_index(batch_op.f("ix_artifacts_execution_id"))
        batch_op.drop_index(batch_op.f("ix_artifacts_status"))
        batch_op.drop_column("agent_id")
        batch_op.drop_column("tenant_id")
        batch_op.drop_column("error")
        batch_op.drop_column("checksum")
        batch_op.drop_column("tool_call_id")
        batch_op.drop_column("message_id")
        batch_op.drop_column("execution_id")
        batch_op.drop_column("version")
        batch_op.drop_column("status")
        batch_op.drop_column("format")
