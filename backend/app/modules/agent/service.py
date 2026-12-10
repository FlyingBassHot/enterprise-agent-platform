from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import AgentSnapshot, SkillContext, ToolDescriptor, UserContext
from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.ids import new_id
from app.core.policy import effective_token_budget
from app.modules.agent.models import Agent, AgentVersion, UserAgentPermission
from app.modules.agent.repository import AgentRepository
from app.modules.agent.schemas import (
    AgentAccessOut,
    AgentConfig,
    AgentCreate,
    AgentLimits,
    AgentOut,
    AgentPublishOptions,
    AgentSkillPreview,
    AgentSystemPreview,
    AgentUpdate,
    AgentValidationResult,
    AgentVersionOut,
    AvailableAgentOut,
)
from app.modules.permission.service import PermissionService
from app.modules.runtime.platform_prompt import (
    PLATFORM_KERNEL_PROMPT,
    PLATFORM_KERNEL_VERSION,
)

ToolCatalog = Callable[[Sequence[str], UserContext], Awaitable[Sequence[ToolDescriptor]]]

# Roles an agent snapshot may gate on. Snapshots published before this
# narrowing may still name developer/viewer/operator/approver; they are legacy
# and need a republish migration instead of being silently honoured.
AGENT_ALLOWED_ROLES = frozenset({"admin", "user"})


