from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    Query,
    UploadFile,
)
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_user, require_permission
from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.enums import TERMINAL_EXECUTION_STATUSES, ExecutionStatus
from app.infrastructure.database.session import get_db
from app.modules.execution.artifacts import ArtifactService, resolve_format
from app.modules.execution.events import (
    TERMINAL_EVENT_TYPES,
    format_sse,
    replay_events,
)
from app.modules.execution.metrics import AgentMetricsService
from app.modules.execution.models import AgentExecution
from app.modules.execution.scheduler import get_scheduler
from app.modules.execution.schemas import (
    AgentMetricsOut,
    ApprovalDecision,
    ApprovalOut,
    ArtifactIngestRequest,
    ArtifactOut,
    ArtifactVersionCreate,
    CompactionEntryOut,
    ConversationCreate,
    ConversationOut,
    ExecutionCreate,
    ExecutionDetailOut,
    ExecutionEventOut,
    ExecutionOut,
    ExecutionQueueOut,
    MessageOut,
    ResumeExecutionRequest,
    TaskDetailOut,
    TaskOut,
)
from app.modules.execution.service import ExecutionService
from app.modules.execution.tasks import TaskService
from app.modules.tool.schemas import ToolExecutionOut

router = APIRouter(tags=["executions"])


def get_execution_service(db: AsyncSession = Depends(get_db)) -> ExecutionService:
    return ExecutionService(db)


def get_artifact_service(db: AsyncSession = Depends(get_db)) -> ArtifactService:
    return ArtifactService(db)


# ---------------------------------------------------------------------------
# Agent load / performance
# ---------------------------------------------------------------------------


@router.get("/agents/{agent_id}/metrics", response_model=AgentMetricsOut | None)
async def get_agent_metrics(
    agent_id: str,
    actor: UserContext = Depends(require_permission("executions:read")),
    db: AsyncSession = Depends(get_db),
):
    return await AgentMetricsService(db).for_agent(agent_id, actor)


# ---------------------------------------------------------------------------
# Executions
# ---------------------------------------------------------------------------


