from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class MemoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    content: str
    confidence: float
    conversation_id: str | None
    updated_at: datetime


__all__ = ["MemoryOut"]
