"""unified skill repository

Revision ID: a1b2c3d4e5f6
Revises: f3a4b5c6d7e8
Create Date: 2026-12-02 20:30:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "f3a4b5c6d7e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("skills", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("source", sa.String(length=16), nullable=False, server_default="imported")
        )
        batch_op.add_column(
            sa.Column("scope_id", sa.String(length=64), nullable=False, server_default="public")
        )
        batch_op.add_column(
            sa.Column("content_hash", sa.String(length=64), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("source_ref", sa.String(length=1000), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("package_path", sa.String(length=1000), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("status", sa.String(length=16), nullable=False, server_default="installed")
        )
        batch_op.alter_column("source_path", type_=sa.String(length=1000), existing_type=sa.String(length=500))
        batch_op.drop_index("ix_skills_name")
        batch_op.create_index("ix_skills_name", ["name"], unique=False)
        batch_op.create_index("ix_skills_scope_id", ["scope_id"], unique=False)
        batch_op.create_unique_constraint("uq_skill_scope_name", ["scope_id", "name"])

    with op.batch_alter_table("skill_versions", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("content_hash", sa.String(length=64), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("package_path", sa.String(length=1000), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("source_ref", sa.String(length=1000), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("status", sa.String(length=16), nullable=False, server_default="installed")
        )
        batch_op.add_column(sa.Column("created_by", sa.String(length=36), nullable=True))

    op.create_table(
        "agent_skill_bindings",
        sa.Column("agent_id", sa.String(length=36), nullable=False),
        sa.Column("skill_id", sa.String(length=36), nullable=False),
        sa.Column("version_id", sa.String(length=36), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("bound_by", sa.String(length=36), nullable=True),
        sa.Column("id", sa.String(length=36), nullable=False),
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
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["skill_id"], ["skills.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["version_id"], ["skill_versions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("agent_id", "skill_id", name="uq_agent_skill_binding"),
    )
    with op.batch_alter_table("agent_skill_bindings", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_agent_skill_bindings_agent_id"), ["agent_id"])
        batch_op.create_index(batch_op.f("ix_agent_skill_bindings_skill_id"), ["skill_id"])

    op.create_table(
        "skill_install_events",
        sa.Column("skill_id", sa.String(length=36), nullable=True),
        sa.Column("version", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("source_ref", sa.String(length=1000), nullable=False),
        sa.Column("actor_id", sa.String(length=36), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["skill_id"], ["skills.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("skill_install_events", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_skill_install_events_skill_id"), ["skill_id"]
        )


def downgrade() -> None:
    with op.batch_alter_table("skill_install_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_skill_install_events_skill_id"))
    op.drop_table("skill_install_events")

    with op.batch_alter_table("agent_skill_bindings", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_agent_skill_bindings_skill_id"))
        batch_op.drop_index(batch_op.f("ix_agent_skill_bindings_agent_id"))
    op.drop_table("agent_skill_bindings")

    with op.batch_alter_table("skill_versions", schema=None) as batch_op:
        batch_op.drop_column("created_by")
        batch_op.drop_column("status")
        batch_op.drop_column("source_ref")
        batch_op.drop_column("package_path")
        batch_op.drop_column("content_hash")

    with op.batch_alter_table("skills", schema=None) as batch_op:
        batch_op.drop_constraint("uq_skill_scope_name", type_="unique")
        batch_op.drop_index("ix_skills_scope_id")
        batch_op.drop_index("ix_skills_name")
        batch_op.create_index("ix_skills_name", ["name"], unique=True)
        batch_op.alter_column("source_path", type_=sa.String(length=500), existing_type=sa.String(length=1000))
        batch_op.drop_column("status")
        batch_op.drop_column("package_path")
        batch_op.drop_column("source_ref")
        batch_op.drop_column("content_hash")
        batch_op.drop_column("scope_id")
        batch_op.drop_column("source")
