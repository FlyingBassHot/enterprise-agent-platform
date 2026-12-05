"""merge wave1 heads

Revision ID: c14a0c0de004
Revises: b11a0c0de001, b11b0c0de002, b13b0c0de003, e9f0a1b2c3d4
Create Date: 2026-12-05 12:00:00.000000

"""
from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = "c14a0c0de004"
down_revision: Union[str, Sequence[str], None] = (
    "b11a0c0de001",
    "b11b0c0de002",
    "b13b0c0de003",
    "e9f0a1b2c3d4",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Merge the wave1 migration branches; no schema changes."""


def downgrade() -> None:
    """Merge the wave1 migration branches; no schema changes."""
