"""Execution orchestration: lifecycle, conversations, events, approvals."""

from __future__ import annotations

import asyncio
import base64
import contextlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.contracts import (
    AgentLoader,
    AgentSnapshot,
    ChatImage,
    ChatMessage,
    KnowledgeGateway,
    ModelGateway,
    SkillGateway,
    ToolGateway,
    UserContext,
    apply_model_override,
)
from app.core.enums import TERMINAL_EXECUTION_STATUSES, ExecutionStatus
from app.core.exceptions import (
    ConflictError,
    ExecutionError,
    ModelError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.ids import new_id
from app.core.logging import get_logger, request_id_var
from app.infrastructure.database.session import get_session_factory
from app.modules.audit_log.service import AuditService
from app.modules.execution.artifact_manager import (
    STATUS_FAILED,
    STATUS_GENERATING,
    STATUS_PENDING,
)
from app.modules.execution.artifacts import read_artifact_for_tool
from app.modules.execution.environments import ArtifactWorkspace
from app.modules.execution.events import ExecutionEventBroker, ExecutionEventSink, get_broker
from app.modules.execution.models import (
    AgentExecution,
    ApprovalRequest,
    Artifact,
    Conversation,
    Message,
)
from app.modules.execution.repository import ExecutionRepository
from app.modules.execution.scheduler import configure_scheduler, get_scheduler
from app.modules.execution.schemas import (
    ApprovalOut,
    CompactionEntryOut,
    ConversationCreate,
    ConversationOut,
    ExecutionCreate,
    ExecutionDetailOut,
    ExecutionEventOut,
    ExecutionOut,
    LLMCallOut,
    MessageOut,
)
from app.modules.execution.tasks import TaskService
from app.modules.execution.tool_gateway import SessionToolGateway
from app.modules.execution.verification import TaskVerifier
from app.modules.jobs.outbox import build_job_key, enqueue_outbox_job
from app.modules.jobs.wakeup import wake_jobs
from app.modules.memory.service import MemoryService
from app.modules.permission.service import PermissionService
from app.modules.runtime.context import render_user_text
from app.modules.runtime.memory_jobs import (
    CONVERSATION_EXTRACT_KIND,
    MEMORY_EXTRACT_JOB,
    attachments_are_temporary,
    metadata_opts_into_attachment_memory,
    strip_attachment_markers,
)
from app.modules.runtime.service import RuntimeResult, RuntimeService

logger = get_logger(__name__)

_TASKS: dict[str, asyncio.Task[Any]] = {}
_SHUTTING_DOWN = False
_EXECUTION_LOCKS: dict[str, asyncio.Lock] = {}
_RESUME_LOCKS: dict[str, asyncio.Lock] = {}
_RESUME_DRAINS: set[asyncio.Task[Any]] = {}
_TITLE_TASKS: set[asyncio.Task[Any]] = set()
# One pending queue-timeout watchdog per queued execution.
_QUEUE_TIMERS: dict[str, asyncio.Task[Any]] = {}

_TITLE_SYSTEM_PROMPT = (
    "请用中文概括这段对话的主题，只输出一个不超过20个字符的标题；"
    "不要引号、标点、解释或“标题：”前缀。"
)
_TITLE_MAX_CHARS = 20
_TITLE_MAX_TOKENS = 512
_TITLE_TIMEOUT_SECONDS = 15.0


def _first_input_line(text: str) -> str:
    stripped = (text or "").strip()
    if not stripped:
        return ""
    return stripped.splitlines()[0][:120]


def _title_placeholders(agent_name: str, current_input: str) -> set[str]:
    return {"", "新对话", agent_name, _first_input_line(current_input)}


def _clean_title(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    line = next((item.strip() for item in text.splitlines() if item.strip()), "")
    line = line.strip("\"'“”‘’「」『』。．.!！?？,，;；:：")
    return line.strip()[:_TITLE_MAX_CHARS]


def _title_transcript(messages: Sequence[Message]) -> str:
    lines: list[str] = []
    for message in messages:
        if message.role not in {"user", "assistant"}:
            continue
        content = (message.content or "").strip()
        if not content:
            continue
        label = "用户" if message.role == "user" else "助手"
        lines.append(f"{label}: {content[:500]}")
    return "\n".join(lines)[-4000:]


@dataclass(slots=True)
class _DeferredResume:
    """A resume that arrived while the execution's worker was still finishing."""

    actor: UserContext
    decision: dict[str, Any] | None
    interrupt_id: str | None
    extra_iterations: int | None = None
    extra_tokens: int | None = None


# One pending auto-resume per execution; later resolutions overwrite earlier ones.
_DEFERRED_RESUMES: dict[str, _DeferredResume] = {}

# Re-applying an already committed result (shutdown cancellation) must not
# duplicate the assistant message or terminal event.
_RESULT_TO_EXECUTION_STATUS: dict[str, str] = {
    "completed": ExecutionStatus.COMPLETED.value,
    "incomplete": ExecutionStatus.INCOMPLETE.value,
    "failed": ExecutionStatus.FAILED.value,
    "waiting_approval": ExecutionStatus.WAITING_APPROVAL.value,
}


def _execution_lock(execution_id: str) -> asyncio.Lock:
    return _EXECUTION_LOCKS.setdefault(execution_id, asyncio.Lock())


def _resume_lock(execution_id: str) -> asyncio.Lock:
    return _RESUME_LOCKS.setdefault(execution_id, asyncio.Lock())


async def _load_owner_context(
    db: AsyncSession, user_id: str, *, fallback: UserContext
) -> UserContext:
    """Load the execution owner for a deferred resume without the request session."""

    try:
        return await PermissionService(db).load_context(user_id)
    except Exception:  # noqa: BLE001 - the owner may have been deleted
        return fallback


def _now() -> datetime:
    return datetime.now(UTC)


def _resume_drain_done(task: asyncio.Task[Any]) -> None:
    _RESUME_DRAINS.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error("deferred resume failed", exc_info=error)


def _title_task_done(task: asyncio.Task[Any]) -> None:
    _TITLE_TASKS.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error("conversation title task failed", exc_info=error)


async def _require_workflow_read(
    db: AsyncSession, actor: UserContext, workflow_snapshot: Any
) -> None:
    """Enforce the Workflow owner/scope on both direct and Agent-mode runs."""

    if workflow_snapshot.owner_id == actor.user_id:
        return
    await PermissionService(db).require_resource_access(
        actor,
        resource_type="workflow",
        resource_id=workflow_snapshot.workflow_id,
        action="read",
        owner_id=workflow_snapshot.owner_id,
    )


def _personal_knowledge_scope_resolver(db: AsyncSession):
    """Resolve the authenticated user's personal knowledge base ids.

    ``KnowledgeService.personal_base`` is the committed w41a interface and
    provisions the base idempotently.  A resolution failure is reported as a
    degraded retrieval by the runtime; it never falls back to snapshot ids,
    which could belong to another user.
    """

    async def resolve(user: UserContext) -> list[str]:
        from app.modules.knowledge.service import KnowledgeService

        base = await KnowledgeService(db).personal_base(user)
        return [base.id] if base is not None else []

    return resolve


async def _agent_limits(db: AsyncSession, agent_id: str) -> tuple[int, int]:
    """Concurrency/queue limits from the Agent row, else platform defaults."""

    settings = get_settings()
    concurrency = max(1, int(settings.execution_agent_default_max_concurrency))
    queue_size = max(0, int(settings.execution_agent_default_queue_size))
    if agent_id:
        from app.modules.agent.repository import AgentRepository

        agent = await AgentRepository(db).get_agent(agent_id)
        if agent is not None:
            concurrency = max(1, int(agent.max_concurrency))
            queue_size = max(0, int(agent.max_queue_size))
    return concurrency, queue_size


def _drop_queue_timer(execution_id: str) -> None:
    task = _QUEUE_TIMERS.pop(execution_id, None)
    if task is not None and not task.done() and task is not asyncio.current_task():
        task.cancel()


def _queue_timer_done(execution_id: str, task: asyncio.Task[Any]) -> None:
    if _QUEUE_TIMERS.get(execution_id) is task:
        _QUEUE_TIMERS.pop(execution_id, None)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error(
            "execution queue timeout task failed",
            exc_info=error,
            extra={"execution_id": execution_id},
        )


def _cancel_all_queue_timers() -> None:
    for task in list(_QUEUE_TIMERS.values()):
        if not task.done():
            task.cancel()
    _QUEUE_TIMERS.clear()


async def _queue_timeout(
    execution_id: str,
    session_factory: async_sessionmaker[AsyncSession],
    broker: ExecutionEventBroker,
) -> None:
    """Mark a still-queued execution TIMED_OUT and free its queue slot."""

    await asyncio.sleep(max(0, int(get_settings().execution_queue_timeout_seconds)))
    scheduler = get_scheduler()
    if execution_id not in scheduler.queued_ids():
        return
    await scheduler.cancel(execution_id)
    async with session_factory() as db:
        result = await db.execute(
            update(AgentExecution)
            .where(
                AgentExecution.id == execution_id,
                AgentExecution.status.in_(
                    (
                        ExecutionStatus.PENDING.value,
                        ExecutionStatus.QUEUED.value,
                    )
                ),
            )
            .values(
                status=ExecutionStatus.TIMED_OUT.value,
                error="排队超时",
                finished_at=_now(),
            )
        )
        if result.rowcount != 1:
            await db.rollback()
            return
        await db.commit()
    await ExecutionEventSink(session_factory, execution_id, broker=broker).emit(
        "execution_timed_out", {"reason": "队列等待超时"}
    )


def _start_queue_timer(
    execution_id: str,
    session_factory: async_sessionmaker[AsyncSession],
    broker: ExecutionEventBroker,
) -> None:
    _drop_queue_timer(execution_id)
    task = asyncio.create_task(_queue_timeout(execution_id, session_factory, broker))
    _QUEUE_TIMERS[execution_id] = task
    task.add_done_callback(lambda done: _queue_timer_done(execution_id, done))


def _agent_service(db: AsyncSession) -> AgentLoader:
    from app.modules.agent.service import AgentService

    return AgentService(db)


def _model_service(db: AsyncSession) -> ModelGateway:
    from app.modules.model.service import ModelService

    return ModelService(db)


class ExecutionService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        agent_loader: AgentLoader | None = None,
        tool_gateway: ToolGateway | None = None,
        model_gateway: ModelGateway | None = None,
        skill_gateway: SkillGateway | None = None,
        knowledge_gateway: KnowledgeGateway | None = None,
        broker: ExecutionEventBroker | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        checkpointer: Any = None,
        task_gateway: Any = None,
        verifier_gateway: Any = None,
        environment_gateway: Any = None,
    ) -> None:
        self.db = db
        self.repo = ExecutionRepository(db)
        self._agent_loader = agent_loader
        self._tool_gateway = tool_gateway
        self._model_gateway = model_gateway
        self._skill_gateway = skill_gateway
        self._knowledge_gateway = knowledge_gateway
        self.broker = broker or get_broker()
        self.session_factory = session_factory or get_session_factory()
        self._checkpointer = checkpointer
        self._task_gateway = task_gateway
        self._verifier_gateway = verifier_gateway
        self._environment_gateway = environment_gateway

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _require(user: UserContext, *codes: str) -> None:
        missing = [code for code in codes if not user.has(code)]
        if missing:
            raise PermissionDeniedError(f"缺少权限：{', '.join(missing)}")

    async def _personal_root_id(self, actor: UserContext) -> str:
        """Provision the caller's personal file root (idempotent).

        Agent conversations and executions always bind a workspace, so file
        tools and memory scoping never fall back to an implicit directory.
        Identity is the authenticated user, never a request-supplied id.
        """

        from app.modules.workspace.service import WorkspaceService

        root = await WorkspaceService(self.db).ensure_personal_root(
            actor.user_id, actor.username
        )
        return root.id

    async def _require_execution_read(self, actor: UserContext, execution: AgentExecution) -> None:
        if execution.user_id == actor.user_id:
            return
        if actor.has("approvals:read_all"):
            return
        await PermissionService(self.db).require_resource_access(
            actor,
            resource_type="execution",
            resource_id=execution.id,
            action="read",
            owner_id=execution.user_id,
        )

    async def _require_execution_write(self, actor: UserContext, execution: AgentExecution) -> None:
        if execution.user_id == actor.user_id:
            return
        await PermissionService(self.db).require_resource_access(
            actor,
            resource_type="execution",
            resource_id=execution.id,
            action="write",
            owner_id=execution.user_id,
        )

    async def _load_execution(self, execution_id: str) -> AgentExecution:
        execution = await self.repo.get_execution(execution_id)
        if execution is None:
            raise NotFoundError(f"执行 {execution_id} 不存在")
        return execution

    async def _load_conversation(self, conversation: Any, actor: UserContext) -> None:
        if conversation.user_id == actor.user_id:
            return
        await PermissionService(self.db).require_resource_access(
            actor,
            resource_type="conversation",
            resource_id=conversation.id,
            action="read",
            owner_id=conversation.user_id,
        )

    async def _require_target_access(
        self, actor: UserContext, execution: AgentExecution
    ) -> None:
        """Revalidate the current Agent/Workflow policy before resuming a run."""

        if execution.workflow_id:
            from app.modules.workflow.service import WorkflowService

            snapshot = await WorkflowService(self.db).load_published(execution.workflow_id)
            if snapshot.owner_id != actor.user_id:
                await PermissionService(self.db).require_resource_access(
                    actor,
                    resource_type="workflow",
                    resource_id=snapshot.workflow_id,
                    action="read",
                    owner_id=snapshot.owner_id,
                )
            return
        if not execution.agent_id:
            raise ValidationError("执行没有 Agent 或工作流目标")
        loader = self._agent_loader or _agent_service(self.db)
        await loader.load_published(execution.agent_id)

    async def _revalidate_agent_access(
        self, execution: AgentExecution, actor: UserContext
    ) -> None:
        """Published + grant checks right before a worker runs."""

        if execution.workflow_id or not execution.agent_id:
            return
        if self._agent_loader is not None:
            await self._agent_loader.load_published(execution.agent_id)
            return
        from app.modules.agent.service import AgentService

        await AgentService(self.db).load_usable_agent(execution.agent_id, actor)

    # -------------------------------------------------------------- conversations

    async def create_conversation(
        self, actor: UserContext, payload: ConversationCreate
    ) -> ConversationOut:
        self._require(actor, "executions:write")
        agent_id = payload.agent_id
        if agent_id.startswith("workflow:"):
            from app.modules.workflow.service import WorkflowService

            workflow_id = agent_id.split(":", 1)[1]
            snapshot = await WorkflowService(self.db).load_published(workflow_id)
            if snapshot.owner_id != actor.user_id:
                await PermissionService(self.db).require_resource_access(
                    actor,
                    resource_type="workflow",
                    resource_id=snapshot.workflow_id,
                    action="read",
                    owner_id=snapshot.owner_id,
                )
            agent_id = f"workflow:{snapshot.workflow_id}"
        else:
            from app.modules.agent.service import AgentService

            agent, _ = await AgentService(self.db).load_usable_agent(agent_id, actor)
            agent_id = agent.id
        if payload.root_id:
            if agent_id.startswith("workflow:"):
                raise ValidationError("root_id 仅适用于 Agent 会话")
            from app.modules.workspace.service import WorkspaceService

            await WorkspaceService(self.db).require_agent_root(
                actor, agent_id, payload.root_id
            )
            root_id = payload.root_id
        elif agent_id.startswith("workflow:"):
            root_id = None
        else:
            root_id = await self._personal_root_id(actor)
        conversation = await self.repo.create_conversation(
            agent_id=agent_id,
            user_id=actor.user_id,
            root_id=root_id,
            title=payload.title.strip() or "新对话",
            workspace_path=payload.workspace_path,
        )
        await self.db.commit()
        return ConversationOut.model_validate(conversation)

    async def list_conversations(
        self, actor: UserContext, *, agent_id: str | None = None, limit: int = 100
    ) -> list[ConversationOut]:
        self._require(actor, "executions:read")
        rows = await self.repo.list_conversations(
            user_id=actor.user_id,
            agent_id=agent_id,
            limit=limit,
        )
        return [ConversationOut.model_validate(row) for row in rows]

    async def get_conversation(self, actor: UserContext, conversation_id: str) -> ConversationOut:
        self._require(actor, "executions:read")
        conversation = await self.repo.get_conversation(conversation_id)
        if conversation is None:
            raise NotFoundError(f"会话 {conversation_id} 不存在")
        await self._load_conversation(conversation, actor)
        return ConversationOut.model_validate(conversation)

    async def list_messages(
        self, actor: UserContext, conversation_id: str, *, limit: int = 500
    ) -> list[MessageOut]:
        self._require(actor, "executions:read")
        conversation = await self.repo.get_conversation(conversation_id)
        if conversation is None:
            raise NotFoundError(f"会话 {conversation_id} 不存在")
        await self._load_conversation(conversation, actor)
        rows = await self.repo.list_messages(conversation_id, limit=limit)
        return [MessageOut.model_validate(row) for row in rows]

    async def _resolve_conversation(
        self,
        actor: UserContext,
        agent_id: str,
        agent_name: str,
        payload: ExecutionCreate,
        root_id: str | None = None,
    ):
        """Reuse or create the conversation, always inside one workspace.

        A conversation belongs to exactly one user and one file root. Existing
        bindings are inherited; an unbound one (created before personal
        workspaces existed) is filled here instead of being left unscoped.
        """

        is_agent = not agent_id.startswith("workflow:")
        if payload.conversation_id:
            conversation = await self.repo.get_conversation(payload.conversation_id)
            if conversation is None:
                raise NotFoundError(f"会话 {payload.conversation_id} 不存在")
            if conversation.user_id != actor.user_id:
                raise PermissionDeniedError("会话属于其他用户")
            if conversation.agent_id != agent_id:
                raise ConflictError("会话属于其他 Agent/工作流")
            if conversation.root_id:
                if root_id and conversation.root_id != root_id:
                    raise ConflictError("会话属于其他工作区")
                return conversation
            target_root = root_id
            if target_root is None and is_agent:
                target_root = await self._personal_root_id(actor)
            if target_root:
                conversation.root_id = target_root
            return conversation
        title = (payload.input or agent_name or "新对话").strip().splitlines()[0][:120]
        if root_id is None and is_agent:
            root_id = await self._personal_root_id(actor)
        return await self.repo.create_conversation(
            agent_id=agent_id,
            user_id=actor.user_id,
            root_id=root_id,
            title=title or "新对话",
        )

    # ------------------------------------------------------------------ artifacts

    async def _load_chat_image(
        self, artifact_id: str, user: UserContext
    ) -> ChatImage | None:
        """Build one bounded vision input through the tool ACL.

        Returns ``None`` for anything the model cannot safely receive; the
        runtime records only the skip reason. Image bytes never leave this
        method except inside the returned in-memory data URI.
        """
        try:
            info, data = await read_artifact_for_tool(artifact_id, user)
        except Exception:  # noqa: BLE001 - one artifact must not block the run
            logger.warning("failed to read image artifact %s", artifact_id)
            return None
        content_type = (info.content_type or "").strip().lower()
        if not content_type.startswith("image/"):
            return None
        max_bytes = max(0, int(get_settings().vision_image_max_mb)) * 1024 * 1024
        if not data or (max_bytes and len(data) > max_bytes):
            return None
        encoded = base64.b64encode(data).decode("ascii")
        return ChatImage(
            url=f"data:{content_type};base64,{encoded}",
            mime_type=content_type,
            artifact_id=info.id,
            filename=info.filename,
            size=len(data),
        )

    async def _load_attachments(
        self, actor: UserContext, artifact_ids: Sequence[str]
    ) -> list[dict[str, str]]:
        if not artifact_ids:
            return []
        rows = await self.repo.list_artifacts(artifact_ids)
        found = {row.id: row for row in rows}
        attachments: list[dict[str, str]] = []
        for artifact_id in artifact_ids:
            artifact = found.get(artifact_id)
            if artifact is None:
                raise NotFoundError(f"产物 {artifact_id} 不存在")
            if artifact.owner_id != actor.user_id:
                await PermissionService(self.db).require_resource_access(
                    actor,
                    resource_type="artifact",
                    resource_id=artifact.id,
                    action="read",
                    owner_id=artifact.owner_id,
                )
            attachments.append({"id": artifact.id, "filename": artifact.filename})
        return attachments

    # ---------------------------------------------------------------- create run

    async def _validate_model_override(self, model_config_id: str) -> None:
        """Reject an override the gateway could not resolve at runtime.

        ``ModelService.resolve`` is the same check the runtime performs, so a
        successful call here means the execution cannot fail later because the
        config was deleted, disabled, or lost its provider.
        """

        from app.modules.model.service import ModelService

        model_service = ModelService(self.db)
        try:
            await model_service.resolve(model_config_id)
        except ModelError as exc:
            # Disabled config/provider is a bad request, not a gateway outage.
            raise ValidationError(str(exc)) from exc
        if not await model_service.supports_tools(model_config_id):
            raise ValidationError("所选模型不支持工具调用")

    async def create_execution(
        self, actor: UserContext, payload: ExecutionCreate
    ) -> ExecutionOut:
        self._require(actor, "executions:write")
        if not payload.agent_id and not payload.workflow_id:
            raise ValidationError("agent_id 或 workflow_id 不能为空")
        from app.modules.workflow.service import WorkflowService

        snapshot: AgentSnapshot | None = None
        agent_row = None
        workflow_snapshot = None
        if payload.agent_id:
            if self._agent_loader is None:
                # Published + grant checks in one place, and the Agent row
                # carries the runtime limits.
                from app.modules.agent.service import AgentService

                agent_row, snapshot = await AgentService(self.db).load_usable_agent(
                    payload.agent_id, actor, disabled_is_conflict=True
                )
            else:
                snapshot = await self._agent_loader.load_published(payload.agent_id)
                from app.modules.agent.repository import AgentRepository

                agent_row = await AgentRepository(self.db).get_agent(snapshot.agent_id)
            if payload.model_config_id:
                # The override replaces one agent's model binding; workflow and
                # hybrid runs choose a model per node, so a single execution-wide
                # override has no well-defined target there.
                if (snapshot.mode or "agent") != "agent":
                    raise ValidationError(
                        "model_config_id 仅允许用于 Agent 模式执行"
                    )
                await self._validate_model_override(payload.model_config_id)
            if snapshot.mode in {"workflow", "hybrid"}:
                if not snapshot.workflow_id:
                    raise ValidationError("Agent 的工作流模式未绑定工作流")
                if payload.workflow_id and payload.workflow_id != snapshot.workflow_id:
                    raise ConflictError("workflow_id 与 Agent 快照不匹配")
                workflow_snapshot = await WorkflowService(self.db).load_version(
                    snapshot.workflow_id, snapshot.workflow_version_id
                )
                await _require_workflow_read(self.db, actor, workflow_snapshot)
            elif payload.workflow_id:
                raise ValidationError("Agent 模式执行不允许指定 workflow_id")
        else:
            self._require(actor, "workflows:read")
            if payload.model_config_id:
                raise ValidationError(
                    "model_config_id 仅允许用于 Agent 执行"
                )
            workflow_snapshot = await WorkflowService(self.db).load_published(
                payload.workflow_id  # type: ignore[arg-type]
            )
            await _require_workflow_read(self.db, actor, workflow_snapshot)

        if snapshot is not None:
            conversation_agent_id = snapshot.agent_id
            conversation_title = snapshot.agent_name
            agent_id = snapshot.agent_id
            agent_version_id = snapshot.version_id
            agent_version = snapshot.version
            mode = snapshot.mode or "agent"
        else:
            conversation_agent_id = f"workflow:{workflow_snapshot.workflow_id}"
            conversation_title = workflow_snapshot.workflow_name
            agent_id = ""
            agent_version_id = ""
            agent_version = 0
            mode = "workflow"

        if payload.root_id:
            if not agent_id:
                raise ValidationError("root_id 仅适用于 Agent 执行")
            from app.modules.workspace.service import WorkspaceService

            await WorkspaceService(self.db).require_agent_root(
                actor, agent_id, payload.root_id
            )

        tasks = TaskService(self.db)
        task = None
        if payload.task_id:
            task = await tasks.resolve_for_execution(
                actor, payload.task_id, payload.conversation_id
            )
            expected_task_agent = agent_id or conversation_agent_id
            if task.agent_id != expected_task_agent:
                raise ConflictError("任务属于其他 Agent/工作流")
            if not payload.conversation_id and task.conversation_id:
                # Continuing a task stays in its conversation unless the caller
                # explicitly names another one.
                payload = payload.model_copy(
                    update={"conversation_id": task.conversation_id}
                )
        conversation = await self._resolve_conversation(
            actor,
            conversation_agent_id,
            conversation_title,
            payload,
            root_id=payload.root_id or None,
        )
        if task is None:
            task = await tasks.ensure_task(
                agent_id=agent_id or conversation_agent_id,
                user_id=actor.user_id,
                conversation_id=conversation.id,
                goal=payload.input,
            )
        attachments = await self._load_attachments(actor, payload.artifact_ids)
        user_text = render_user_text(payload.input, attachments)

        settings = get_settings()
        if snapshot is not None:
            scheduler_agent_id = snapshot.agent_id
            max_concurrency = max(
                1,
                int(
                    agent_row.max_concurrency
                    if agent_row is not None
                    else settings.execution_agent_default_max_concurrency
                ),
            )
            max_queue_size = max(
                0,
                int(
                    agent_row.max_queue_size
                    if agent_row is not None
                    else settings.execution_agent_default_queue_size
                ),
            )
        else:
            scheduler_agent_id = f"workflow:{workflow_snapshot.workflow_id}"
            max_concurrency = max(
                1, int(settings.execution_agent_default_max_concurrency)
            )
            max_queue_size = max(
                0, int(settings.execution_agent_default_queue_size)
            )
        if not get_scheduler().admit(
            agent_id=scheduler_agent_id,
            user_id=actor.user_id,
            max_concurrency=max_concurrency,
            max_queue_size=max_queue_size,
        ):
            raise ConflictError("该 Agent 队列已满，请稍后重试")

        execution_id = new_id()
        trace_id = request_id_var.get()
        if not trace_id or trace_id == "-":
            trace_id = new_id()
        execution = AgentExecution(
            id=execution_id,
            task_id=task.id,
            agent_id=agent_id,
            agent_version_id=agent_version_id,
            agent_version=agent_version,
            workflow_id=workflow_snapshot.workflow_id if workflow_snapshot else None,
            workflow_version_id=(
                workflow_snapshot.version_id if workflow_snapshot else None
            ),
            user_id=actor.user_id,
            conversation_id=conversation.id,
            mode=mode,
            status=ExecutionStatus.PENDING.value,
            input_text=user_text,
            input_payload={
                "input": payload.input,
                "artifact_ids": list(payload.artifact_ids),
                "attachments": attachments,
                "variables": payload.variables,
                "metadata": payload.metadata,
                "model_config_id": payload.model_config_id,
                "agent_model_config_id": (
                    snapshot.model.config_id if snapshot is not None else None
                ),
                # Temporary attachments never enter automatic memory unless
                # this execution explicitly opts in.
                "attachments_temporary": bool(attachments)
                and not metadata_opts_into_attachment_memory(payload.metadata),
                "root_id": conversation.root_id,
                "workflow_id": workflow_snapshot.workflow_id if workflow_snapshot else None,
            },
            trace_id=trace_id,
            token_usage={},
        )
        await self.repo.create_execution(execution)
        user_message = await self.repo.add_message(
            conversation_id=conversation.id,
            role="user",
            content=user_text,
            execution_id=execution_id,
        )
        await self.repo.bind_user_attachments(
            artifact_ids=payload.artifact_ids,
            conversation_id=conversation.id,
            execution_id=execution_id,
            message_id=user_message.id,
        )
        # Source fence for delayed memory extraction: the lifecycle checks this
        # message id against deletion before writing, so a queued extraction
        # cannot resurrect a fact after the user deletes the message.
        execution.input_payload = {
            **(execution.input_payload or {}),
            "user_message_id": user_message.id,
        }
        await self.db.commit()

        if workflow_snapshot is not None:
            try:
                await self._workflow_service().record_execution(
                    workflow_id=workflow_snapshot.workflow_id,
                    user_id=actor.user_id,
                    workflow_version_id=workflow_snapshot.version_id,
                    execution_id=execution_id,
                    status="pending",
                    input={
                        "input": payload.input,
                        "variables": payload.variables,
                        "artifact_ids": list(payload.artifact_ids),
                    },
                )
            except Exception:  # noqa: BLE001 - auxiliary execution index
                logger.exception("failed to record workflow execution")

        await self._schedule(execution_id, actor, mode="start")
        return ExecutionOut.model_validate(execution)

    async def list_executions(
        self,
        actor: UserContext,
        *,
        agent_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ExecutionOut]:
        self._require(actor, "executions:read")
        if status is not None and status not in {item.value for item in ExecutionStatus}:
            raise ValidationError(f"未知的执行状态：{status}")
        rows = await self.repo.list_executions(
            user_id=actor.user_id,
            agent_id=agent_id,
            status=status,
            limit=limit,
            offset=offset,
        )
        return [ExecutionOut.model_validate(row) for row in rows]

    async def require_read_access(self, actor: UserContext, execution_id: str) -> None:
        """Authorize read access to one execution without loading its detail."""
        self._require(actor, "executions:read")
        execution = await self._load_execution(execution_id)
        await self._require_execution_read(actor, execution)

    async def get_execution(self, actor: UserContext, execution_id: str) -> ExecutionDetailOut:
        self._require(actor, "executions:read")
        execution = await self._load_execution(execution_id)
        await self._require_execution_read(actor, execution)
        approvals = await self.repo.list_approvals(execution_id=execution_id)
        llm_calls = await self.repo.list_llm_calls(execution_id)
        detail = ExecutionDetailOut.model_validate(execution)
        detail.events_count = await self.repo.count_events(execution_id)
        detail.approvals = [ApprovalOut.model_validate(row) for row in approvals]
        detail.llm_calls = [LLMCallOut.model_validate(row) for row in llm_calls]
        detail.input_payload = execution.input_payload or {}
        detail.output_payload = execution.output_payload
        # Older runs persisted the memory report only in the initial
        # context_budget_report event (and without item contents); surface
        # both count and content for history hydration.
        payload = dict(detail.output_payload or {})
        current_report = payload.get("memory_report")
        if not isinstance(current_report, dict) or not current_report.get("items"):
            events = await self.repo.list_events(execution_id, limit=100)
            for event in events:
                if event.type != "context_budget_report":
                    continue
                event_payload = event.payload or {}
                event_memory = event_payload.get("memory")
                if not isinstance(event_memory, dict):
                    continue
                report = dict(
                    current_report if isinstance(current_report, dict) else event_memory
                )
                if not report.get("items"):
                    raw_items = (event_payload.get("report") or {}).get("items")
                    memory_ids: list[str] = []
                    if isinstance(raw_items, list):
                        for entry in raw_items:
                            if not isinstance(entry, dict) or entry.get("source") != "memory":
                                continue
                            if entry.get("injected") is False:
                                continue
                            raw_id = str(entry.get("id") or "")
                            if raw_id.startswith("memory:"):
                                memory_id = raw_id.split(":", 1)[1]
                                if memory_id and memory_id not in memory_ids:
                                    memory_ids.append(memory_id)
                    if memory_ids:
                        from app.modules.memory.models import UserMemory

                        rows = (
                            await self.db.execute(
                                select(UserMemory).where(
                                    UserMemory.id.in_(memory_ids),
                                    UserMemory.user_id == execution.user_id,
                                )
                            )
                        ).scalars().all()
                        by_id = {row.id: row for row in rows}
                        resolved: list[dict[str, Any]] = []
                        for memory_id in memory_ids:
                            row = by_id.get(memory_id)
                            if row is None:
                                continue
                            resolved.append(
                                {
                                    "id": row.id,
                                    "scope": row.scope or "agent",
                                    "kind": row.kind or "fact",
                                    "content": row.content,
                                }
                            )
                        if resolved:
                            report["items"] = resolved
                payload["memory_report"] = report
                detail.output_payload = payload
                break
        if execution.task_id:
            from app.modules.execution.schemas import TaskStepOut

            steps = await TaskService(self.db).steps_for_task(execution.task_id)
            detail.steps = [TaskStepOut.model_validate(step) for step in steps]
        return detail

    async def list_events(
        self,
        actor: UserContext,
        execution_id: str,
        *,
        after_seq: int = 0,
        limit: int = 500,
    ) -> list[ExecutionEventOut]:
        self._require(actor, "executions:read")
        execution = await self._load_execution(execution_id)
        await self._require_execution_read(actor, execution)
        rows = await self.repo.list_events(execution_id, after_seq=after_seq, limit=limit)
        return [ExecutionEventOut.model_validate(row) for row in rows]

    async def list_compactions(
        self, actor: UserContext, execution_id: str
    ) -> list[CompactionEntryOut]:
        self._require(actor, "executions:read")
        execution = await self._load_execution(execution_id)
        await self._require_execution_read(actor, execution)
        rows = await self.repo.list_compactions(execution_id)
        return [CompactionEntryOut.model_validate(row) for row in rows]

    # --------------------------------------------------------------- cancel/resume

    async def cancel(self, actor: UserContext, execution_id: str) -> ExecutionOut:
        async with _execution_lock(execution_id):
            return await self._cancel_locked(actor, execution_id)

    async def _cancel_locked(
        self, actor: UserContext, execution_id: str
    ) -> ExecutionOut:
        self._require(actor, "executions:write")
        execution = await self._load_execution(execution_id)
        await self._require_execution_write(actor, execution)
        if execution.status in {status.value for status in TERMINAL_EXECUTION_STATUSES}:
            raise ConflictError(f"执行已处于 {execution.status} 状态")

        now = _now()
        for approval in await self.repo.list_pending_approvals(execution_id):
            approval.status = "rejected"
            approval.resolved_at = now
            approval.resolved_by = actor.user_id
            approval.comment = "execution cancelled"
        execution.status = ExecutionStatus.CANCELLED.value
        execution.finished_at = now
        await self.db.commit()
        await self._sync_workflow_execution(execution_id, "cancelled")

        await ExecutionEventSink(self.session_factory, execution_id, broker=self.broker).emit(
            "execution_cancelled", {"reason": "用户取消", "by": actor.user_id}
        )
        _drop_queue_timer(execution_id)
        cancelled = await get_scheduler().cancel(execution_id)
        if not cancelled:
            # The scheduler cancels the very task registered in _TASKS.  A
            # second cancel can interrupt aiosqlite's session close mid-await
            # and leak its SQLite write lock into the next operation, so only
            # cancel here when the scheduler was not tracking this execution.
            task = _TASKS.get(execution_id)
            if task is not None and not task.done():
                task.cancel()
        return ExecutionOut.model_validate(execution)

    async def resume(
        self,
        actor: UserContext,
        execution_id: str,
        *,
        extra_iterations: int | None = None,
        extra_tokens: int | None = None,
    ) -> ExecutionOut:
        self._require(actor, "executions:write")
        execution = await self._load_execution(execution_id)
        await self._require_execution_write(actor, execution)
        if execution.status in {
            ExecutionStatus.COMPLETED.value,
            ExecutionStatus.CANCELLED.value,
            ExecutionStatus.RUNNING.value,
            ExecutionStatus.QUEUED.value,
        }:
            raise ConflictError(f"无法恢复状态为 {execution.status} 的执行")

        owner = await self._owner_context(execution.user_id, fallback=actor)
        await self._require_target_access(owner, execution)
        if not execution.workflow_id and execution.agent_id and self._agent_loader is None:
            # Grants are checked at submission time and again when a queued or
            # paused run resumes; revocation must block continuation.
            from app.modules.agent.service import AgentService

            await AgentService(self.db).load_usable_agent(execution.agent_id, owner)

        pending = await self.repo.list_pending_approvals(execution_id)
        if pending:
            raise ConflictError("恢复前请先处理所有待审批项")

        decision: dict[str, Any] | None = None
        interrupt_id: str | None = None
        if execution.status == ExecutionStatus.WAITING_APPROVAL.value:
            resolved = await self.repo.list_resolved_approvals(execution_id)
            if resolved:
                # The runtime re-binds the interrupt id of whichever approval is
                # currently paused; prefer that one when resuming manually.
                bound = [
                    row for row in resolved if (row.payload or {}).get("interrupt_id")
                ]
                if bound:
                    approval = max(
                        bound,
                        key=lambda row: (row.payload or {}).get("interrupt_bound_at") or "",
                    )
                else:
                    approval = resolved[0]
                decision = {
                    "approved": approval.status == "approved",
                    "comment": approval.comment or "",
                }
                interrupt_id = (approval.payload or {}).get("interrupt_id")

        mode = "start" if execution.status == ExecutionStatus.PENDING.value else "resume"
        execution.status = ExecutionStatus.RUNNING.value
        execution.error = None
        if execution.started_at is None:
            execution.started_at = _now()
        await self.db.commit()

        await self._schedule(
            execution_id,
            owner,
            mode=mode,
            decision=decision,
            interrupt_id=interrupt_id,
            extra_iterations=extra_iterations,
            extra_tokens=extra_tokens,
        )
        return ExecutionOut.model_validate(execution)

    # ----------------------------------------------------------------- approvals

    async def list_approvals(
        self,
        actor: UserContext,
        *,
        status: str | None = None,
        execution_id: str | None = None,
        limit: int = 200,
    ) -> list[ApprovalOut]:
        self._require(actor, "approvals:read")
        can_read_all = actor.has("approvals:read_all")
        rows = await self.repo.list_approvals(
            execution_id=execution_id,
            status=status,
            owner_id=None if can_read_all else actor.user_id,
            limit=limit,
        )
        return [ApprovalOut.model_validate(row) for row in rows]

    async def resolve_approval(
        self,
        actor: UserContext,
        approval_id: str,
        *,
        approved: bool,
        comment: str = "",
    ) -> ApprovalOut:
        self._require(actor, "approvals:write")
        approval = await self.repo.get_approval(approval_id)
        if approval is None:
            raise NotFoundError(f"审批 {approval_id} 不存在")
        if approval.status != "pending":
            raise ConflictError(f"审批已处于 {approval.status} 状态")

        execution = await self._load_execution(approval.execution_id)
        can_read_all = actor.has("approvals:read_all")
        if not (can_read_all or execution.user_id == actor.user_id):
            await PermissionService(self.db).require_resource_access(
                actor,
                resource_type="execution",
                resource_id=execution.id,
                action="write",
                owner_id=execution.user_id,
            )

        owner = await self._owner_context(execution.user_id, fallback=actor)
        if execution.status == ExecutionStatus.WAITING_APPROVAL.value:
            await self._require_target_access(owner, execution)

        resolved_at = _now()
        status = "approved" if approved else "rejected"
        result = await self.db.execute(
            update(ApprovalRequest)
            .where(
                ApprovalRequest.id == approval.id,
                ApprovalRequest.status == "pending",
            )
            .values(
                status=status,
                resolved_at=resolved_at,
                resolved_by=actor.user_id,
                comment=comment or None,
            )
        )
        if result.rowcount != 1:
            await self.db.rollback()
            raise ConflictError("审批已被处理")
        await AuditService(self.db).record(
            actor_id=actor.user_id,
            actor_username=actor.username,
            action="approval.approve" if approved else "approval.reject",
            resource_type="approval",
            resource_id=approval.id,
            result="success",
            details={
                "execution_id": execution.id,
                "target_user_id": execution.user_id,
                "tool_name": approval.tool_name,
                "approved": approved,
                "self_approval": execution.user_id == actor.user_id,
            },
            commit=False,
        )
        await self.db.commit()
        approval.status = status
        approval.resolved_at = resolved_at
        approval.resolved_by = actor.user_id
        approval.comment = comment or None

        sink = ExecutionEventSink(self.session_factory, execution.id, broker=self.broker)
        interrupt_id = (approval.payload or {}).get("interrupt_id")
        # Serialize the "last approval resolved" decision so two approvals
        # resolved at once cannot both schedule a resume.
        async with _resume_lock(execution.id):
            await self.db.refresh(execution)
            remaining = await self.repo.list_pending_approvals(execution.id)
            # The pause commit may not have landed yet (status still RUNNING),
            # or the worker task may still be finishing; _schedule defers the
            # resume until that task stops instead of dropping it.
            if not remaining and execution.status in {
                ExecutionStatus.RUNNING.value,
                ExecutionStatus.WAITING_APPROVAL.value,
            }:
                await self._schedule(
                    execution.id,
                    owner,
                    mode="resume",
                    decision={"approved": approved, "comment": comment},
                    interrupt_id=interrupt_id,
                )
            else:
                await sink.emit(
                    "approval_resolved",
                    {
                        "approval_id": approval.id,
                        "tool_name": approval.tool_name,
                        "approved": approved,
                        "comment": comment,
                        "by": actor.user_id,
                    },
                )
        return ApprovalOut.model_validate(approval)

    async def _owner_context(self, user_id: str, *, fallback: UserContext) -> UserContext:
        return await _load_owner_context(self.db, user_id, fallback=fallback)

    # ------------------------------------------------------------------ recovery

    async def recover_stale_executions(
        self, *, reason: str = "服务重启导致中断，可恢复"
    ) -> int:
        rows = await self.repo.list_interrupted_executions()
        if not rows:
            return 0
        now = _now()
        for row in rows:
            if row.status == ExecutionStatus.QUEUED.value:
                row.error = (
                    "服务重启导致中断，排队任务未重新启动"
                )
            else:
                row.error = reason
            row.status = ExecutionStatus.FAILED.value
            row.finished_at = now
        await self.db.execute(
            update(Artifact)
            .where(
                Artifact.execution_id.in_([row.id for row in rows]),
                Artifact.status.in_((STATUS_PENDING, STATUS_GENERATING)),
            )
            .values(status=STATUS_FAILED, error=reason)
        )
        await self.db.commit()
        for row in rows:
            await ExecutionEventSink(self.session_factory, row.id, broker=self.broker).emit(
                "execution_failed", {"error": reason, "recoverable": True}
            )
        return len(rows)

    # --------------------------------------------------------------- background

    async def _schedule(
        self,
        execution_id: str,
        actor: UserContext,
        *,
        mode: str,
        decision: dict[str, Any] | None = None,
        interrupt_id: str | None = None,
        extra_iterations: int | None = None,
        extra_tokens: int | None = None,
    ) -> None:
        if not get_settings().worker_inline:
            return
        if _SHUTTING_DOWN:
            logger.warning(
                "execution scheduling rejected during shutdown",
                extra={"execution_id": execution_id},
            )
            return

        def _defer() -> None:
            # Never drop a resume just because the worker has not stopped yet
            # (pause commit or task teardown in flight). The task's done
            # callback re-checks the paused state and schedules it.
            _DEFERRED_RESUMES[execution_id] = _DeferredResume(
                actor=actor,
                decision=dict(decision) if decision is not None else None,
                interrupt_id=interrupt_id,
                extra_iterations=extra_iterations,
                extra_tokens=extra_tokens,
            )
            logger.info(
                "execution resume deferred until worker stops",
                extra={"execution_id": execution_id},
            )

        running = _TASKS.get(execution_id)
        if running is not None and not running.done():
            if mode == "resume":
                _defer()
            return
        scheduler = get_scheduler()
        if execution_id in scheduler.active_ids() or execution_id in scheduler.queued_ids():
            if mode == "resume":
                _defer()
            return

        async with self.session_factory() as db:
            execution = await ExecutionRepository(db).get_execution(execution_id)
            if execution is None:
                return
            user_id = execution.user_id
            if execution.agent_id:
                scheduler_agent_id = execution.agent_id
            elif execution.workflow_id:
                scheduler_agent_id = f"workflow:{execution.workflow_id}"
            else:
                scheduler_agent_id = execution_id
            max_concurrency, max_queue_size = await _agent_limits(
                db, execution.agent_id
            )

        async def runner() -> None:
            task = asyncio.current_task()
            if task is not None:
                _TASKS[execution_id] = task
                task.add_done_callback(
                    lambda done: self._finish_worker(execution_id, done)
                )
            try:
                await self._execute_task(
                    execution_id,
                    actor,
                    mode=mode,
                    decision=decision,
                    interrupt_id=interrupt_id,
                    extra_iterations=extra_iterations,
                    extra_tokens=extra_tokens,
                )
            finally:
                _drop_queue_timer(execution_id)

        async def on_queued() -> None:
            await self._mark_queued(execution_id)

        async def on_started() -> None:
            _drop_queue_timer(execution_id)

        submitted = await scheduler.submit(
            execution_id,
            agent_id=scheduler_agent_id,
            user_id=user_id,
            runner=runner,
            max_concurrency=max_concurrency,
            max_queue_size=max_queue_size,
            on_queued=on_queued,
            on_started=on_started,
        )
        if not submitted:
            await self._fail_queue_rejected(execution_id)
            raise ConflictError("该 Agent 队列已满，请稍后重试")
        if scheduler.queue_position(execution_id) is not None:
            _start_queue_timer(execution_id, self.session_factory, self.broker)

    def _finish_worker(self, execution_id: str, done: asyncio.Task[Any]) -> None:
        if _TASKS.get(execution_id) is not done:
            return
        _TASKS.pop(execution_id, None)
        _drop_queue_timer(execution_id)
        deferred = _DEFERRED_RESUMES.pop(execution_id, None)
        if deferred is None or _SHUTTING_DOWN:
            return
        drain = asyncio.create_task(self._resume_deferred(execution_id, deferred))
        _RESUME_DRAINS.add(drain)
        drain.add_done_callback(_resume_drain_done)

    async def _mark_queued(self, execution_id: str) -> None:
        position = get_scheduler().queue_position(execution_id)
        if position is None:
            return
        async with self.session_factory() as db:
            execution = await db.get(AgentExecution, execution_id)
            if execution is None or execution.status not in {
                ExecutionStatus.PENDING.value,
                ExecutionStatus.RUNNING.value,
            }:
                return
            if get_scheduler().queue_position(execution_id) is None:
                return
            execution.status = ExecutionStatus.QUEUED.value
            await db.commit()
            payload = {
                "position": position,
                "agent_id": execution.agent_id,
                "user_id": execution.user_id,
            }
        await ExecutionEventSink(
            self.session_factory, execution_id, broker=self.broker
        ).emit("execution_queued", payload)

    async def _fail_queue_rejected(self, execution_id: str) -> None:
        async with self.session_factory() as db:
            execution = await db.get(AgentExecution, execution_id)
            if execution is None:
                return
            if execution.status in {
                status.value for status in TERMINAL_EXECUTION_STATUSES
            }:
                return
            execution.status = ExecutionStatus.FAILED.value
            execution.error = "队列拒绝"
            execution.finished_at = _now()
            await db.commit()
        await ExecutionEventSink(
            self.session_factory, execution_id, broker=self.broker
        ).emit("execution_failed", {"error": "队列拒绝"})

    async def _resume_deferred(
        self, execution_id: str, deferred: _DeferredResume
    ) -> None:
        """Resume once the worker has stopped if the execution is still paused."""

        if _SHUTTING_DOWN:
            return
        async with _resume_lock(execution_id):
            async with self.session_factory() as db:
                repo = ExecutionRepository(db)
                execution = await repo.get_execution(execution_id)
                if execution is None or execution.status not in {
                    ExecutionStatus.RUNNING.value,
                    ExecutionStatus.WAITING_APPROVAL.value,
                }:
                    return
                if await repo.list_pending_approvals(execution_id):
                    return
                if _SHUTTING_DOWN:
                    return
                owner = await _load_owner_context(
                    db, execution.user_id, fallback=deferred.actor
                )
                await self._schedule(
                    execution_id,
                    owner,
                    mode="resume",
                    decision=deferred.decision,
                    interrupt_id=deferred.interrupt_id,
                    extra_iterations=deferred.extra_iterations,
                    extra_tokens=deferred.extra_tokens,
                )

    async def _execute_task(
        self,
        execution_id: str,
        actor: UserContext,
        *,
        mode: str,
        decision: dict[str, Any] | None,
        interrupt_id: str | None,
        extra_iterations: int | None = None,
        extra_tokens: int | None = None,
    ) -> None:
        async with self.session_factory() as db:
            worker = ExecutionService(
                db,
                agent_loader=self._agent_loader,
                tool_gateway=self._tool_gateway,
                model_gateway=self._model_gateway,
                skill_gateway=self._skill_gateway,
                knowledge_gateway=self._knowledge_gateway,
                broker=self.broker,
                session_factory=self.session_factory,
                checkpointer=self._checkpointer,
                task_gateway=self._task_gateway,
                verifier_gateway=self._verifier_gateway,
                environment_gateway=self._environment_gateway,
            )
            await worker._execute(
                execution_id,
                actor,
                mode=mode,
                decision=decision,
                interrupt_id=interrupt_id,
                extra_iterations=extra_iterations,
                extra_tokens=extra_tokens,
            )

    async def _execute(
        self,
        execution_id: str,
        actor: UserContext,
        *,
        mode: str,
        decision: dict[str, Any] | None = None,
        interrupt_id: str | None = None,
        extra_iterations: int | None = None,
        extra_tokens: int | None = None,
    ) -> None:
        execution = await self.repo.get_execution(execution_id)
        if execution is None:
            return
        if execution.status in {
            ExecutionStatus.COMPLETED.value,
            ExecutionStatus.CANCELLED.value,
        }:
            return
        if mode == "start" and execution.status not in {
            ExecutionStatus.PENDING.value,
            ExecutionStatus.QUEUED.value,
        }:
            return

        sink = ExecutionEventSink(self.session_factory, execution_id, broker=self.broker)
        try:
            await self._revalidate_agent_access(execution, actor)
        except Exception as exc:  # noqa: BLE001 - revoked access must not run
            logger.warning(
                "execution blocked by agent access revalidation",
                extra={"execution_id": execution_id, "error": str(exc)},
            )
            await self._ensure_failed(
                execution_id, f"agent access revoked: {exc}", sink
            )
            return

        execution.status = ExecutionStatus.RUNNING.value
        execution.error = None
        if execution.started_at is None:
            execution.started_at = _now()
        await self.db.commit()

        result: RuntimeResult | None = None
        try:
            if mode == "start":
                await sink.emit(
                    "execution_started",
                    {
                        "agent_id": execution.agent_id,
                        "agent_version": execution.agent_version,
                        "conversation_id": execution.conversation_id,
                        "input": execution.input_text,
                        "trace_id": execution.trace_id,
                    },
                )
            knowledge_scope_resolver = _personal_knowledge_scope_resolver(self.db)
            async with contextlib.AsyncExitStack() as stack:
                (
                    model_gateway,
                    tool_gateway,
                    loader,
                    skill_gateway,
                    knowledge_gateway,
                ) = await self._gateways(stack)
                history = await self._history(execution)
                workflow_snapshot = await self._workflow_snapshot_for(execution)
                snapshot: AgentSnapshot | None = None
                if workflow_snapshot is not None:
                    conversation_name = workflow_snapshot.workflow_name
                    from app.modules.workflow.executor import WorkflowRuntime
                    from app.modules.workspace.service import WorkspaceService

                    workspace = await WorkspaceService(
                        self.db
                    ).resolve_execution_workspace(actor, execution_id)
                    runtime = WorkflowRuntime(
                        model_gateway=model_gateway,
                        tool_gateway=tool_gateway,
                        knowledge_gateway=knowledge_gateway,
                        skill_gateway=skill_gateway,
                        agent_loader=loader,
                        sink=sink,
                        checkpointer=self._checkpointer,
                        workspace_path=workspace.path,
                        knowledge_scope_resolver=knowledge_scope_resolver,
                    )
                    if mode == "start":
                        result = await runtime.run(
                            execution_id=execution_id,
                            snapshot=workflow_snapshot,
                            user=actor,
                            input_text=execution.input_text,
                            variables=(execution.input_payload or {}).get("variables") or {},
                        )
                    else:
                        result = await runtime.resume(
                            execution_id=execution_id,
                            snapshot=workflow_snapshot,
                            user=actor,
                            decision=decision,
                            interrupt_id=interrupt_id,
                        )
                else:
                    snapshot = await self._pinned_agent_snapshot(
                        loader, execution.agent_id, execution.agent_version_id
                    )
                    snapshot = apply_model_override(
                        snapshot, (execution.input_payload or {}).get("model_config_id")
                    )
                    conversation_name = snapshot.agent_name
                    from app.modules.workspace.service import WorkspaceService

                    workspace = await WorkspaceService(
                        self.db
                    ).resolve_execution_workspace(actor, execution_id)
                    runtime = RuntimeService(
                        model_gateway=model_gateway,
                        tool_gateway=tool_gateway,
                        sink=sink,
                        skill_gateway=skill_gateway,
                        knowledge_gateway=knowledge_gateway,
                        checkpointer=self._checkpointer,
                        task_gateway=self._task_gateway or TaskService(self.db),
                        verifier_gateway=self._verifier_gateway or TaskVerifier(self.db),
                        environment_gateway=(
                            self._environment_gateway or ArtifactWorkspace(self.db)
                        ),
                        memory_gateway=MemoryService(self.session_factory),
                        artifact_image_loader=self._load_chat_image,
                        knowledge_scope_resolver=knowledge_scope_resolver,
                    )
                    if mode == "start":
                        result = await runtime.run(
                            execution_id=execution_id,
                            snapshot=snapshot,
                            user=actor,
                            history=history,
                            user_text=execution.input_text,
                            variables=(execution.input_payload or {}).get("variables") or {},
                            workspace_path=workspace.path,
                            workspace_writable=workspace.writable,
                            workspace_id=workspace.workspace_id,
                            workspace_personal=workspace.personal,
                            workspace_owner_id=workspace.owner_id,
                            artifact_ids=(execution.input_payload or {}).get(
                                "artifact_ids"
                            )
                            or [],
                        )
                    else:
                        result = await runtime.resume(
                            execution_id=execution_id,
                            user=actor,
                            snapshot=snapshot,
                            decision=decision,
                            interrupt_id=interrupt_id,
                            extra_iterations=extra_iterations,
                            extra_tokens=extra_tokens,
                            workspace_path=workspace.path,
                            workspace_writable=workspace.writable,
                            workspace_id=workspace.workspace_id,
                            workspace_personal=workspace.personal,
                            workspace_owner_id=workspace.owner_id,
                        )
            await self._apply_result(execution_id, result, sink)
            if result.status == "completed" and execution.conversation_id:
                # Memory extraction was already enqueued in the completion
                # transaction; the durable worker owns its retries/recovery.
                self._schedule_conversation_title(
                    execution_id=execution_id,
                    conversation_id=execution.conversation_id,
                    model_gateway=self._model_gateway,
                    model_config_id=(
                        snapshot.model.config_id if snapshot is not None else None
                    ),
                    agent_name=conversation_name,
                    current_input=str(
                        (execution.input_payload or {}).get("input") or ""
                    ),
                )
        except asyncio.CancelledError:
            # Release this worker's transaction before another session writes
            # the terminal status; otherwise SQLite cancels wait on the lock.
            await self.db.rollback()
            if result is not None and _SHUTTING_DOWN:
                # Shutdown cancelled us after the answer was produced. Finish
                # committing it instead of discarding it as a cancel; a user
                # cancellation still wins because it marks the row CANCELLED.
                await self._persist_result_after_shutdown_cancel(
                    execution_id, result, sink
                )
            else:
                await self._ensure_cancelled(execution_id)
            raise
        except Exception as exc:  # noqa: BLE001 - any crash marks the execution failed
            logger.exception("execution crashed", extra={"execution_id": execution_id})
            await self.db.rollback()
            await self._ensure_failed(execution_id, str(exc), sink)

    async def _persist_result_after_shutdown_cancel(
        self, execution_id: str, result: RuntimeResult, sink: ExecutionEventSink
    ) -> None:
        """Commit an already-produced result after shutdown cancellation."""

        try:
            execution = await self.repo.get_execution(execution_id)
            if execution is None:
                return
            await self.db.refresh(execution)
            if execution.status == ExecutionStatus.CANCELLED.value:
                return
            await self._apply_result(execution_id, result, sink)
        except Exception:  # noqa: BLE001 - never mask the cancellation
            logger.exception(
                "failed to persist result during shutdown",
                extra={"execution_id": execution_id},
            )
            await self._ensure_failed(
                execution_id, "failed to persist result during shutdown", sink
            )

    async def _gateways(
        self, stack: contextlib.AsyncExitStack
    ) -> tuple[ModelGateway, ToolGateway, AgentLoader, SkillGateway | None, KnowledgeGateway | None]:
        if (
            self._model_gateway
            and self._tool_gateway
            and self._agent_loader
            and self._skill_gateway
            and self._knowledge_gateway
        ):
            return (
                self._model_gateway,
                self._tool_gateway,
                self._agent_loader,
                self._skill_gateway,
                self._knowledge_gateway,
            )
        db = await stack.enter_async_context(self.session_factory())
        model_gateway = self._model_gateway or _model_service(db)
        tool_gateway = self._tool_gateway or SessionToolGateway(self.session_factory)
        loader = self._agent_loader or _agent_service(db)
        if self._skill_gateway is None:
            from app.modules.skill.service import SkillService

            skill_gateway = SkillService(db)
        else:
            skill_gateway = self._skill_gateway
        if self._knowledge_gateway is None:
            # The retrieval facade adds pinned index-generation diagnostics and
            # authorized keyword fallback; KnowledgeService remains the
            # document/CRUD owner used by validation and admin APIs.
            from app.modules.knowledge.retrieval import create_retrieval_service

            knowledge_gateway = create_retrieval_service(db)
        else:
            knowledge_gateway = self._knowledge_gateway
        return model_gateway, tool_gateway, loader, skill_gateway, knowledge_gateway

    def _workflow_service(self):
        from app.modules.workflow.service import WorkflowService

        return WorkflowService(self.db)

    async def _sync_workflow_execution(
        self,
        execution_id: str,
        status: str,
        *,
        output: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        execution = await self.repo.get_execution(execution_id)
        if execution is None or not execution.workflow_id:
            return
        try:
            await self._workflow_service().update_execution(
                execution_id,
                status=status,
                output=output,
                error=error,
                finished_at=_now()
                if status in {"completed", "failed", "cancelled"}
                else None,
            )
        except Exception:  # noqa: BLE001 - auxiliary execution index
            logger.exception("failed to update workflow execution")

    @staticmethod
    async def _pinned_agent_snapshot(
        loader: AgentLoader, agent_id: str, version_id: str
    ) -> AgentSnapshot:
        load_version = getattr(loader, "load_version", None)
        if version_id and callable(load_version):
            return await load_version(agent_id, version_id)
        return await loader.load_published(agent_id)

    async def _workflow_snapshot_for(self, execution: AgentExecution):
        if not execution.workflow_id:
            return None
        from app.modules.workflow.service import WorkflowService

        service = WorkflowService(self.db)
        if execution.workflow_version_id:
            return await service.load_version(
                execution.workflow_id, execution.workflow_version_id
            )
        return await service.load_published(execution.workflow_id)

    async def _history(self, execution: AgentExecution) -> list[ChatMessage]:
        if not execution.conversation_id:
            return []
        rows = await self.repo.list_messages(
            execution.conversation_id, before_execution_id=execution.id
        )
        history: list[ChatMessage] = []
        for row in rows:
            if row.role == "tool":
                continue
            history.append(
                ChatMessage(
                    role=row.role,  # type: ignore[arg-type]
                    content=row.content,
                    tool_calls=list(row.tool_calls or []),
                )
            )
        return history

    async def _extract_conversation_memory(
        self,
        *,
        execution_id: str,
        conversation_id: str,
        user_id: str,
        agent_id: str,
        user_text: str,
        assistant_text: str,
        model_gateway: ModelGateway | None,
        model_config_id: str | None,
        actor: UserContext,
        workspace_id: str | None,
    ) -> None:
        try:
            async with self.session_factory() as db:
                # Grants can be revoked while the background task waits: resolve
                # again right before the write and fail closed to an unscoped
                # memory row instead of trusting the id captured at submit time.
                from app.modules.workspace.service import WorkspaceService

                current = await WorkspaceService(db).resolve_execution_workspace(
                    actor, execution_id
                )
                effective_workspace_id = current.workspace_id
                if workspace_id and effective_workspace_id is None:
                    logger.info(
                        "memory workspace revoked before write; storing unscoped",
                        extra={"execution_id": execution_id},
                    )
                gateway = model_gateway or _model_service(db)
                await MemoryService(self.session_factory).extract_and_store(
                    user_id=user_id,
                    # An empty agent id is not a namespace: legacy workflow
                    # executions must use the unscoped (NULL) namespace instead
                    # of a second, invisible "agent:" bucket.
                    agent_id=agent_id or None,
                    conversation_id=conversation_id,
                    user_text=strip_attachment_markers(user_text),
                    assistant_text=strip_attachment_markers(assistant_text),
                    model_gateway=gateway,
                    model_config_id=model_config_id,
                    workspace_id=effective_workspace_id,
                    workspace_authorized=effective_workspace_id is not None,
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - background memory must not leak errors
            logger.exception(
                "conversation memory extraction failed",
                extra={"conversation_id": conversation_id},
            )

    def _schedule_conversation_title(
        self,
        *,
        execution_id: str,
        conversation_id: str,
        model_gateway: ModelGateway | None,
        model_config_id: str | None,
        agent_name: str,
        current_input: str,
    ) -> None:
        """Generate a summary title off the completion path."""

        if _SHUTTING_DOWN:
            return
        task = asyncio.create_task(
            self._generate_conversation_title(
                execution_id=execution_id,
                conversation_id=conversation_id,
                model_gateway=model_gateway,
                model_config_id=model_config_id,
                agent_name=agent_name,
                current_input=current_input,
            )
        )
        _TITLE_TASKS.add(task)
        task.add_done_callback(_title_task_done)

    async def _generate_conversation_title(
        self,
        *,
        execution_id: str,
        conversation_id: str,
        model_gateway: ModelGateway | None,
        model_config_id: str | None,
        agent_name: str,
        current_input: str,
    ) -> None:
        try:
            async with self.session_factory() as db:
                repo = ExecutionRepository(db)
                conversation = await repo.get_conversation(conversation_id)
                if conversation is None:
                    return
                placeholders = _title_placeholders(agent_name, current_input)
                if conversation.title not in placeholders:
                    return
                # Only the first successful assistant answer owns the title.
                first_execution_id = await db.scalar(
                    select(Message.execution_id)
                    .where(
                        Message.conversation_id == conversation_id,
                        Message.role == "assistant",
                    )
                    .order_by(Message.created_at.asc(), Message.id.asc())
                    .limit(1)
                )
                if first_execution_id != execution_id:
                    return
                rows = await repo.list_messages(conversation_id, limit=20)
                transcript = _title_transcript(rows)
                if not transcript:
                    return
                gateway = model_gateway or _model_service(db)
                try:
                    response = await asyncio.wait_for(
                        gateway.chat(
                            model_config_id=model_config_id,
                            messages=[
                                ChatMessage(
                                    role="system", content=_TITLE_SYSTEM_PROMPT
                                ),
                                ChatMessage(role="user", content=transcript),
                            ],
                            tools=[],
                            temperature=0.0,
                            max_tokens=_TITLE_MAX_TOKENS,
                            execution_id=execution_id,
                        ),
                        timeout=_TITLE_TIMEOUT_SECONDS,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - keep the fallback title
                    logger.warning(
                        "conversation title generation failed",
                        extra={
                            "execution_id": execution_id,
                            "conversation_id": conversation_id,
                        },
                    )
                    return
                title = _clean_title(response.message.content)
                if not title:
                    return
                # Re-check the placeholder in the UPDATE so a concurrent user
                # rename is never overwritten.
                await db.execute(
                    update(Conversation)
                    .where(
                        Conversation.id == conversation_id,
                        or_(
                            *(
                                Conversation.title == value
                                for value in placeholders
                            )
                        ),
                    )
                    .values(title=title)
                )
                await db.commit()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - background task must not leak errors
            logger.exception(
                "conversation title task failed",
                extra={
                    "execution_id": execution_id,
                    "conversation_id": conversation_id,
                },
            )

    async def _enqueue_memory_extract_job(
        self, execution: AgentExecution, result: RuntimeResult
    ) -> None:
        """Write the extraction job in the completion transaction (outbox).

        A job insert failure must not discard a finished answer; it is logged
        and the durable queue can be backfilled separately.  On success the job
        row and the assistant message commit atomically.
        """

        if not execution.conversation_id or not (result.output_text or "").strip():
            return
        payload = execution.input_payload if isinstance(execution.input_payload, dict) else {}
        model_config_id = payload.get("model_config_id") or payload.get(
            "agent_model_config_id"
        )
        try:
            await enqueue_outbox_job(
                self.db,
                user_id=execution.user_id,
                job_type=MEMORY_EXTRACT_JOB,
                resource_id=execution.id,
                payload={
                    "kind": CONVERSATION_EXTRACT_KIND,
                    "execution_id": execution.id,
                    "conversation_id": execution.conversation_id,
                    "model_config_id": model_config_id,
                    "attachments_temporary": attachments_are_temporary(payload),
                    "source_message_ids": (
                        [payload["user_message_id"]]
                        if payload.get("user_message_id")
                        else []
                    ),
                    "source_verified": True,
                },
                idempotency_key=build_job_key(
                    MEMORY_EXTRACT_JOB, execution.id, "v1"
                ),
                priority=150,
            )
        except Exception:  # noqa: BLE001 - the answer commit is authoritative
            logger.exception(
                "failed to enqueue conversation memory extract job",
                extra={"execution_id": execution.id},
            )

    async def _apply_result(
        self, execution_id: str, result: RuntimeResult, sink: ExecutionEventSink
    ) -> None:
        async with _execution_lock(execution_id):
            await self._apply_result_locked(execution_id, result, sink)

    async def _apply_result_locked(
        self, execution_id: str, result: RuntimeResult, sink: ExecutionEventSink
    ) -> None:
        execution = await self.repo.get_execution(execution_id)
        if execution is None:
            return
        await self.db.refresh(execution)
        if execution.status == ExecutionStatus.CANCELLED.value:
            return
        if execution.status == _RESULT_TO_EXECUTION_STATUS.get(result.status):
            # A shutdown cancellation re-applies a result whose commit already
            # landed; do not duplicate the assistant message or terminal event.
            return

        execution.token_usage = dict(result.usage or {})
        execution.output_payload = dict(result.output_payload or {})
        if result.output_text is not None:
            execution.output_text = result.output_text

        if result.status == "waiting_approval":
            execution.status = ExecutionStatus.WAITING_APPROVAL.value
            await self.db.commit()
            await self._sync_workflow_execution(
                execution_id, "waiting_approval"
            )
            return

        if result.status == "incomplete":
            # Budget exhausted with a usable partial answer. The run stays
            # resumable; the partial text is not appended to the conversation
            # because the checkpoint still owns that message.
            execution.status = ExecutionStatus.INCOMPLETE.value
            execution.output_text = result.output_text
            if result.error:
                execution.error = result.error
            execution.finished_at = _now()
            await self.db.commit()
            await self._sync_workflow_execution(
                execution_id,
                "failed",
                error=result.error or "execution stopped before producing a complete answer",
            )
            await sink.emit(
                "execution_incomplete",
                {
                    "status": execution.status,
                    "output": result.output_text,
                    "usage": result.usage,
                    "stop_reason": (result.output_payload or {}).get("stop_reason"),
                    "error": result.error,
                    "agent_id": execution.agent_id,
                    "agent_version": execution.agent_version,
                },
            )
            return

        if result.status == "completed":
            execution.status = ExecutionStatus.COMPLETED.value
            execution.finished_at = _now()
            if execution.conversation_id:
                assistant_message = await self.repo.add_message(
                    conversation_id=execution.conversation_id,
                    role="assistant",
                    content=result.output_text or "",
                    tool_calls=(result.output_payload or {}).get("tool_calls") or None,
                    execution_id=execution.id,
                )
                await self.repo.attach_artifacts_to_message(
                    execution.id, assistant_message.id
                )
            await self._enqueue_memory_extract_job(execution, result)
            await self.db.commit()
            wake_jobs()
            await self._sync_workflow_execution(
                execution_id,
                "completed",
                output={"text": execution.output_text, **(execution.output_payload or {})},
            )
            await sink.emit(
                "execution_completed",
                {
                    "status": execution.status,
                    "output": result.output_text,
                    "usage": result.usage,
                    "agent_id": execution.agent_id,
                    "agent_version": execution.agent_version,
                },
            )
            return

        execution.status = ExecutionStatus.FAILED.value
        execution.error = result.error or "执行失败"
        execution.finished_at = _now()
        await self.db.commit()
        await self._sync_workflow_execution(
            execution_id, "failed", error=execution.error
        )
        await sink.emit(
            "execution_failed",
            {
                "error": execution.error,
                "agent_id": execution.agent_id,
                "agent_version": execution.agent_version,
            },
        )

    async def _ensure_failed(
        self, execution_id: str, error: str, sink: ExecutionEventSink | None = None
    ) -> None:
        try:
            execution = await self.repo.get_execution(execution_id)
            if execution is None:
                return
            await self.db.refresh(execution)
            if execution.status in {
                ExecutionStatus.COMPLETED.value,
                ExecutionStatus.INCOMPLETE.value,
                ExecutionStatus.FAILED.value,
                ExecutionStatus.CANCELLED.value,
            }:
                return
            execution.status = ExecutionStatus.FAILED.value
            execution.error = error
            execution.finished_at = _now()
            await self.db.commit()
        except Exception:  # noqa: BLE001 - never mask the original failure
            await self.db.rollback()
            return
        sink = sink or ExecutionEventSink(self.session_factory, execution_id, broker=self.broker)
        await sink.emit("execution_failed", {"error": error})

    async def _ensure_cancelled(self, execution_id: str) -> None:
        try:
            execution = await self.repo.get_execution(execution_id)
            if execution is None:
                return
            await self.db.refresh(execution)
            if execution.status == ExecutionStatus.CANCELLED.value:
                return
            if execution.status in {
                ExecutionStatus.COMPLETED.value,
                ExecutionStatus.INCOMPLETE.value,
                ExecutionStatus.FAILED.value,
            }:
                return
            execution.status = ExecutionStatus.CANCELLED.value
            execution.finished_at = _now()
            await self.db.commit()
        except Exception:  # noqa: BLE001
            await self.db.rollback()
            return
        await ExecutionEventSink(self.session_factory, execution_id, broker=self.broker).emit(
            "execution_cancelled", {"reason": "任务已取消"}
        )

    # -------------------------------------------------------------------- test

    async def wait_for_terminal(self, execution_id: str, *, timeout: float = 30.0) -> str:
        """Poll until the execution reaches a terminal status (used by tests/workers)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        terminal = {status.value for status in TERMINAL_EXECUTION_STATUSES}
        while loop.time() < deadline:
            async with self.session_factory() as db:
                execution = await db.get(AgentExecution, execution_id)
                if execution is not None and execution.status in terminal:
                    return execution.status
            await asyncio.sleep(0.05)
        raise ExecutionError(f"执行 {execution_id} 未在 {timeout} 秒内完成")


def start_executions() -> None:
    """Re-open scheduling on process startup (also used by tests)."""

    global _SHUTTING_DOWN
    _SHUTTING_DOWN = False
    configure_scheduler(None)
    _cancel_all_queue_timers()
    _DEFERRED_RESUMES.clear()


async def shutdown_executions(timeout: float = 5.0) -> None:
    """Cancel in-flight executions and wait for their cleanup before shutdown.

    Without this, closing the checkpointer under a running worker can leave a
    database transaction open; the next startup then stalls on the write lock.
    The wait is bounded: a handler that swallows cancellation must not block
    process exit forever.
    """

    global _SHUTTING_DOWN
    _SHUTTING_DOWN = True
    await get_scheduler().cancel_all()
    _cancel_all_queue_timers()
    best_effort = [
        task
        for task in _TITLE_TASKS
        if not task.done() and not task.cancelling()
    ]
    for task in best_effort:
        task.cancel()
    if best_effort:
        await asyncio.wait(best_effort, timeout=1.0)
    tasks = [
        task
        for task in _TASKS.values()
        if not task.done() and not task.cancelling()
    ]
    tasks.extend(
        task
        for task in _RESUME_DRAINS
        if not task.done() and not task.cancelling()
    )
    for task in tasks:
        task.cancel()
    if tasks:
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            logger.error(
                "execution task ignored cancellation during shutdown",
                extra={"task": task.get_name()},
            )
    _TASKS.clear()
    _RESUME_DRAINS.clear()
    _TITLE_TASKS.clear()
    _DEFERRED_RESUMES.clear()


__all__ = ["ExecutionService", "shutdown_executions", "start_executions"]
