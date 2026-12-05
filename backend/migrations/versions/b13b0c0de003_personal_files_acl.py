"""personal file metadata and directory permissions

Revision ID: b13b0c0de003
Revises: a7b8c9d0e1f2
Create Date: 2026-12-05 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "b13b0c0de003"
down_revision: Union[str, Sequence[str], None] = "a7b8c9d0e1f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create stable file metadata and directory ACL tables."""
    op.create_table(
        "file_metadata",
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("parent_id", sa.String(length=36), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("virtual_path", sa.String(length=4096), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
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
        sa.ForeignKeyConstraint(["parent_id"], ["file_metadata.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "owner_id", "virtual_path", name="uq_file_metadata_owner_path"
        ),
    )
    with op.batch_alter_table("file_metadata", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_file_metadata_owner_id"), ["owner_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_file_metadata_parent_id"), ["parent_id"], unique=False
        )

    op.create_table(
        "directory_permissions",
        sa.Column("directory_id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("grantee_id", sa.String(length=36), nullable=False),
        sa.Column("allow", sa.JSON(), nullable=False),
        sa.Column("deny", sa.JSON(), nullable=False),
        sa.Column("inherit", sa.Boolean(), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["directory_id"], ["file_metadata.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "directory_id",
            "grantee_id",
            name="uq_directory_permission_grantee",
        ),
    )
    with op.batch_alter_table("directory_permissions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_directory_permissions_directory_id"),
            ["directory_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_directory_permissions_owner_id"),
            ["owner_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_directory_permissions_grantee_id"),
            ["grantee_id"],
            unique=False,
        )


def downgrade() -> None:
    """Drop directory ACL and file metadata tables."""
    with op.batch_alter_table("directory_permissions", schema=None) as batch_op:
        batch_op.drop_index(
            batch_op.f("ix_directory_permissions_grantee_id")
        )
        batch_op.drop_index(batch_op.f("ix_directory_permissions_owner_id"))
        batch_op.drop_index(
            batch_op.f("ix_directory_permissions_directory_id")
        )
    op.drop_table("directory_permissions")
    with op.batch_alter_table("file_metadata", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_file_metadata_parent_id"))
        batch_op.drop_index(batch_op.f("ix_file_metadata_owner_id"))
    op.drop_table("file_metadata")
