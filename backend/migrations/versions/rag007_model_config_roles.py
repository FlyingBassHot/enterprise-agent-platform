"""model config categories (chat/vision/embedding/memory/reranker)

Revision ID: rag007
Revises: a1b2c3d4e5f7
Create Date: 2026-12-10

Additive only: each model config declares which model categories it may serve.
RAG role bindings and the user model selector only offer configs that declared
the matching category. Existing rows are backfilled so nothing that worked
before becomes unusable:

* every config keeps ``chat`` (they were all user-selectable before);
* ``vision`` when the config declared image input or was bound to that role;
* ``embedding`` when it declared embedding dimensions or was bound;
* ``memory`` when it was bound;
* ``reranker`` when it was bound or declared rerank settings.

Downgrade drops only the new column.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "rag007"
down_revision: str | Sequence[str] | None = "a1b2c3d4e5f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "model_configs"
RAG_ROLES_TABLE = "rag_model_roles"

model_configs = sa.table(
    TABLE,
    sa.column("id", sa.String),
    sa.column("capabilities", sa.JSON),
    sa.column("extra", sa.JSON),
    sa.column("roles", sa.JSON),
)


def _positive_dimensions(*sources: dict) -> bool:
    for source in sources:
        try:
            if int(source.get("embedding_dimensions") or 0) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def upgrade() -> None:
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(
            sa.Column(
                "roles",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )

    bind = op.get_bind()
    bindings: dict[str, set[str]] = {}
    if sa.inspect(bind).has_table(RAG_ROLES_TABLE):
        rows = bind.execute(
            sa.text(
                f"SELECT role, config_id FROM {RAG_ROLES_TABLE} "
                "WHERE config_id IS NOT NULL"
            )
        )
        for role, config_id in rows:
            bindings.setdefault(config_id, set()).add(role)

    rows = bind.execute(
        sa.select(
            model_configs.c.id,
            model_configs.c.capabilities,
            model_configs.c.extra,
        )
    ).mappings()
    for row in rows:
        capabilities = row["capabilities"] or {}
        extra = row["extra"] or {}
        bound = bindings.get(row["id"], set())

        roles = ["chat"]
        if capabilities.get("supports_vision") or "vision" in bound:
            roles.append("vision")
        if _positive_dimensions(capabilities, extra) or "embedding" in bound:
            roles.append("embedding")
        if "memory" in bound:
            roles.append("memory")
        if (
            "reranker" in bound
            or extra.get("rerank_style")
            or extra.get("rerank_endpoint")
        ):
            roles.append("reranker")

        bind.execute(
            sa.update(model_configs)
            .where(model_configs.c.id == row["id"])
            .values(roles=roles)
        )


def downgrade() -> None:
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("roles")
