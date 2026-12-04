from __future__ import annotations

from sqlalchemy import Float, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base, TimestampMixin, UUIDMixin


class UserMemory(UUIDMixin, TimestampMixin, Base):
    """Durable, automatically extracted user facts/preferences.

    There is intentionally no user-facing CRUD: memory is internal context.
    """

    __tablename__ = "user_memories"
    __table_args__ = (
        UniqueConstraint("user_id", "fingerprint", name="uq_user_memory_fingerprint"),
    )

    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), default="fact", nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.6, nullable=False)
