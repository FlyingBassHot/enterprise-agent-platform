"""agent publishing fields and user grants

Revision ID: b11b0c0de002
Revises: a7b8c9d0e1f2
Create Date: 2026-12-05 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b11b0c0de002'
down_revision: Union[str, Sequence[str], None] = 'a7b8c9d0e1f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Split publishing metadata from runtime config and add user grants."""
    with op.batch_alter_table('agents', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                'display_name', sa.String(length=120), nullable=False, server_default=''
            )
        )
        batch_op.add_column(
            sa.Column('avatar', sa.String(length=255), nullable=False, server_default='')
        )
        batch_op.add_column(
            sa.Column(
                'visibility', sa.String(length=16), nullable=False, server_default='all'
            )
        )
        batch_op.add_column(
            sa.Column('max_concurrency', sa.Integer(), nullable=False, server_default='4')
        )
        batch_op.add_column(
            sa.Column('max_queue_size', sa.Integer(), nullable=False, server_default='20')
        )

    op.create_table(
        'user_agent_permissions',
        sa.Column('agent_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('granted_by', sa.String(length=36), nullable=True),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('(CURRENT_TIMESTAMP)'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(['agent_id'], ['agents.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('agent_id', 'user_id', name='uq_user_agent_permission'),
    )
    with op.batch_alter_table('user_agent_permissions', schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f('ix_user_agent_permissions_agent_id'), ['agent_id'], unique=False
        )
        batch_op.create_index(
            batch_op.f('ix_user_agent_permissions_user_id'), ['user_id'], unique=False
        )


def downgrade() -> None:
    """Drop grants and publishing columns."""
    with op.batch_alter_table('user_agent_permissions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_user_agent_permissions_user_id'))
        batch_op.drop_index(batch_op.f('ix_user_agent_permissions_agent_id'))
    op.drop_table('user_agent_permissions')

    with op.batch_alter_table('agents', schema=None) as batch_op:
        batch_op.drop_column('max_queue_size')
        batch_op.drop_column('max_concurrency')
        batch_op.drop_column('visibility')
        batch_op.drop_column('avatar')
        batch_op.drop_column('display_name')
