from __future__ import annotations

import re

from app.core.exceptions import ValidationError

# State machine:
# pending -> running -> succeeded
#                    -> retry_waiting -> running ...
#                    -> failed
# pending/retry_waiting/running -> cancelled
JOB_STATUSES: tuple[str, ...] = (
    "pending",
    "running",
    "retry_waiting",
    "succeeded",
    "failed",
    "cancelled",
)
WAITING_JOB_STATUSES: tuple[str, ...] = ("pending", "retry_waiting")
ACTIVE_JOB_STATUSES: frozenset[str] = frozenset(WAITING_JOB_STATUSES) | {"running"}
TERMINAL_JOB_STATUSES: frozenset[str] = frozenset({"succeeded", "failed", "cancelled"})

# Documented job types from the target architecture.  The queue accepts other
# snake_case names so handler modules can register their own types without a
# code change in this module.
KNOWN_JOB_TYPES: tuple[str, ...] = (
    "document_parse",
    "image_parse",
    "document_index",
    "memory_extract",
    "memory_index",
    "memory_consolidate",
    "memory_relation_retry",
    "index_rebuild",
    "index_delete",
    "storage_migrate",
    "storage_cleanup",
    "conversation_title",
)

_JOB_TYPE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")


def validate_job_type(value: str) -> str:
    if not isinstance(value, str) or not _JOB_TYPE.match(value):
        raise ValidationError(
            "job_type must be snake_case, 2-48 characters, starting with a letter"
        )
    return value


def validate_status(value: str) -> str:
    if value not in JOB_STATUSES:
        raise ValidationError(f"Unknown job status: {value}")
    return value
