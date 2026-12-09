"""Explicit built-in handler registry for the durable job worker.

Every built-in job type is registered here at startup.  Registering the same
type twice with a different function raises
:class:`JobHandlerConfigurationError`; a missing type or a broken registrar is
fatal in strict mode (``start_jobs`` always uses strict mode).

=====================  ==============================================
job type               registrar module
=====================  ==============================================
document_parse         app.modules.knowledge.document_jobs
image_parse            app.modules.knowledge.document_jobs
document_index         app.modules.knowledge.document_jobs
index_delete           app.modules.knowledge.document_jobs
storage_cleanup        app.modules.knowledge.document_jobs
memory_index           app.modules.memory.jobs
memory_consolidate     app.modules.memory.jobs
memory_relation_retry  app.modules.memory.jobs
memory_extract         app.modules.runtime.memory_jobs
index_rebuild          app.modules.retrieval.jobs
storage_migrate        app.modules.knowledge.storage_migration
conversation_title     optional (execution keeps its inline title task)
=====================  ==============================================

Extra handler modules can be added with ``APP_JOBS_HANDLER_MODULES`` (comma
separated); a module either registers on import or exposes
``register_job_handlers()``.  Missing/broken configured modules are hard
errors.  Required types must all be present; otherwise startup fails.
"""

from __future__ import annotations

import importlib
import importlib.util

from app.core.logging import get_logger
from app.modules.jobs.handlers import (
    JobHandlerConfigurationError,
    register_job_handler,
    registered_job_types,
)
from app.modules.jobs.settings import get_job_settings

logger = get_logger(__name__)

BUILTIN_HANDLER_OWNERS: dict[str, str] = {
    "document_parse": "app.modules.knowledge.document_jobs",
    "image_parse": "app.modules.knowledge.document_jobs",
    "document_index": "app.modules.knowledge.document_jobs",
    "storage_cleanup": "app.modules.knowledge.document_jobs",
    "index_delete": "app.modules.knowledge.document_jobs",
    "memory_extract": "app.modules.runtime.memory_jobs",
    "memory_index": "app.modules.memory.jobs",
    "memory_consolidate": "app.modules.memory.jobs",
    "memory_relation_retry": "app.modules.memory.jobs",
    "index_rebuild": "app.modules.retrieval.jobs",
    "storage_migrate": "app.modules.knowledge.storage_migration",
    "conversation_title": "execution integration (optional)",
}

REQUIRED_JOB_TYPES: frozenset[str] = frozenset(BUILTIN_HANDLER_OWNERS) - {
    # Optional: execution may keep its inline title task.
    "conversation_title",
}


def _register_documents() -> None:
    from app.modules.knowledge.document_jobs import register_document_job_handlers

    register_document_job_handlers()


def _register_memory() -> None:
    from app.modules.memory.jobs import register_memory_job_handlers
    from app.modules.runtime.memory_jobs import (
        MEMORY_EXTRACT_JOB,
        handle_conversation_memory_extract,
    )

    register_memory_job_handlers()
    # The runtime module registers on import; register explicitly as well so a
    # second startup (or a cleared registry in tests) restores the handler.
    register_job_handler(MEMORY_EXTRACT_JOB, handle_conversation_memory_extract)


def _register_storage_migration() -> None:
    from app.modules.knowledge.storage_migration import register_storage_migrate_handler

    register_storage_migrate_handler()


def _register_retrieval() -> None:
    from app.modules.retrieval.jobs import register_job_handlers

    register_job_handlers()


BUILTIN_REGISTRARS = (
    ("app.modules.knowledge.document_jobs", _register_documents),
    ("app.modules.memory.jobs", _register_memory),
    ("app.modules.knowledge.storage_migration", _register_storage_migration),
    ("app.modules.retrieval.jobs", _register_retrieval),
)


def missing_handlers() -> dict[str, str]:
    """Missing required built-in types mapped to their registrar module."""

    present = registered_job_types()
    return {
        job_type: owner
        for job_type, owner in BUILTIN_HANDLER_OWNERS.items()
        if job_type in REQUIRED_JOB_TYPES and job_type not in present
    }


def _load_extra_modules() -> None:
    for module_name in get_job_settings().handler_modules:
        try:
            spec = importlib.util.find_spec(module_name)
        except (ImportError, AttributeError, ValueError):
            spec = None
        if spec is None:
            raise JobHandlerConfigurationError(
                f"APP_JOBS_HANDLER_MODULES names a missing module: {module_name}"
            )
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001 - any import failure is fatal here
            raise JobHandlerConfigurationError(
                f"job handler module {module_name} failed to import: {exc}"
            ) from exc
        registrar = getattr(module, "register_job_handlers", None)
        if callable(registrar):
            try:
                registrar()
            except Exception as exc:  # noqa: BLE001
                raise JobHandlerConfigurationError(
                    f"job handler module {module_name}.register_job_handlers failed: {exc}"
                ) from exc


def register_default_job_handlers(strict: bool | None = None) -> frozenset[str]:
    """Register every built-in handler, then verify the required type set."""

    settings = get_job_settings()
    enforce = settings.strict_handlers if strict is None else strict

    for name, registrar in BUILTIN_REGISTRARS:
        try:
            registrar()
        except Exception as exc:  # noqa: BLE001
            raise JobHandlerConfigurationError(
                f"built-in job handler registrar {name} failed: {exc}"
            ) from exc
    _load_extra_modules()

    missing = missing_handlers()
    if missing:
        detail = ", ".join(
            f"{job_type} ({owner})" for job_type, owner in sorted(missing.items())
        )
        message = f"durable job handlers are missing: {detail}"
        if enforce:
            raise JobHandlerConfigurationError(message)
        logger.error(
            message,
            extra={"event": "job_handlers_missing", "missing": sorted(missing)},
        )
    else:
        logger.info(
            "durable job handlers registered",
            extra={
                "event": "job_handlers_registered",
                "types": sorted(registered_job_types()),
            },
        )
    return registered_job_types()


__all__ = [
    "BUILTIN_HANDLER_OWNERS",
    "BUILTIN_REGISTRARS",
    "REQUIRED_JOB_TYPES",
    "missing_handlers",
    "register_default_job_handlers",
]
