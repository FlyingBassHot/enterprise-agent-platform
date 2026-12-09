"""personal knowledge bases, user settings and version bookkeeping

Revision ID: rag001
Revises: a8b9c0d1e2f3
Create Date: 2026-12-08 21:00:00.000000

Adds the one-private-library-per-user model without deleting any legacy row:
* ``knowledge_bases.is_personal`` + partial unique index on ``owner_id``.
* ``knowledge_bases.name`` loses its global unique index (per-owner names).
* document parsed preview/parser/source columns, version kind/status columns.
* ``user_knowledge_settings``.
* Backfill: create a personal base for every user, move documents to the
  owner's personal base, disable legacy shared bases. Files are untouched.

Downgrade drops only what this revision added. Legacy shared bases are *not*
re-enabled automatically because their previous document membership cannot be
reconstructed; re-enable manually if required.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "rag001"
down_revision: str | Sequence[str] | None = "a8b9c0d1e2f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEFAULT_EMBEDDING_MODEL = "hash-384"
_DEFAULT_INDEX_VERSION = "1"
_DEFAULT_CHUNK_SIZE = 900
_DEFAULT_CHUNK_OVERLAP = 120


def _personal_base_name(display_name: str | None, username: str | None, user_id: str) -> str:
    label = (display_name or "").strip() or (username or "").strip() or f"用户 {user_id[:8]}"
    return f"{label} 的个人知识库"[:120]


def _existing_names(bind: sa.Connection, owner_id: str) -> set[str]:
    rows = bind.execute(
        sa.text("SELECT name FROM knowledge_bases WHERE owner_id = :owner"),
        {"owner": owner_id},
    ).all()
    return {row[0] for row in rows}


def _unique_name(bind: sa.Connection, owner_id: str, candidate: str) -> str:
    names = _existing_names(bind, owner_id)
    if candidate not in names:
        return candidate
    suffixed = f"{candidate[:100]}（{owner_id[:8]}）"[:120]
    if suffixed not in names:
        return suffixed
    counter = 2
    while True:
        numbered = f"{candidate[:90]}（{owner_id[:8]}-{counter}）"[:120]
        if numbered not in names:
            return numbered
        counter += 1


def _latest_base_settings(bind: sa.Connection, owner_id: str) -> tuple[str, str, int, int]:
    row = bind.execute(
        sa.text(
            "SELECT embedding_model, index_version, chunk_size, chunk_overlap "
            "FROM knowledge_bases WHERE owner_id = :owner "
            "ORDER BY created_at DESC, id DESC LIMIT 1"
        ),
        {"owner": owner_id},
    ).first()
    if row is None:
        return (
            _DEFAULT_EMBEDDING_MODEL,
            _DEFAULT_INDEX_VERSION,
            _DEFAULT_CHUNK_SIZE,
            _DEFAULT_CHUNK_OVERLAP,
        )
    return (
        row[0] or _DEFAULT_EMBEDDING_MODEL,
        row[1] or _DEFAULT_INDEX_VERSION,
        int(row[2] or _DEFAULT_CHUNK_SIZE),
        int(row[3] or _DEFAULT_CHUNK_OVERLAP),
    )


def _backfill_personal_bases(bind: sa.Connection) -> None:
    now = datetime.now(UTC).isoformat(sep=" ")
    users = bind.execute(
        sa.text("SELECT id, username, display_name, tenant_id FROM users ORDER BY id")
    ).all()
    for user_id, username, display_name, tenant_id in users:
        personal = bind.execute(
            sa.text(
                "SELECT id FROM knowledge_bases "
                "WHERE owner_id = :owner AND is_personal = 1 LIMIT 1"
            ),
            {"owner": user_id},
        ).first()
        if personal is None:
            embedding_model, index_version, chunk_size, chunk_overlap = (
                _latest_base_settings(bind, user_id)
            )
            name = _unique_name(
                bind,
                user_id,
                _personal_base_name(display_name, username, user_id),
            )
            base_id = str(uuid.uuid4())
            bind.execute(
                sa.text(
                    "INSERT INTO knowledge_bases ("
                    "id, name, description, owner_id, tenant_id, department_id, "
                    "access_scope, status, embedding_model, index_version, chunk_size, "
                    "chunk_overlap, is_personal, created_at, updated_at"
                    ") VALUES ("
                    ":id, :name, :description, :owner, :tenant, NULL, 'private', "
                    "'active', :model, :version, :chunk_size, :chunk_overlap, 1, "
                    ":created_at, :updated_at)"
                ),
                {
                    "id": base_id,
                    "name": name,
                    "description": "个人知识库",
                    "owner": user_id,
                    "tenant": tenant_id or "default",
                    "model": embedding_model,
                    "version": index_version,
                    "chunk_size": chunk_size,
                    "chunk_overlap": chunk_overlap,
                    "created_at": now,
                    "updated_at": now,
                },
            )
        else:
            base_id = personal[0]

        # Every document belongs to the personal base of its original owner.
        moved = bind.execute(
            sa.text(
                "SELECT id FROM documents WHERE owner_id = :owner "
                "AND knowledge_base_id != :base"
            ),
            {"owner": user_id, "base": base_id},
        ).all()
        if moved:
            document_ids = [row[0] for row in moved]
            bind.execute(
                sa.text(
                    "UPDATE documents SET knowledge_base_id = :base, "
                    "access_scope = 'private', source = 'migration' "
                    "WHERE owner_id = :owner"
                ),
                {"base": base_id, "owner": user_id},
            )
            for document_id in document_ids:
                bind.execute(
                    sa.text(
                        "UPDATE document_chunks SET knowledge_base_id = :base "
                        "WHERE document_id = :document"
                    ),
                    {"base": base_id, "document": document_id},
                )
        else:
            bind.execute(
                sa.text(
                    "UPDATE documents SET access_scope = 'private' "
                    "WHERE owner_id = :owner AND access_scope != 'private'"
                ),
                {"owner": user_id},
            )

        # Retire legacy shared/department bases; keep rows, files and chunks.
        bind.execute(
            sa.text(
                "UPDATE knowledge_bases SET status = 'disabled', "
                "access_scope = 'private', department_id = NULL "
                "WHERE owner_id = :owner AND is_personal = 0"
            ),
            {"owner": user_id},
        )


def upgrade() -> None:
    bind = op.get_bind()

    with op.batch_alter_table("knowledge_bases", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "is_personal",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch_op.create_index(
            "ix_knowledge_bases_owner_name", ["owner_id", "name"], unique=False
        )
    op.drop_index("ix_knowledge_bases_name", table_name="knowledge_bases")
    op.create_index(
        "ix_knowledge_bases_name", "knowledge_bases", ["name"], unique=False
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_bases_personal_owner "
        "ON knowledge_bases (owner_id) WHERE is_personal = 1"
    )

    with op.batch_alter_table("documents", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "parsed_storage_key",
                sa.String(length=500),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "parser_version",
                sa.String(length=64),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "source",
                sa.String(length=32),
                nullable=False,
                server_default="upload",
            )
        )

    with op.batch_alter_table("document_versions", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "kind",
                sa.String(length=16),
                nullable=False,
                server_default="original",
            )
        )
        batch_op.add_column(
            sa.Column(
                "status",
                sa.String(length=16),
                nullable=False,
                server_default="ready",
            )
        )

    op.create_table(
        "user_knowledge_settings",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column(
            "auto_ingest_attachments",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "auto_ingest_scope",
            sa.String(length=16),
            nullable=False,
            server_default="personal",
        ),
        sa.Column(
            "search_top_k", sa.Integer(), nullable=False, server_default="5"
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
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
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_user_knowledge_settings_user_id",
        "user_knowledge_settings",
        ["user_id"],
        unique=True,
    )

    _backfill_personal_bases(bind)


def downgrade() -> None:
    op.drop_index(
        "ix_user_knowledge_settings_user_id", table_name="user_knowledge_settings"
    )
    op.drop_table("user_knowledge_settings")

    op.execute("DROP INDEX IF EXISTS uq_knowledge_bases_personal_owner")

    with op.batch_alter_table("document_versions", schema=None) as batch_op:
        batch_op.drop_column("status")
        batch_op.drop_column("kind")

    with op.batch_alter_table("documents", schema=None) as batch_op:
        batch_op.drop_column("source")
        batch_op.drop_column("parser_version")
        batch_op.drop_column("parsed_storage_key")

    with op.batch_alter_table("knowledge_bases", schema=None) as batch_op:
        batch_op.drop_index("ix_knowledge_bases_owner_name")
        batch_op.drop_column("is_personal")