@router.post("/executions", response_model=ExecutionOut, status_code=201)
async def create_execution(
    payload: ExecutionCreate,
    actor: UserContext = Depends(require_permission("executions:write")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.create_execution(actor, payload)


@router.get("/executions", response_model=list[ExecutionOut])
async def list_executions(
    agent_id: str | None = None,
    status: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    actor: UserContext = Depends(require_permission("executions:read")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.list_executions(
        actor, agent_id=agent_id, status=status, limit=limit, offset=offset
    )


@router.get("/executions/{execution_id}", response_model=ExecutionDetailOut)
async def get_execution(
    execution_id: str,
    actor: UserContext = Depends(require_permission("executions:read")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.get_execution(actor, execution_id)


@router.get("/executions/{execution_id}/events", response_model=list[ExecutionEventOut])
async def list_execution_events(
    execution_id: str,
    after_seq: int = Query(0, ge=0),
    limit: int = Query(500, ge=1, le=2000),
    actor: UserContext = Depends(require_permission("executions:read")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.list_events(actor, execution_id, after_seq=after_seq, limit=limit)


@router.get(
    "/executions/{execution_id}/compactions",
    response_model=list[CompactionEntryOut],
)
async def list_execution_compactions(
    execution_id: str,
    actor: UserContext = Depends(require_permission("executions:read")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.list_compactions(actor, execution_id)


@router.get("/executions/{execution_id}/queue", response_model=ExecutionQueueOut)
async def get_execution_queue(
    execution_id: str,
    actor: UserContext = Depends(require_permission("executions:read")),
    service: ExecutionService = Depends(get_execution_service),
):
    execution = await service.get_execution(actor, execution_id)
    position = get_scheduler().queue_position(execution_id)
    return ExecutionQueueOut(
        status=(
            ExecutionStatus.QUEUED.value if position is not None else execution.status
        ),
        position=position,
    )


@router.get(
    "/executions/{execution_id}/tool-calls", response_model=list[ToolExecutionOut]
)
async def list_execution_tool_calls(
    execution_id: str,
    actor: UserContext = Depends(require_permission("executions:read")),
    service: ExecutionService = Depends(get_execution_service),
):
    await service.get_execution(actor, execution_id)
    from app.modules.tool.service import ToolService

    return await ToolService(service.db).list_execution_records(execution_id)


@router.get("/executions/{execution_id}/stream")
async def stream_execution(
    execution_id: str,
    after: int = Query(0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    actor: UserContext = Depends(get_current_user),
    service: ExecutionService = Depends(get_execution_service),
):
    await service.get_execution(actor, execution_id)
    after_seq = after
    if last_event_id:
        try:
            after_seq = max(after_seq, int(last_event_id))
        except ValueError:
            pass
    broker = service.broker
    session_factory = service.session_factory
    keepalive = max(1, int(get_settings().sse_keepalive_seconds))
    terminal_statuses = {status.value for status in TERMINAL_EXECUTION_STATUSES}

    async def generator() -> AsyncIterator[str]:
        queue = broker.subscribe(execution_id)
        loop = asyncio.get_running_loop()
        last = after_seq

        async def replay_persisted() -> AsyncIterator[dict[str, Any]]:
            """Yield the authoritative persisted log after ``last``.

            The broker drops events for a full subscriber queue and event
            emission commits to the DB before publishing, so the persisted log
            is the source of truth for gaps and terminal events.
            """

            nonlocal last
            while True:
                batch = await replay_events(
                    session_factory, execution_id, after_seq=last, limit=2000
                )
                if not batch:
                    return
                for event in batch:
                    seq = int(event["seq"])
                    if seq <= last:
                        continue
                    last = seq
                    yield event
                if len(batch) < 2000:
                    return

        async def is_finished() -> bool:
            async with session_factory() as db:
                row = await db.get(AgentExecution, execution_id)
                return row is not None and row.status in terminal_statuses

        async def stream_live(deadline: float | None) -> AsyncIterator[str]:
            """Consume live events until a terminal event or the deadline.

            ``deadline`` is a grace window used when the execution status is
            already terminal but its terminal event has not been persisted yet.
            """

            nonlocal last
            while True:
                if deadline is not None:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        return
                else:
                    remaining = keepalive
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=remaining)
                except TimeoutError:
                    # Reconcile with the log so a dropped event (including the
                    # terminal event) is replayed instead of lost forever.
                    async for missing in replay_persisted():
                        yield format_sse(missing)
                        if missing["type"] in TERMINAL_EVENT_TYPES:
                            return
                    if await is_finished():
                        if deadline is not None:
                            return
                        # Status is committed before the terminal event is
                        # persisted; give the emitter a bounded grace window.
                        deadline = loop.time() + min(keepalive, 5)
                        continue
                    yield ": keepalive\n\n"
                    continue
                seq = int(event["seq"])
                if seq <= last:
                    continue
                if seq > last + 1:
                    # Concurrent emitters may publish out of order, and a full
                    # broker queue silently drops events; replay the gap.
                    async for missing in replay_persisted():
                        yield format_sse(missing)
                        if missing["type"] in TERMINAL_EVENT_TYPES:
                            return
                    if seq <= last:
                        continue
                last = seq
                yield format_sse(event)
                if event["type"] in TERMINAL_EVENT_TYPES:
                    return

        try:
            terminal_seen = False
            async for event in replay_persisted():
                if event["type"] in TERMINAL_EVENT_TYPES:
                    terminal_seen = True
                yield format_sse(event)
            if terminal_seen:
                return
            if await is_finished():
                # Drain an event that raced in with the status check, then
                # wait briefly for the terminal event instead of an EOF.
                async for event in replay_persisted():
                    if event["type"] in TERMINAL_EVENT_TYPES:
                        terminal_seen = True
                    yield format_sse(event)
                if terminal_seen:
                    return
                async for chunk in stream_live(loop.time() + min(keepalive, 5)):
                    yield chunk
                return
            async for chunk in stream_live(None):
                yield chunk
        finally:
            broker.unsubscribe(execution_id, queue)

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/executions/{execution_id}/cancel", response_model=ExecutionOut)
async def cancel_execution(
    execution_id: str,
    actor: UserContext = Depends(require_permission("executions:write")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.cancel(actor, execution_id)


@router.post("/executions/{execution_id}/resume", response_model=ExecutionOut)
async def resume_execution(
    execution_id: str,
    payload: ResumeExecutionRequest | None = None,
    actor: UserContext = Depends(require_permission("executions:write")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.resume(
        actor,
        execution_id,
        extra_iterations=payload.extra_iterations if payload else None,
        extra_tokens=payload.extra_tokens if payload else None,
    )


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


@router.get("/tasks", response_model=list[TaskOut])
async def list_tasks(
    conversation_id: str | None = None,
    limit: int = Query(100, ge=1, le=200),
    actor: UserContext = Depends(require_permission("executions:read")),
    db: AsyncSession = Depends(get_db),
):
    return await TaskService(db).list_tasks(
        actor, conversation_id=conversation_id, limit=limit
    )


@router.get("/tasks/{task_id}", response_model=TaskDetailOut)
async def get_task(
    task_id: str,
    actor: UserContext = Depends(require_permission("executions:read")),
    db: AsyncSession = Depends(get_db),
):
    return await TaskService(db).get_task(actor, task_id)


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------


@router.post("/conversations", response_model=ConversationOut, status_code=201)
async def create_conversation(
    payload: ConversationCreate,
    actor: UserContext = Depends(require_permission("executions:write")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.create_conversation(actor, payload)


@router.get("/conversations", response_model=list[ConversationOut])
async def list_conversations(
    agent_id: str | None = None,
    limit: int = Query(100, ge=1, le=500),
    actor: UserContext = Depends(require_permission("executions:read")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.list_conversations(actor, agent_id=agent_id, limit=limit)


@router.get("/conversations/{conversation_id}", response_model=ConversationOut)
async def get_conversation(
    conversation_id: str,
    actor: UserContext = Depends(require_permission("executions:read")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.get_conversation(actor, conversation_id)


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
async def list_messages(
    conversation_id: str,
    limit: int = Query(500, ge=1, le=2000),
    actor: UserContext = Depends(require_permission("executions:read")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.list_messages(actor, conversation_id, limit=limit)


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------


@router.post("/artifacts", response_model=ArtifactOut, status_code=201)
async def upload_artifact(
    file: UploadFile = File(...),
    conversation_id: str | None = Form(default=None),
    ingest: bool | None = Form(default=None),
    knowledge_base_id: str | None = Form(default=None),
    actor: UserContext = Depends(require_permission("executions:write")),
    service: ArtifactService = Depends(get_artifact_service),
):
    return await service.save(
        actor,
        file,
        conversation_id=conversation_id,
        ingest=ingest,
        knowledge_base_id=knowledge_base_id,
    )


@router.post("/artifacts/{artifact_id}/ingest", response_model=ArtifactOut)
async def ingest_artifact(
    artifact_id: str,
    payload: ArtifactIngestRequest,
    actor: UserContext = Depends(require_permission("executions:write")),
    service: ArtifactService = Depends(get_artifact_service),
):
    """Manually add a saved attachment to the caller's personal library."""

    return await service.ingest_existing(
        actor, artifact_id, knowledge_base_id=payload.knowledge_base_id
    )


@router.get("/artifacts/{artifact_id}/ingestion", response_model=ArtifactOut)
async def artifact_ingestion(
    artifact_id: str,
    actor: UserContext = Depends(get_current_user),
    service: ArtifactService = Depends(get_artifact_service),
):
    return await service.ingestion_status(actor, artifact_id)


@router.get("/artifacts/{artifact_id}/meta", response_model=ArtifactOut)
async def artifact_meta(
    artifact_id: str,
    actor: UserContext = Depends(get_current_user),
    service: ArtifactService = Depends(get_artifact_service),
):
    return await service.get_meta(actor, artifact_id)


@router.get("/artifacts/{artifact_id}/preview")
async def preview_artifact(
    artifact_id: str,
    actor: UserContext = Depends(get_current_user),
    service: ArtifactService = Depends(get_artifact_service),
):
    artifact, path = await service.file_path(actor, artifact_id)
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }
    if resolve_format(artifact.format, artifact.filename) in {"html", "svg"}:
        # Previewed active content never runs script, loads external assets,
        # submits forms, or changes its base URI.
        headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
            "font-src data:; sandbox; base-uri 'none'; frame-ancestors 'none'"
        )
    return FileResponse(
        path,
        media_type=artifact.content_type,
        content_disposition_type="inline",
        headers=headers,
    )


@router.get("/artifacts/{artifact_id}/download")
async def download_artifact(
    artifact_id: str,
    actor: UserContext = Depends(get_current_user),
    service: ArtifactService = Depends(get_artifact_service),
):
    artifact, path = await service.file_path(actor, artifact_id)
    return FileResponse(
        path,
        media_type=artifact.content_type,
        filename=artifact.filename,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.post(
    "/artifacts/{artifact_id}/versions", response_model=ArtifactOut, status_code=201
)
async def create_artifact_version(
    artifact_id: str,
    payload: ArtifactVersionCreate,
    actor: UserContext = Depends(require_permission("executions:write")),
    service: ArtifactService = Depends(get_artifact_service),
):
    return await service.create_version(actor, artifact_id, payload.content)


@router.get("/artifacts/{artifact_id}")
async def download_artifact_legacy(
    artifact_id: str,
    actor: UserContext = Depends(get_current_user),
    service: ArtifactService = Depends(get_artifact_service),
):
    """Backward-compatible download route; new clients use /download."""

    artifact, path = await service.file_path(actor, artifact_id)
    return FileResponse(
        path,
        media_type=artifact.content_type,
        filename=artifact.filename,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.get(
    "/conversations/{conversation_id}/artifacts", response_model=list[ArtifactOut]
)
async def list_conversation_artifacts(
    conversation_id: str,
    actor: UserContext = Depends(get_current_user),
    service: ArtifactService = Depends(get_artifact_service),
):
    return await service.list_for_conversation(actor, conversation_id)


# ---------------------------------------------------------------------------
# Approvals
# ---------------------------------------------------------------------------


@router.get("/approvals", response_model=list[ApprovalOut])
async def list_approvals(
    status: str | None = None,
    execution_id: str | None = None,
    limit: int = Query(200, ge=1, le=500),
    actor: UserContext = Depends(require_permission("approvals:read")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.list_approvals(
        actor, status=status, execution_id=execution_id, limit=limit
    )


@router.post("/approvals/{approval_id}/approve", response_model=ApprovalOut)
async def approve(
    approval_id: str,
    payload: ApprovalDecision | None = None,
    actor: UserContext = Depends(require_permission("approvals:write")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.resolve_approval(
        actor, approval_id, approved=True, comment=(payload.comment if payload else "")
    )


@router.post("/approvals/{approval_id}/reject", response_model=ApprovalOut)
async def reject(
    approval_id: str,
    payload: ApprovalDecision | None = None,
    actor: UserContext = Depends(require_permission("approvals:write")),
    service: ExecutionService = Depends(get_execution_service),
):
    return await service.resolve_approval(
        actor, approval_id, approved=False, comment=(payload.comment if payload else "")
    )


__all__ = ["get_artifact_service", "get_execution_service", "router"]