class AgentService:
    def __init__(self, db: AsyncSession, *, tool_catalog: ToolCatalog | None = None) -> None:
        self.db = db
        self.repo = AgentRepository(db)
        self._tool_catalog: ToolCatalog = tool_catalog or self._default_tool_catalog

    # -------------------------------------------------------------------- CRUD

    async def list_agents(self, actor: UserContext) -> list[AgentOut]:
        await PermissionService(self.db).require_permission(actor, "agents:read")
        return [await self._agent_out(agent) for agent in await self.repo.list_agents()]

    async def get_agent(self, agent_id: str, actor: UserContext) -> AgentOut:
        await PermissionService(self.db).require_permission(actor, "agents:read")
        agent = await self._get_agent_or_404(agent_id)
        return await self._agent_out(agent)

    async def create_agent(self, payload: AgentCreate, actor: UserContext) -> AgentOut:
        await PermissionService(self.db).require_permission(actor, "agents:write")
        if await self.repo.get_agent_by_name(payload.name):
            raise ConflictError("Agent name already exists")
        agent = Agent(
            name=payload.name,
            description=payload.description,
            display_name=payload.display_name,
            avatar=payload.avatar,
            status="draft",
            owner_id=actor.user_id,
            draft_config=payload.config.model_dump(mode="json"),
        )
        self.db.add(agent)
        await self.db.commit()
        await self.db.refresh(agent)
        return await self._agent_out(agent)

    async def update_agent(
        self, agent_id: str, payload: AgentUpdate, actor: UserContext
    ) -> AgentOut:
        agent = await self._get_authorized(agent_id, actor, "agents:write", "write")
        if payload.name is not None and payload.name != agent.name:
            if await self.repo.get_agent_by_name(payload.name):
                raise ConflictError("Agent name already exists")
            agent.name = payload.name
        if payload.description is not None:
            agent.description = payload.description
        if payload.display_name is not None:
            agent.display_name = payload.display_name
        if payload.avatar is not None:
            agent.avatar = payload.avatar
        if payload.config is not None:
            agent.draft_config = payload.config.model_dump(mode="json")
        await self.db.commit()
        await self.db.refresh(agent)
        return await self._agent_out(agent)

    async def delete_agent(self, agent_id: str, actor: UserContext) -> None:
        agent = await self._get_authorized(agent_id, actor, "agents:write", "write")
        await self.db.delete(agent)
        await self.db.commit()

    # ---------------------------------------------------------------- lifecycle

    async def validate(self, agent_id: str, actor: UserContext) -> AgentValidationResult:
        await PermissionService(self.db).require_permission(actor, "agents:read")
        agent = await self._get_agent_or_404(agent_id)
        result, _, _ = await self._collect_validation(agent, actor)
        return result

    async def publish(
        self, agent_id: str, actor: UserContext, options: AgentPublishOptions | None = None
    ) -> AgentOut:
        return await self.publish_options(agent_id, actor, options)

    async def publish_options(
        self, agent_id: str, actor: UserContext, options: AgentPublishOptions | None = None
    ) -> AgentOut:
        agent = await self._get_authorized(agent_id, actor, "agents:publish", "publish")
        result, tool_descriptors, skill_contexts = await self._collect_validation(agent, actor)
        if not result.valid:
            raise ValidationError(
                "Agent configuration is invalid",
                details={"errors": result.errors, "warnings": result.warnings},
            )
        config = AgentConfig.model_validate(agent.draft_config)
        resolved = await self._prompt_service().resolve(
            config.prompt.prompt_id, config.prompt.version_id, config.prompt.variables
        )
        tool_versions = {
            descriptor.name: descriptor.version for descriptor in tool_descriptors
        }
        workflow_snapshot = None
        if config.execution.mode in {"workflow", "hybrid"}:
            from app.modules.workflow.service import WorkflowService

            workflow_snapshot = await WorkflowService(self.db).validate_agent_binding(
                config.execution.workflow_id, actor  # type: ignore[arg-type]
            )
        now = datetime.now(UTC)
        platform_token_budget = get_settings().execution_token_budget
        agent_token_budget = config.execution.token_budget
        version_number = await self.repo.next_version_number(agent.id)
        version_id = new_id()
        snapshot = AgentSnapshot(
            agent_id=agent.id,
            agent_name=agent.name,
            version_id=version_id,
            version=version_number,
            owner_id=agent.owner_id,
            mode=config.execution.mode,
            strategy=config.execution.strategy,
            plan_max_steps=config.execution.plan_max_steps,
            model=(
                {
                    "config_id": config.model.config_id,
                    "temperature": config.model.temperature,
                    "top_p": config.model.top_p,
                    "thinking_level": config.model.thinking_level,
                    "thinking_budget_tokens": config.model.thinking_budget_tokens,
                }
                if config.model is not None
                else {}
            ),
            system_prompt=resolved.system_prompt,
            task_prompt=resolved.task_prompt,
            tool_instructions=resolved.tool_instructions,
            prompt_variables=dict(config.prompt.variables),
            tool_names=list(tool_versions),
            tool_versions=tool_versions,
            skill_names=list(config.skill_names),
            skill_versions={
                context.name: context.version_id
                for context in skill_contexts
                if context.version_id
            },
            knowledge_base_ids=list(config.knowledge_base_ids),
            # Static bindings are legacy metadata only. The runtime resolves the
            # authenticated user's personal library at execution time, so a
            # fresh Agent must not lose retrieval merely because it has no
            # static knowledge_base_ids.
            retrieval_enabled=bool(config.retrieval.enabled),
            retrieval_top_k=config.retrieval.top_k,
            max_iterations=config.execution.max_iterations,
            timeout_seconds=config.execution.timeout_seconds,
            approval_risk_levels=list(config.execution.approval_risk_levels),
            verification_enabled=config.execution.verification.enabled,
            verification_require_plan_completion=(
                config.execution.verification.require_plan_completion
            ),
            verification_require_citations=config.execution.verification.require_citations,
            verification_max_retries=config.execution.verification.max_retries,
            token_budget=effective_token_budget(
                platform_token_budget,
                agent_token_budget,
            ),
            token_budget_auto=not (
                int(platform_token_budget or 0) > 0
                or int(agent_token_budget or 0) > 0
            ),
            workflow_id=(
                workflow_snapshot.workflow_id if workflow_snapshot else None
            ),
            workflow_version_id=(
                workflow_snapshot.version_id if workflow_snapshot else None
            ),
            required_permissions=list(config.permissions.required_permissions),
            allowed_roles=list(config.permissions.allowed_roles),
            metadata=dict(config.metadata),
        )

        version = AgentVersion(
            id=version_id,
            agent_id=agent.id,
            version=version_number,
            config=config.model_dump(mode="json"),
            snapshot=snapshot.model_dump(mode="json"),
            status="published",
            published_by=actor.user_id,
            published_at=now,
        )
        self.db.add(version)
        await self._skill_service().sync_agent_bindings(agent.id, skill_contexts, actor)
        if options is not None:
            if options.visibility is not None:
                agent.visibility = options.visibility
            if options.max_concurrency is not None:
                agent.max_concurrency = options.max_concurrency
            if options.max_queue_size is not None:
                agent.max_queue_size = options.max_queue_size
        agent.status = "published"
        agent.current_version_id = version_id
        agent.published_at = now
        await self.db.commit()
        await self.db.refresh(agent)
        return await self._agent_out(agent)

    async def unpublish(self, agent_id: str, actor: UserContext) -> AgentOut:
        agent = await self._get_authorized(agent_id, actor, "agents:publish", "publish")
        agent.status = "draft"
        agent.published_at = None
        await self.db.commit()
        await self.db.refresh(agent)
        return await self._agent_out(agent)

    async def set_limits(
        self, agent_id: str, limits: AgentLimits, actor: UserContext
    ) -> AgentOut:
        agent = await self._get_authorized(agent_id, actor, "agents:publish", "publish")
        agent.max_concurrency = limits.max_concurrency
        agent.max_queue_size = limits.max_queue_size
        await self.db.commit()
        await self.db.refresh(agent)
        return await self._agent_out(agent)

    # -------------------------------------------------------------------- access

    async def list_access(self, agent_id: str, actor: UserContext) -> list[AgentAccessOut]:
        agent = await self._get_authorized(agent_id, actor, "agents:publish", "publish")
        return [
            AgentAccessOut.model_validate(grant) for grant in await self.repo.list_grants(agent.id)
        ]

    async def grant_access(
        self, agent_id: str, user_id: str, actor: UserContext
    ) -> AgentAccessOut:
        agent = await self._get_authorized(agent_id, actor, "agents:publish", "publish")
        target = await PermissionService(self.db).repo.get_user(user_id)
        if target is None:
            raise NotFoundError("User not found")
        grant = await self.repo.get_grant(agent.id, target.id)
        if grant is None:
            grant = UserAgentPermission(agent_id=agent.id, user_id=target.id)
            self.db.add(grant)
        grant.granted_by = actor.user_id
        await self.db.commit()
        await self.db.refresh(grant)
        return AgentAccessOut.model_validate(grant)

    async def revoke_access(self, agent_id: str, user_id: str, actor: UserContext) -> None:
        agent = await self._get_authorized(agent_id, actor, "agents:publish", "publish")
        grant = await self.repo.get_grant(agent.id, user_id)
        if grant is None:
            return
        await self.db.delete(grant)
        await self.db.commit()

    async def disable(self, agent_id: str, actor: UserContext) -> AgentOut:
        agent = await self._get_authorized(agent_id, actor, "agents:publish", "publish")
        agent.status = "disabled"
        await self.db.commit()
        await self.db.refresh(agent)
        return await self._agent_out(agent)

    async def list_versions(self, agent_id: str, actor: UserContext) -> list[AgentVersionOut]:
        await PermissionService(self.db).require_permission(actor, "agents:read")
        await self._get_agent_or_404(agent_id)
        return [
            AgentVersionOut.model_validate(version)
            for version in await self.repo.list_versions(agent_id)
        ]

    async def system_preview(self, agent_id: str, actor: UserContext) -> AgentSystemPreview:
        """Compose the S0 + developer system message preview from the draft config.

        This is a composition preview only: it does not execute the agent, call
        tools, or resolve runtime capabilities.
        """

        agent = await self._get_authorized(agent_id, actor, "agents:read", "read")
        prompt_error: str | None = None
        config: AgentConfig | None
        try:
            config = AgentConfig.model_validate(agent.draft_config)
        except PydanticValidationError as exc:
            config = None
            prompt_error = "Agent draft config is invalid: " + "; ".join(
                f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                for item in exc.errors()
            )

        resolved = None
        if config is not None:
            try:
                resolved = await self._prompt_service().resolve(
                    config.prompt.prompt_id,
                    config.prompt.version_id,
                    config.prompt.variables,
                )
            except AppError as exc:
                prompt_error = exc.message

        skills: list[AgentSkillPreview] = []
        if config is not None and config.skill_names:
            by_name = {}
            try:
                by_name = {
                    skill.name: skill
                    for skill in await self._skill_service().list_skills(actor)
                }
            except AppError:
                by_name = {}
            for name in config.skill_names:
                found = by_name.get(name)
                skills.append(
                    AgentSkillPreview(
                        name=name,
                        version=found.current_version if found is not None else None,
                        declared_version=found.version if found is not None else None,
                        available=found is not None,
                    )
                )

        return AgentSystemPreview(
            agent_id=agent.id,
            notice=(
                "组成预览：按当前已保存的草稿配置拼接平台内核 S0 与开发者 Prompt 层，"
                "不代表一次实时执行，也不包含运行时按需发现的能力、工具结果或审批状态。"
            ),
            kernel_version=PLATFORM_KERNEL_VERSION,
            kernel_prompt=PLATFORM_KERNEL_PROMPT,
            prompt_available=resolved is not None,
            prompt_error=prompt_error,
            prompt_id=config.prompt.prompt_id if config is not None else None,
            prompt_version_id=resolved.version_id if resolved is not None else None,
            prompt_version=resolved.version if resolved is not None else None,
            system_prompt=resolved.system_prompt if resolved is not None else "",
            task_prompt=resolved.task_prompt if resolved is not None else "",
            tool_instructions=resolved.tool_instructions if resolved is not None else "",
            skills=skills,
            compiled_preview=self._compose_system_preview(
                resolved.system_prompt if resolved is not None else None,
                resolved.task_prompt if resolved is not None else None,
                resolved.tool_instructions if resolved is not None else None,
            ),
        )

    @staticmethod
    def _compose_system_preview(
        system_prompt: str | None,
        task_prompt: str | None,
        tool_instructions: str | None,
    ) -> str:
        preview = PLATFORM_KERNEL_PROMPT
        if system_prompt is None:
            return preview
        sections = (
            ("## 开发者系统指令（System Prompt）", system_prompt),
            ("## 当前任务指令（Task Prompt）", task_prompt or ""),
            ("## 工具使用说明（Tool Instructions）", tool_instructions or ""),
        )
        body = "\n\n".join(
            f"{heading}\n\n{content if content else '（未配置）'}"
            for heading, content in sections
        )
        return f"{preview}\n{body}\n"

    # ------------------------------------------------------------------- loader

    async def load_version(self, agent_id: str, version_id: str) -> AgentSnapshot:
        agent = await self._get_agent_or_404(agent_id)
        version = await self.repo.get_version(version_id)
        if version is None or version.agent_id != agent.id:
            raise NotFoundError("Agent version not found")
        return AgentSnapshot.model_validate(version.snapshot)

    async def load_published(self, agent_id: str) -> AgentSnapshot:
        agent = await self._get_agent_or_404(agent_id)
        if agent.status != "published":
            raise ConflictError(f"Agent {agent.name} is not published (status={agent.status})")
        if not agent.current_version_id:
            raise ConflictError(f"Agent {agent.name} has no published version")
        version = await self.repo.get_version(agent.current_version_id)
        if version is None:
            raise ConflictError("Published agent version is missing")
        return AgentSnapshot.model_validate(version.snapshot)

    # ----------------------------------------------------------------- workspace

    @staticmethod
    def require_snapshot_access(actor: UserContext, snapshot: AgentSnapshot) -> None:
        """Enforce the permissions / roles captured in the published snapshot."""

        if snapshot.required_permissions:
            missing = [code for code in snapshot.required_permissions if not actor.has(code)]
            if missing:
                raise PermissionDeniedError(
                    f"Missing agent required permission: {', '.join(missing)}"
                )
        allowed = set(snapshot.allowed_roles)
        if not allowed:
            return
        if allowed - AGENT_ALLOWED_ROLES:
            # Legacy snapshot: its retired role names no longer describe a
            # supported audience. Fail closed to admin-only until republished;
            # never widen the gate to whatever role happens to match.
            if "admin" not in actor.roles:
                raise PermissionDeniedError(
                    "Agent snapshot uses retired roles; only admins may use it"
                )
            return
        if not allowed.intersection(actor.roles):
            raise PermissionDeniedError("Your role is not allowed to use this agent")

    async def _published_snapshot(self, agent: Agent) -> AgentSnapshot | None:
        if agent.status != "published" or not agent.current_version_id:
            return None
        version = await self.repo.get_version(agent.current_version_id)
        if version is None or version.agent_id != agent.id:
            return None
        return AgentSnapshot.model_validate(version.snapshot)

    def _has_user_access(
        self, agent: Agent, actor: UserContext, granted: set[str]
    ) -> bool:
        """Published agents visible to the actor through publishing rules."""

        if agent.status != "published" or not agent.current_version_id:
            return False
        if agent.owner_id == actor.user_id:
            return True
        if agent.visibility == "all":
            return True
        return agent.id in granted

    async def list_usable(self, actor: UserContext) -> list[tuple[Agent, AgentSnapshot]]:
        """Published agents the actor may use (publishing rules + snapshot permissions)."""

        granted = await self.repo.granted_agent_ids(actor.user_id)
        usable: list[tuple[Agent, AgentSnapshot]] = []
        for agent in await self.repo.list_agents():
            if not self._has_user_access(agent, actor, granted):
                continue
            snapshot = await self._published_snapshot(agent)
            if snapshot is None:
                continue
            try:
                self.require_snapshot_access(actor, snapshot)
            except PermissionDeniedError:
                continue
            usable.append((agent, snapshot))
        return usable

    async def load_usable_agent(
        self,
        agent_id: str,
        actor: UserContext,
        *,
        disabled_is_conflict: bool = False,
    ) -> tuple[Agent, AgentSnapshot]:
        agent = await self._get_agent_or_404(agent_id)
        if disabled_is_conflict and agent.status == "disabled":
            raise ConflictError(f"Agent {agent.name} is disabled")
        snapshot = await self._published_snapshot(agent)
        if snapshot is None:
            raise NotFoundError("Agent is not published or has no current version")
        granted = await self.repo.granted_agent_ids(actor.user_id)
        if not self._has_user_access(agent, actor, granted):
            raise PermissionDeniedError(f"No access to agent {agent.id}")
        self.require_snapshot_access(actor, snapshot)
        return agent, snapshot

    async def list_available(self, actor: UserContext) -> list[AvailableAgentOut]:
        """Ordinary-user catalogue: published agents the actor may use."""

        await PermissionService(self.db).require_permission(actor, "executions:read")
        return [
            AvailableAgentOut(
                id=agent.id,
                display_name=agent.display_name,
                name=agent.name,
                description=agent.description,
                avatar=agent.avatar,
                status=agent.status,
                max_concurrency=agent.max_concurrency,
                max_queue_size=agent.max_queue_size,
                published_at=agent.published_at,
                current_version=snapshot.version,
            )
            for agent, snapshot in await self.list_usable(actor)
        ]

    # -------------------------------------------------------------------- helpers

    async def _collect_validation(
        self, agent: Agent, actor: UserContext
    ) -> tuple[AgentValidationResult, Sequence[ToolDescriptor], list[SkillContext]]:
        errors: list[str] = []
        warnings: list[str] = []
        try:
            config = AgentConfig.model_validate(agent.draft_config)
        except PydanticValidationError as exc:
            for item in exc.errors():
                location = ".".join(str(part) for part in item["loc"])
                errors.append(f"{location}: {item['msg']}")
            return AgentValidationResult(valid=False, errors=errors, warnings=warnings), [], []

        skills: list[SkillContext] = []
        if config.skill_names:
            try:
                skills = await self._skill_service().resolve_publish_skills(config.skill_names, actor)
            except AppError as exc:
                errors.append(f"Skills: {exc.message}")
        required_tools = [name for skill in skills for name in skill.required_tools]
        tool_names = list(dict.fromkeys([*config.tools, *required_tools]))
        descriptors: Sequence[ToolDescriptor] = []

        if config.model is not None:
            model_service = self._model_service()
            try:
                await model_service.resolve(config.model.config_id)
            except AppError as exc:
                errors.append(f"Model configuration: {exc.message}")
            else:
                if tool_names:
                    try:
                        supports_tools = await model_service.supports_tools(
                            config.model.config_id
                        )
                    except AppError as exc:
                        errors.append(f"Model tool support: {exc.message}")
                    else:
                        if not supports_tools:
                            errors.append("Selected model does not support tool calls")
        else:
            warnings.append(
                "Agent has no model binding; users must select a model per conversation"
            )

        prompt_service = self._prompt_service()
        try:
            prompt = await prompt_service.get_prompt(config.prompt.prompt_id)
        except AppError as exc:
            errors.append(f"Prompt: {exc.message}")
        else:
            if prompt.current_version < 1:
                errors.append("Prompt has no published version")
            try:
                await prompt_service.resolve(
                    config.prompt.prompt_id,
                    config.prompt.version_id,
                    config.prompt.variables,
                )
            except AppError as exc:
                errors.append(f"Prompt: {exc.message}")

        if tool_names:
            try:
                descriptors = await self._tool_catalog(tool_names, actor)
            except AppError as exc:
                errors.append(f"Tools: {exc.message}")
            else:
                found = {descriptor.name for descriptor in descriptors}
                missing = [name for name in tool_names if name not in found]
                if missing:
                    errors.append(
                        "Tools unavailable or not permitted: " + ", ".join(missing)
                    )
                disabled = sorted(
                    descriptor.name for descriptor in descriptors if not descriptor.enabled
                )
                if disabled:
                    errors.append("Tools disabled: " + ", ".join(disabled))

        if config.execution.mode in {"workflow", "hybrid"}:
            if not config.execution.workflow_id:
                errors.append("Execution mode requires a workflow_id")
            else:
                try:
                    from app.modules.workflow.service import WorkflowService

                    await WorkflowService(self.db).validate_agent_binding(
                        config.execution.workflow_id, actor
                    )
                except AppError as exc:
                    errors.append(f"Workflow: {exc.message}")
        elif config.execution.workflow_id:
            errors.append("workflow_id is only allowed for workflow/hybrid mode")

        if config.knowledge_base_ids:
            try:
                from app.modules.knowledge.service import KnowledgeService

                await KnowledgeService(self.db).validate_bindings(
                    config.knowledge_base_ids, actor
                )
            except AppError as exc:
                errors.append(f"Knowledge: {exc.message}")
        elif config.retrieval.enabled:
            warnings.append(
                "Retrieval is enabled; the authenticated user's personal knowledge base "
                "will be used at execution time"
            )

        permission_service = PermissionService(self.db)
        known_permissions = {
            permission.code for permission in await permission_service.repo.list_permissions()
        }
        unknown_permissions = sorted(
            set(config.permissions.required_permissions) - known_permissions
        )
        if unknown_permissions:
            errors.append("Unknown permissions: " + ", ".join(unknown_permissions))
        unsupported_roles = sorted(
            set(config.permissions.allowed_roles) - AGENT_ALLOWED_ROLES
        )
        if unsupported_roles:
            errors.append(
                "allowed_roles only supports admin/user: "
                + ", ".join(unsupported_roles)
            )

        result = AgentValidationResult(valid=not errors, errors=errors, warnings=warnings)
        return result, descriptors, skills

    async def _get_agent_or_404(self, agent_id: str) -> Agent:
        agent = await self.repo.get_agent(agent_id)
        if agent is None:
            raise NotFoundError("Agent not found")
        return agent

    async def _get_authorized(
        self, agent_id: str, actor: UserContext, code: str, action: str
    ) -> Agent:
        permission_service = PermissionService(self.db)
        await permission_service.require_permission(actor, code)
        agent = await self._get_agent_or_404(agent_id)
        if not await permission_service.can_access_resource(
            actor,
            resource_type="agent",
            resource_id=agent.id,
            action=action,
            owner_id=agent.owner_id,
        ):
            raise PermissionDeniedError(f"No {action} access to agent {agent.id}")
        return agent

    async def _agent_out(self, agent: Agent) -> AgentOut:
        current_version: int | None = None
        if agent.current_version_id:
            version = await self.repo.get_version(agent.current_version_id)
            current_version = version.version if version else None
        return AgentOut(
            id=agent.id,
            name=agent.name,
            description=agent.description,
            display_name=agent.display_name,
            avatar=agent.avatar,
            status=agent.status,
            owner_id=agent.owner_id,
            visibility=agent.visibility,
            max_concurrency=agent.max_concurrency,
            max_queue_size=agent.max_queue_size,
            draft_config=AgentConfig.model_validate(agent.draft_config),
            current_version_id=agent.current_version_id,
            current_version=current_version,
            published_at=agent.published_at,
            created_at=agent.created_at,
            updated_at=agent.updated_at,
        )

    def _model_service(self):  # noqa: ANN202
        from app.modules.model.service import ModelService

        return ModelService(self.db)

    def _workflow_service(self):  # noqa: ANN202
        from app.modules.workflow.service import WorkflowService

        return WorkflowService(self.db)

    def _knowledge_service(self):  # noqa: ANN202
        from app.modules.knowledge.service import KnowledgeService

        return KnowledgeService(self.db)

    def _skill_service(self):  # noqa: ANN202
        from app.modules.skill.service import SkillService

        return SkillService(self.db)

    def _prompt_service(self):  # noqa: ANN202
        from app.modules.prompt.service import PromptService

        return PromptService(self.db)

    async def _default_tool_catalog(
        self, names: Sequence[str], actor: UserContext
    ) -> Sequence[ToolDescriptor]:
        from app.modules.tool.service import ToolService

        return await ToolService(self.db).describe(list(names), actor)
