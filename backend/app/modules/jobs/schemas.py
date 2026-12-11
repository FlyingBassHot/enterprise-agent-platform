from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    job_type: str
    resource_id: str | None
    status: str
    payload: dict[str, Any]
    result: dict[str, Any]
    priority: int
    attempts: int
    max_attempts: int
    idempotency_key: str | None
    available_at: datetime
    lease_until: datetime | None
    worker_id: str | None
    error_code: str
    error_message: str
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class JobStatsOut(BaseModel):
    total: int
    by_status: dict[str, int]
    by_type: dict[str, int]
