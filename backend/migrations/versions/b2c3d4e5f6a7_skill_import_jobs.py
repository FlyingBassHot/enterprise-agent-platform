"""skill import jobs and provenance

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-02 21:10:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("skills", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "review_status",
                sa.String(length=16),
                nullable=False,
                server_default="approved",
            )
        )
        batch_op.add_column(
            sa.Column(
                "source_meta",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )

    op.create_table(
        "skill_import_jobs",
        sa.Column("actor_id", sa.String(length=36), nullable=False),
        sa.Column("request_key", sa.String(length=64), nullable=False),
        sa.Column("source_type", sa.String(length=16), nullable=False),
        sa.Column("source_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("repository", sa.String(length=300), nullable=False),
        sa.Column("ref", sa.String(length=255), nullable=True),
        sa.Column("commit_sha", sa.String(length=64), nullable=False),
        sa.Column("subpath", sa.String(length=500), nullable=False),
        sa.Column("staging_path", sa.String(length=1000), nullable=False),
        sa.Column("candidates", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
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
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("skill_import_jobs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_skill_import_jobs_actor_id"), ["actor_id"])
        batch_op.create_index(batch_op.f("ix_skill_import_jobs_request_key"), ["request_key"])
        batch_op.create_index(batch_op.f("ix_skill_import_jobs_status"), ["status"])


def downgrade() -> None:
    with op.batch_alter_table("skill_import_jobs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_skill_import_jobs_status"))
        batch_op.drop_index(batch_op.f("ix_skill_import_jobs_request_key"))
        batch_op.drop_index(batch_op.f("ix_skill_import_jobs_actor_id"))
    op.drop_table("skill_import_jobs")

    with op.batch_alter_table("skills", schema=None) as batch_op:
        batch_op.drop_column("source_meta")
        batch_op.drop_column("review_status")
