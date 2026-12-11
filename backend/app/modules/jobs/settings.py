"""Runtime settings for the durable job worker.

Kept local to the jobs module so the worker can be enabled, tuned or tested
without changing the shared ``app.core.config`` surface.  All keys use the
``APP_JOBS_`` prefix and fall back to conservative single-process defaults.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from functools import lru_cache

from app.core.logging import get_logger

logger = get_logger(__name__)


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("ignoring invalid integer setting", extra={"event": "config", "name": name})
        return default


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("ignoring invalid float setting", extra={"event": "config", "name": name})
        return default


def _csv(name: str) -> tuple[str, ...]:
    raw = os.environ.get(name, "")
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _type_limits(name: str) -> dict[str, int]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("ignoring invalid JSON setting", extra={"event": "config", "name": name})
        return {}
    if not isinstance(parsed, dict):
        return {}
    limits: dict[str, int] = {}
    for key, value in parsed.items():
        try:
            limit = int(value)
        except (TypeError, ValueError):
            continue
        if limit > 0:
            limits[str(key)] = limit
    return limits


@dataclass(frozen=True, slots=True)
class JobRuntimeSettings:
    enabled: bool = True
    # Seconds the loop may sleep when no job wakes it.
    poll_interval_seconds: float = 0.5
    # Process-wide and per-user handler concurrency.  The worker never claims
    # beyond these, so limits also apply across several claimed jobs.
    global_max_concurrency: int = 4
    user_max_concurrency: int = 1
    # Optional per-job-type caps, e.g. {"document_parse": 2}.
    type_max_concurrency: dict[str, int] = field(default_factory=dict)
    # Shared cap per model/role resource across job types.  0 disables it.
    model_max_concurrency: int = 2
    # A claim is valid for lease_seconds; the worker renews it every
    # heartbeat_seconds while the handler runs.
    lease_seconds: float = 60.0
    heartbeat_seconds: float = 15.0
    max_attempts: int = 3
    backoff_base_seconds: float = 5.0
    backoff_max_seconds: float = 300.0
    # How many jobs one loop tick may claim.
    batch_size: int = 8
    # Expired-lease recovery cadence.  Recovery also runs at worker start.
    recovery_interval_seconds: float = 30.0
    # Import these modules on startup; their decorators register handlers.
    handler_modules: tuple[str, ...] = ()
    # Integration gate: refuse to start when a built-in job type has no
    # handler or a built-in registrar fails.  Startup always enforces this.
    strict_handlers: bool = True
    shutdown_timeout_seconds: float = 5.0

    @classmethod
    def from_env(cls) -> JobRuntimeSettings:
        return cls(
            enabled=_bool("APP_JOBS_ENABLED", True),
            poll_interval_seconds=_float("APP_JOBS_POLL_INTERVAL_SECONDS", 0.5),
            global_max_concurrency=_int("APP_JOBS_GLOBAL_MAX_CONCURRENCY", 4),
            user_max_concurrency=_int("APP_JOBS_USER_MAX_CONCURRENCY", 1),
            type_max_concurrency=_type_limits("APP_JOBS_TYPE_MAX_CONCURRENCY"),
            model_max_concurrency=_int("APP_JOBS_MODEL_MAX_CONCURRENCY", 2),
            lease_seconds=_float("APP_JOBS_LEASE_SECONDS", 60.0),
            heartbeat_seconds=_float("APP_JOBS_HEARTBEAT_SECONDS", 15.0),
            max_attempts=_int("APP_JOBS_MAX_ATTEMPTS", 3),
            backoff_base_seconds=_float("APP_JOBS_BACKOFF_BASE_SECONDS", 5.0),
            backoff_max_seconds=_float("APP_JOBS_BACKOFF_MAX_SECONDS", 300.0),
            batch_size=_int("APP_JOBS_BATCH_SIZE", 8),
            recovery_interval_seconds=_float("APP_JOBS_RECOVERY_INTERVAL_SECONDS", 30.0),
            handler_modules=_csv("APP_JOBS_HANDLER_MODULES"),
            strict_handlers=_bool("APP_JOBS_STRICT_HANDLERS", True),
            shutdown_timeout_seconds=_float("APP_JOBS_SHUTDOWN_TIMEOUT_SECONDS", 5.0),
        ).validated()

    def validated(self) -> JobRuntimeSettings:
        """Clamp nonsensical values instead of failing application startup."""

        lease = max(1.0, float(self.lease_seconds))
        heartbeat = max(0.05, float(self.heartbeat_seconds))
        if heartbeat >= lease:
            heartbeat = max(0.05, lease / 3)
        return JobRuntimeSettings(
            enabled=bool(self.enabled),
            poll_interval_seconds=max(0.02, float(self.poll_interval_seconds)),
            global_max_concurrency=max(1, int(self.global_max_concurrency)),
            user_max_concurrency=max(1, int(self.user_max_concurrency)),
            type_max_concurrency={
                str(key): max(1, int(value)) for key, value in self.type_max_concurrency.items()
            },
            model_max_concurrency=max(0, int(self.model_max_concurrency)),
            lease_seconds=lease,
            heartbeat_seconds=heartbeat,
            max_attempts=max(1, int(self.max_attempts)),
            backoff_base_seconds=max(0.0, float(self.backoff_base_seconds)),
            backoff_max_seconds=max(0.0, float(self.backoff_max_seconds)),
            batch_size=max(1, int(self.batch_size)),
            recovery_interval_seconds=max(0.0, float(self.recovery_interval_seconds)),
            handler_modules=tuple(self.handler_modules),
            strict_handlers=bool(self.strict_handlers),
            shutdown_timeout_seconds=max(0.1, float(self.shutdown_timeout_seconds)),
        )


@lru_cache
def get_job_settings() -> JobRuntimeSettings:
    return JobRuntimeSettings.from_env()
