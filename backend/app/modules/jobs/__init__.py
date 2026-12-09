"""Durable SQLite-backed background jobs.

The database is the queue: every state transition is a short transaction and
handlers run outside the claiming transaction.  See ``handlers`` for the
handler contract and ``service`` for the state machine.
"""

from __future__ import annotations

from app.modules.jobs.constants import (
    ACTIVE_JOB_STATUSES,
    JOB_STATUSES,
    KNOWN_JOB_TYPES,
    TERMINAL_JOB_STATUSES,
)
from app.modules.jobs.handlers import (
    JobCancelled,
    JobContext,
    JobError,
    JobHandler,
    JobHandlerConfigurationError,
    get_job_handler,
    register_job_handler,
    registered_job_types,
)
from app.modules.jobs.models import Job
from app.modules.jobs.service import JobService

__all__ = [
    "ACTIVE_JOB_STATUSES",
    "JOB_STATUSES",
    "KNOWN_JOB_TYPES",
    "TERMINAL_JOB_STATUSES",
    "Job",
    "JobCancelled",
    "JobContext",
    "JobError",
    "JobHandler",
    "JobHandlerConfigurationError",
    "JobService",
    "get_job_handler",
    "register_job_handler",
    "registered_job_types",
]
