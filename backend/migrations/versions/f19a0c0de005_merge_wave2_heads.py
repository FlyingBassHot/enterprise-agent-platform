"""merge wave2 heads

Revision ID: f19a0c0de005
Revises: b8c9d0e1f2a3, c14a0c0de004
Create Date: 2026-12-05 13:00:00.000000

"""

from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = "f19a0c0de005"
down_revision: Union[str, Sequence[str], None] = (
    "b8c9d0e1f2a3",
    "c14a0c0de004",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Merge the conversation-branch and wave1 migration branches."""


def downgrade() -> None:
    """Unmerge the conversation-branch and wave1 migration branches."""
