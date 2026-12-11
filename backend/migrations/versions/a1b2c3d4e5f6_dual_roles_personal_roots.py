"""dual roles and personal workspace roots

Revision ID: a1b2c3d4e5f7
Revises: rag006
Create Date: 2026-12-09

Collapse the role model to ``admin``/``user`` and give every existing user a
personal file root. ``a1b2c3d4e5f6`` is already taken by the skill repository
revision, so this migration uses ``a1b2c3d4e5f7`` while keeping the requested
filename.

Role normalization is intentionally one-way: the downgrade cannot reconstruct
which legacy role (developer/viewer/operator/approver) a user held, and
existing personal roots are left in place when the ``kind`` column is dropped.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1b2c3d4e5f7"
down_revision: str | Sequence[str] | None = "rag006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FILE_ROOTS = "file_roots"


def upgrade() -> None:
    op.add_column(
        FILE_ROOTS,
        sa.Column(
            "kind",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'shared'"),
        ),
    )

    # Superusers and members of the legacy admin role remain administrators;
    # every other account becomes a regular user.
    op.execute(
        sa.text(
            "UPDATE users SET role = 'admin' "
            "WHERE is_superuser OR id IN ("
            "SELECT user_roles.user_id FROM user_roles "
            "JOIN roles ON roles.id = user_roles.role_id "
            "WHERE roles.name = 'admin')"
        )
    )
    op.execute(sa.text("UPDATE users SET role = 'user' WHERE role <> 'admin'"))

    op.execute(
        sa.text(
            "INSERT INTO file_roots "
            "(id, name, description, owner_id, storage_path, kind, created_at, updated_at) "
            "SELECT lower(hex(randomblob(16))), "
            "'个人工作区-' || users.username, '', users.id, "
            "'users/' || users.id || '/data', 'personal', "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP "
            "FROM users "
            "WHERE NOT EXISTS ("
            "SELECT 1 FROM file_roots "
            "WHERE file_roots.storage_path = 'users/' || users.id || '/data')"
        )
    )


def downgrade() -> None:
    # Role normalization is irreversible; see the module docstring.
    with op.batch_alter_table(FILE_ROOTS, schema=None) as batch_op:
        batch_op.drop_column("kind")
