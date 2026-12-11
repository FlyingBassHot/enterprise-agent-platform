"""per-user file storage, originals, parsed markdown and artifact ingestion

Revision ID: rag004
Revises: rag003
Create Date: 2026-12-08 00:00:00.000000

Additive only: no existing table is renamed or dropped, so a downgrade removes
only the new tables and leaves document/artifact data untouched.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "rag004"
down_revision: str | Sequence[str] | None = "rag003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_stored_objects",
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("content_type", sa.String(length=120), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("ref_count", sa.Integer(), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "sha256", name="uq_user_stored_object_hash"),
    )
    with op.batch_alter_table("user_stored_objects", schema=None) as batch_op:
        batch_op.create_index(
            "ix_user_stored_objects_owner_size", ["owner_id", "size"], unique=False
        )

    op.create_table(
        "knowledge_originals",
        sa.Column("document_id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("object_id", sa.String(length=36), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("content_type", sa.String(length=120), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["object_id"], ["user_stored_objects.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", "version", name="uq_knowledge_original_version"),
    )
    with op.batch_alter_table("knowledge_originals", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_knowledge_originals_document_id"), ["document_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_knowledge_originals_owner_id"), ["owner_id"], unique=False
        )
        batch_op.create_index("ix_knowledge_originals_object", ["object_id"], unique=False)
        batch_op.create_index(
            "ix_knowledge_originals_owner_hash", ["owner_id", "sha256"], unique=False
        )

    op.create_table(
        "knowledge_parsed_documents",
        sa.Column("document_id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("original_id", sa.String(length=36), nullable=True),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("parser", sa.String(length=64), nullable=False),
        sa.Column("parser_version", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False),
        sa.Column("section_count", sa.Integer(), nullable=False),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["original_id"], ["knowledge_originals.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", "version", name="uq_knowledge_parsed_version"),
    )
    with op.batch_alter_table("knowledge_parsed_documents", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_knowledge_parsed_documents_document_id"),
            ["document_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_knowledge_parsed_documents_owner_id"), ["owner_id"], unique=False
        )
        batch_op.create_index("ix_knowledge_parsed_status", ["status"], unique=False)

    op.create_table(
        "artifact_ingestions",
        sa.Column("artifact_id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("document_id", sa.String(length=36), nullable=True),
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(["artifact_id"], ["artifacts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("artifact_ingestions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_artifact_ingestions_artifact_id"), ["artifact_id"], unique=True
        )
        batch_op.create_index(
            batch_op.f("ix_artifact_ingestions_owner_id"), ["owner_id"], unique=False
        )
        batch_op.create_index("ix_artifact_ingestions_status", ["status"], unique=False)
        batch_op.create_index(
            "ix_artifact_ingestions_document", ["document_id"], unique=False
        )


def downgrade() -> None:
    op.drop_table("artifact_ingestions")
    op.drop_table("knowledge_parsed_documents")
    op.drop_table("knowledge_originals")
    op.drop_table("user_stored_objects")
