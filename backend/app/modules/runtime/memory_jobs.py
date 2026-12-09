"""Durable post-completion memory extraction.

The execution service commits the completed answer and this job row in one
transaction (transactional outbox).  The generic job worker then owns retries,
leases and restart recovery; a crash between typing an answer and enqueuing the
job can therefore not silently lose the extraction.

Temporary chat attachments are private by default: attachment markers never
enter the extraction transcript, and the assistant answer is excluded unless
the execution explicitly opted into remembering attachments.  This prevents an
attachment the user chose not to save from being summarised into long-term
memory through the assistant's reply.
"""

from __future__ import annotations

import re
from typing import Any

from app.core.contracts import UserContext
from app.core.enums import ExecutionStatus
from app.core.logging import get_logger
from app.modules.execution.models import AgentExecution
from app.modules.jobs import JobContext, register_job_handler
from app.modules.memory.service import MemoryService
from app.modules.model.service import ModelService
from app.modules.permission.service import PermissionService
from app.modules.workspace.service import WorkspaceService

logger = get_logger(__name__)

MEMORY_EXTRACT_JOB = "memory_extract"
CONVERSATION_EXTRACT_KIND = "conversation_extract"
MEMORY_ATTACHMENT_OPT_IN_KEYS = (
    "remember_attachments",
    "memory_include_attachments",
)
_ATTACHMENT_LINE = re.compile(r"^\s*\[附件\].*artifact_id=.*$", re.MULTILINE)


def metadata_opts_into_attachment_memory(metadata: Any) -> bool:
    if not isinstance(metadata, dict):
        return False
    return any(metadata.get(key) is True for key in MEMORY_ATTACHMENT_OPT_IN_KEYS)


def attachments_are_temporary(input_payload: Any) -> bool:
    """True when this execution has attachments and no single-run opt-in."""

    payload = input_payload if isinstance(input_payload, dict) else {}
    if not payload.get("attachments"):
        return False
    return not metadata_opts_into_attachment_memory(payload.get("metadata"))


def strip_attachment_markers(text: str) -> str:
    """Remove filenames/artifact ids appended by ``render_user_text``."""

    cleaned = _ATTACHMENT_LINE.sub("", str(text or ""))
    return "\n".join(line for line in cleaned.splitlines() if line.strip()).strip()


def memory_extract_texts(
    execution: AgentExecution,
    *,
    attachments_temporary: bool,
) -> tuple[str, str]:
    """Return ``(user_text, assistant_text)`` safe for memory extraction."""

    user_text = strip_attachment_markers(execution.input_text or "")
    assistant_text = strip_attachment_markers(execution.output_text or "")
    if attachments_temporary:
        # The answer may quote the temporary attachment; only the user's own
        # (marker-stripped) text is eligible for automatic memory.
        assistant_text = ""
    return user_text, assistant_text


async def handle_conversation_memory_extract(ctx: JobContext) -> dict[str, Any]:
    payload = dict(ctx.payload or {})
    if payload.get("kind") != CONVERSATION_EXTRACT_KIND:
        # ``memory_extract`` is also reserved by the memory lifecycle for
        # deferred semantic writes; those payloads are not conversation jobs.
        return {"status": "skipped", "reason": "not_a_conversation_extract_job"}
    execution_id = str(payload.get("execution_id") or ctx.resource_id or "")
    conversation_id = str(payload.get("conversation_id") or "")
    if not execution_id or not conversation_id:
        return {"status": "failed", "error": "execution_id and conversation_id required"}

    factory = ctx.session_factory
    async with factory() as db:
        execution = await db.get(AgentExecution, execution_id)
        if execution is None or execution.user_id != ctx.user_id:
            return {"status": "stale", "reason": "execution_not_found"}
        if execution.status != ExecutionStatus.COMPLETED.value:
            return {"status": "stale", "reason": f"status={execution.status}"}
        if execution.conversation_id != conversation_id:
            return {"status": "stale", "reason": "conversation_changed"}
        try:
            actor: UserContext = await PermissionService(db).load_context(ctx.user_id)
        except Exception:  # noqa: BLE001 - a deleted user cannot receive memory
            return {"status": "skipped", "reason": "user_missing"}
        workspace_id: str | None = None
        try:
            workspace = await WorkspaceService(db).resolve_execution_workspace(
                actor, execution_id
            )
            workspace_id = workspace.workspace_id
        except Exception:  # noqa: BLE001 - revoked grant degrades to unscoped
            logger.info(
                "memory workspace unavailable during extraction",
                extra={"execution_id": execution_id},
            )
        attachments_temporary = bool(payload.get("attachments_temporary"))
        user_text, assistant_text = memory_extract_texts(
            execution, attachments_temporary=attachments_temporary
        )
        agent_id = execution.agent_id or None
        model_config_id = payload.get("model_config_id") or None
        source_message_ids = [
            str(item)
            for item in (payload.get("source_message_ids") or [])
            if str(item)
        ]
        observed_at = execution.finished_at

    if not assistant_text.strip() and not user_text.strip():
        return {"status": "skipped", "reason": "empty_transcript"}

    # The model gateway needs a live session; the extraction itself opens its
    # own short-lived sessions, so no write transaction waits on the model.
    async with factory() as model_db:
        gateway = ModelService(model_db)
        stored = await MemoryService(factory).extract_and_store(
            user_id=ctx.user_id,
            agent_id=agent_id,
            conversation_id=conversation_id,
            user_text=user_text,
            assistant_text=assistant_text,
            model_gateway=gateway,
            model_config_id=model_config_id,
            workspace_id=workspace_id,
            workspace_authorized=workspace_id is not None,
            source_message_ids=source_message_ids or None,
            source_verified=bool(payload.get("source_verified", True)),
            observed_at=observed_at,
        )
    logger.info(
        "conversation memory extraction completed",
        extra={"execution_id": execution_id, "stored": stored},
    )
    return {"status": "succeeded", "stored": stored}


register_job_handler(MEMORY_EXTRACT_JOB, handle_conversation_memory_extract)


__all__ = [
    "CONVERSATION_EXTRACT_KIND",
    "MEMORY_ATTACHMENT_OPT_IN_KEYS",
    "MEMORY_EXTRACT_JOB",
    "attachments_are_temporary",
    "handle_conversation_memory_extract",
    "memory_extract_texts",
    "metadata_opts_into_attachment_memory",
    "strip_attachment_markers",
]
