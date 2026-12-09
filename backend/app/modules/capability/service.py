"""Lazy platform capability discovery.

Nothing in this module runs during application startup or before a model asks
for capabilities. ``CapabilityService.query`` is invoked by the
``platform_capabilities`` control tool, resolves only the requested providers,
and returns bounded structured facts.
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.contracts import AgentSnapshot, UserContext, apply_model_override
from app.modules.agent.models import Agent, AgentVersion
from app.modules.execution.models import AgentExecution
from app.modules.knowledge.models import KnowledgeBase
from app.modules.memory.models import UserMemory
from app.modules.model.models import ModelConfig, ModelProvider
from app.modules.skill.models import Skill
from app.modules.tool.builtin import BASELINE_TOOL_NAMES
from app.modules.tool.models import Tool
from app.modules.tool.registry import native_registry


class CapabilityCategory(StrEnum):
    DOCUMENT = "document"
    TOOL = "tool"
    SKILL = "skill"
    KNOWLEDGE = "knowledge"
    WORKSPACE = "workspace"
    RUNTIME = "runtime"
    MODEL = "model"
    MEMORY = "memory"


class CapabilityStatus(StrEnum):
    AVAILABLE = "available"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


class CapabilityHealth(BaseModel):
    """Result of a lazy runtime probe; computed on demand, never at startup."""

    status: CapabilityStatus
    probe: str
    detail: str = ""


class CapabilityDescriptor(BaseModel):
    id: str
    category: CapabilityCategory
    title: str
    description: str = ""
    status: CapabilityStatus
    scope: str = "platform"
    constraints: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    usage: str = ""
    source: str = ""
    version: str = "1.0.0"
    dependencies: list[str] = Field(default_factory=list)
    required_permissions: list[str] = Field(default_factory=list)
    approval_policy: str = "none"
    health: CapabilityHealth | None = None


class CapabilityResponse(BaseModel):
    observed_at: str
    category: CapabilityCategory | None = None
    query: str | None = None
    capabilities: list[CapabilityDescriptor] = Field(default_factory=list)
    categories: list[dict[str, Any]] = Field(default_factory=list)
    provider_errors: dict[str, str] = Field(default_factory=dict)
    truncated: bool = False


class CapabilityManifestResponse(BaseModel):
    generated_at: str
    manifest_version: str = "1"
    capabilities: list[CapabilityDescriptor] = Field(default_factory=list)
    provider_errors: dict[str, str] = Field(default_factory=dict)


CAPABILITY_MANIFEST_VERSION = "1"


@dataclass(frozen=True, slots=True)
class _Plan:
    version: str = "1.0.0"
    dependencies: tuple[str, ...] = ()
    required_permissions: tuple[str, ...] = ("tools:read",)
    approval_policy: str = "none"


_PLAN: dict[str, _Plan] = {
    "document.parsing": _Plan(dependencies=("artifact.storage",)),
    "document.pdf_ocr": _Plan(dependencies=("artifact.storage", "binary.tesseract", "binary.pdftoppm")),
    "runtime.browser": _Plan(
        version="1.1.0",
        dependencies=("binary.chromium", "binary.chromedriver", "settings.browser_enabled"),
        required_permissions=("tools:execute",),
        approval_policy="user_approval",
    ),
    "runtime.code_sandbox": _Plan(
        version="1.1.0",
        dependencies=("binary.docker", "settings.sandbox_enabled"),
        required_permissions=("tools:execute",),
        approval_policy="user_approval",
    ),
    "runtime.web_search": _Plan(
        dependencies=("settings.search_url",),
        required_permissions=("tools:execute",),
    ),
    "runtime.web_fetch": _Plan(
        dependencies=("settings.web_fetch_allowed_hosts",),
        required_permissions=("tools:execute",),
    ),
    "knowledge.retrieval": _Plan(
        dependencies=("knowledge.repository", "agent.retrieval_enabled"),
        required_permissions=("knowledge:read",),
    ),
    "workspace.current": _Plan(
        dependencies=("execution.workspace",),
        required_permissions=("tools:execute",),
    ),
    "model.tool_calling": _Plan(
        dependencies=("model.config", "model.provider", "model.supports_tools"),
        required_permissions=("models:read",),
    ),
    "model.runtime": _Plan(
        dependencies=("model.config",),
        required_permissions=("models:read",),
    ),
    "model.current": _Plan(
        dependencies=("model.config", "model.provider"),
        required_permissions=("models:read",),
    ),
    "memory.long_term": _Plan(dependencies=("memory.store",)),
}

_PLAN_BY_PREFIX: dict[str, _Plan] = {
    "tool": _Plan(
        dependencies=("tool.registry",),
        required_permissions=("tools:execute",),
        approval_policy="runtime_policy",
    ),
    "skill": _Plan(
        dependencies=("skill.repository",),
        required_permissions=("skills:read",),
    ),
    "knowledge": _Plan(
        dependencies=("knowledge.repository",),
        required_permissions=("knowledge:read",),
    ),
    "workspace": _Plan(
        dependencies=("execution.workspace",),
        required_permissions=("tools:execute",),
    ),
    "model": _Plan(
        dependencies=("model.config",),
        required_permissions=("models:read",),
    ),
    "memory": _Plan(dependencies=("memory.store",)),
}


def _plan_for(capability_id: str) -> _Plan:
    plan = _PLAN.get(capability_id)
    if plan is not None:
        return plan
    return _PLAN_BY_PREFIX.get(capability_id.split(".", 1)[0], _Plan())


@dataclass(frozen=True, slots=True)
class CapabilityContext:
    user: UserContext
    agent: AgentSnapshot | None
    execution_id: str | None
    workspace_path: str | None
    workspace_writable: bool
    settings: Settings
    db: AsyncSession


class CapabilityProvider(Protocol):
    category: CapabilityCategory

    async def resolve(self, ctx: CapabilityContext) -> list[CapabilityDescriptor]: ...


def _status(available: bool, *, degraded: bool = False) -> CapabilityStatus:
    if available:
        return CapabilityStatus.AVAILABLE
    return CapabilityStatus.DEGRADED if degraded else CapabilityStatus.UNAVAILABLE


def _descriptor(**kwargs: Any) -> CapabilityDescriptor:
    plan = _plan_for(kwargs["id"])
    kwargs.setdefault("version", plan.version)
    kwargs.setdefault("dependencies", list(plan.dependencies))
    kwargs.setdefault("required_permissions", list(plan.required_permissions))
    kwargs.setdefault("approval_policy", plan.approval_policy)
    return CapabilityDescriptor(**kwargs)


def _health(
    status: CapabilityStatus, probe: str, detail: str = ""
) -> CapabilityHealth:
    return CapabilityHealth(status=status, probe=probe, detail=detail)


def _binaries(*names: str) -> dict[str, bool]:
    return {name: shutil.which(name) is not None for name in names}


class DocumentCapabilityProvider:
    category = CapabilityCategory.DOCUMENT

    async def resolve(self, ctx: CapabilityContext) -> list[CapabilityDescriptor]:
        formats = [
            "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx",
            "odt", "ods", "odp", "rtf", "txt", "md", "csv",
            "png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff",
        ]
        binaries = _binaries("tesseract", "pdftoppm")
        has_binaries = binaries["tesseract"] and binaries["pdftoppm"]
        if not ctx.settings.ocr_enabled:
            ocr_status, ocr_reason = CapabilityStatus.UNAVAILABLE, "OCR 已被平台配置关闭。"
        elif not has_binaries:
            ocr_status, ocr_reason = (
                CapabilityStatus.DEGRADED,
                "OCR 已启用，但运行环境缺少 tesseract 或 pdftoppm。",
            )
        else:
            ocr_status, ocr_reason = CapabilityStatus.AVAILABLE, ""
        ocr_health = _health(
            ocr_status,
            "settings.ocr_enabled+tesseract+pdftoppm",
            ocr_reason or f"binaries={binaries}",
        )
        return [
            _descriptor(
                id="document.parsing",
                category=self.category,
                title="PDF / Office 文档解析",
                description="读取上传附件中的文本、页码、章节、工作表或幻灯片。",
                status=CapabilityStatus.AVAILABLE,
                constraints={"formats": formats},
                usage="上传附件后调用 platform_read_artifact 或 platform_parse_artifact。",
                source="settings",
            ),
            _descriptor(
                id="document.pdf_ocr",
                category=self.category,
                title="扫描 PDF OCR",
                description="对没有文本层的扫描/图片型 PDF 自动渲染并识别文字。",
                status=ocr_status,
                constraints={
                    "languages": ctx.settings.ocr_languages,
                    "max_pages": ctx.settings.ocr_max_pages,
                    "dpi": ctx.settings.ocr_dpi,
                },
                reason=ocr_reason,
                usage="读取扫描 PDF 时自动尝试；结果中会标记 ocr=true。",
                source="settings+runtime_probe",
                health=ocr_health,
            ),
        ]


class RuntimeCapabilityProvider:
    category = CapabilityCategory.RUNTIME

    async def resolve(self, ctx: CapabilityContext) -> list[CapabilityDescriptor]:
        settings = ctx.settings
        browser_binaries = _binaries(
            "chromium",
            "chromium-browser",
            "google-chrome",
            "google-chrome-stable",
            "chromedriver",
        )
        browser_binary = any(
            browser_binaries[name]
            for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")
        )
        if not settings.browser_enabled:
            browser_status, browser_reason = CapabilityStatus.UNAVAILABLE, "浏览器自动化已关闭。"
        elif not browser_binary or not browser_binaries["chromedriver"]:
            browser_status, browser_reason = (
                CapabilityStatus.DEGRADED,
                "未找到 Chromium 或匹配的 ChromeDriver。",
            )
        else:
            browser_status, browser_reason = CapabilityStatus.AVAILABLE, ""
        docker = bool(shutil.which("docker"))
        if not settings.sandbox_enabled:
            sandbox_status, sandbox_reason = CapabilityStatus.UNAVAILABLE, "代码沙箱已关闭。"
        elif not docker:
            sandbox_status, sandbox_reason = CapabilityStatus.DEGRADED, "未找到 Docker。"
        else:
            sandbox_status, sandbox_reason = CapabilityStatus.AVAILABLE, ""
        search_status = _status(bool(settings.search_url))
        search_reason = "" if settings.search_url else "未配置搜索服务地址。"
        return [
            _descriptor(
                id="runtime.browser",
                category=self.category,
                title="浏览器自动化",
                description="导航、点击、填写和抽取网页内容。",
                status=browser_status,
                constraints={"timeout_seconds": settings.browser_timeout_seconds},
                reason=browser_reason,
                usage="调用 platform_browser；高风险动作需要审批。",
                source="settings+runtime_probe",
                health=_health(
                    browser_status,
                    "settings.browser_enabled+chromium+chromedriver",
                    browser_reason or f"binaries={browser_binaries}",
                ),
            ),
            _descriptor(
                id="runtime.code_sandbox",
                category=self.category,
                title="代码沙箱",
                description="在隔离容器中运行 Python/JavaScript 代码。",
                status=sandbox_status,
                constraints={
                    "image": settings.sandbox_image,
                    "timeout_seconds": settings.sandbox_timeout_seconds,
                },
                reason=sandbox_reason,
                usage="调用 platform_run_code。",
                source="settings+runtime_probe",
                health=_health(
                    sandbox_status,
                    "settings.sandbox_enabled+docker",
                    sandbox_reason or f"docker={docker}",
                ),
            ),
            _descriptor(
                id="runtime.web_search",
                category=self.category,
                title="Web 搜索",
                description="通过已配置的搜索服务检索公开网页。",
                status=search_status,
                reason=search_reason,
                usage="调用 platform_web_search。",
                source="settings",
                health=_health(
                    search_status,
                    "settings.search_url",
                    search_reason or "搜索服务地址已配置。",
                ),
            ),
            _descriptor(
                id="runtime.web_fetch",
                category=self.category,
                title="网页读取",
                description="读取公开网页并抽取正文，受地址安全检查约束。",
                status=CapabilityStatus.AVAILABLE,
                constraints={
                    "allowed_hosts": list(settings.web_fetch_allowed_hosts),
                    "max_chars": settings.web_fetch_max_chars,
                },
                usage="调用 platform_web_fetch。",
                source="settings",
            ),
        ]


class ToolCapabilityProvider:
    category = CapabilityCategory.TOOL

    async def resolve(self, ctx: CapabilityContext) -> list[CapabilityDescriptor]:
        snapshot = ctx.agent
        names = list(
            dict.fromkeys(
                [
                    *BASELINE_TOOL_NAMES,
                    *(snapshot.tool_names if snapshot else []),
                ]
            )
        )
        result = await ctx.db.scalars(select(Tool).where(Tool.name.in_(names)))
        rows = {tool.name: tool for tool in result.all()}
        capabilities: list[CapabilityDescriptor] = []
        for name in names:
            row = rows.get(name)
            entry = native_registry.get(name)
            enabled = bool(row.enabled) if row is not None else entry is not None
            description = (
                row.description if row is not None
                else entry.descriptor.description if entry is not None
                else ""
            )
            version = (
                row.version if row is not None
                else entry.descriptor.version if entry is not None
                else ""
            )
            capabilities.append(
                _descriptor(
                    id=f"tool.{name}",
                    category=self.category,
                    title=name,
                    description=(description or "")[:240],
                    status=_status(enabled),
                    scope="platform" if name in BASELINE_TOOL_NAMES else "agent",
                    constraints={"version": version},
                    reason="" if enabled else "工具未启用或未注册。",
                    usage="按工具 Schema 调用。",
                    source="agent_snapshot+registry",
                )
            )
        return capabilities


class SkillCapabilityProvider:
    category = CapabilityCategory.SKILL

    async def resolve(self, ctx: CapabilityContext) -> list[CapabilityDescriptor]:
        bound = list(ctx.agent.skill_names) if ctx.agent else []
        rows = {}
        if bound:
            result = await ctx.db.scalars(select(Skill).where(Skill.name.in_(bound)))
            rows = {skill.name: skill for skill in result.all()}
        capabilities = [
            _descriptor(
                id=f"skill.{name}",
                category=self.category,
                title=name,
                description=(rows[name].description if name in rows else "")[:240],
                status=_status(bool(name in rows and rows[name].enabled)),
                scope="agent",
                constraints={"version": rows[name].current_version if name in rows else 0},
                reason="" if name in rows and rows[name].enabled else "Skill 未启用或不可用。",
                usage="运行时按渐进层级注入。",
                source="agent_snapshot+skill_repository",
            )
            for name in bound
        ]
        enabled_count = await ctx.db.scalar(
            select(func.count()).select_from(Skill).where(Skill.enabled.is_(True))
        )
        capabilities.append(
            _descriptor(
                id="skill.registry",
                category=self.category,
                title="Skill 仓库",
                description="平台已安装并启用的 Skill；仅绑定的 Skill 会进入当前 Agent。",
                status=_status(bool(enabled_count)),
                constraints={
                    "enabled_count": int(enabled_count or 0),
                    "bound_count": len(bound),
                },
                reason="" if enabled_count else "平台没有已启用的 Skill。",
                usage="在 Agent 配置中绑定 Skill。",
                source="database",
            )
        )
        return capabilities


class KnowledgeCapabilityProvider:
    category = CapabilityCategory.KNOWLEDGE

    async def resolve(self, ctx: CapabilityContext) -> list[CapabilityDescriptor]:
        """Describe keyword-only retrieval availability without old bindings.

        The runtime always resolves the authenticated user's personal library;
        legacy snapshot ids are neither authority nor metadata.  Never return
        knowledge-base names/ids here: this descriptor may be shown to a model.
        """

        agent = ctx.agent
        enabled = bool(agent and agent.retrieval_enabled)
        personal = await ctx.db.scalar(
            select(KnowledgeBase.id)
            .where(
                KnowledgeBase.owner_id == ctx.user.user_id,
                KnowledgeBase.is_personal.is_(True),
                KnowledgeBase.status == "active",
            )
            .limit(1)
        )
        reason = ""
        if agent is None:
            reason = "当前执行没有 Agent 快照。"
        elif not enabled:
            reason = "当前 Agent 已关闭知识检索。"
        return [
            _descriptor(
                id="knowledge.retrieval",
                category=self.category,
                title="知识库检索",
                description="从当前认证用户的个人知识库检索片段并注入 [K#] 引用。",
                status=_status(enabled),
                scope="agent",
                constraints={
                    # Boolean only: never leak another owner's base name/id.
                    "personal_library": bool(personal),
                    "top_k": agent.retrieval_top_k if agent else 0,
                },
                reason=reason,
                usage="直接提问；运行时按认证用户动态检索个人库并生成引用。",
                source="agent_snapshot+personal_knowledge_repository",
            )
        ]


class WorkspaceCapabilityProvider:
    category = CapabilityCategory.WORKSPACE

    async def resolve(self, ctx: CapabilityContext) -> list[CapabilityDescriptor]:
        return [
            _descriptor(
                id="workspace.current",
                category=self.category,
                title="当前工作区",
                description="当前执行绑定工作区中的文本文件读写能力。",
                status=_status(bool(ctx.workspace_path)),
                scope="execution",
                constraints={"writable": ctx.workspace_writable},
                reason="" if ctx.workspace_path else "当前执行没有绑定工作区。",
                usage="使用 platform_list_files / platform_read_file 等工具。",
                source="execution_context",
            )
        ]


class ModelCapabilityProvider:
    category = CapabilityCategory.MODEL

    async def resolve(self, ctx: CapabilityContext) -> list[CapabilityDescriptor]:
        config_id = ctx.agent.model.config_id if ctx.agent else None
        config = await ctx.db.get(ModelConfig, config_id) if config_id else None
        if config is None:
            reason = "当前执行没有可解析的模型配置。"
            probe = "model_config+model_provider+supports_tools"
            return [
                _descriptor(
                    id="model.current",
                    category=self.category,
                    title="当前模型",
                    description="本次执行实际调用的模型配置与供应商。",
                    status=CapabilityStatus.UNAVAILABLE,
                    reason=reason,
                    usage="由管理员配置模型 Provider。",
                    source="execution_model",
                    health=_health(CapabilityStatus.UNAVAILABLE, probe, reason),
                ),
                _descriptor(
                    id="model.runtime",
                    category=self.category,
                    title="模型运行时",
                    status=CapabilityStatus.UNAVAILABLE,
                    reason=reason,
                    usage="由管理员配置模型 Provider。",
                    source="execution_model",
                    health=_health(CapabilityStatus.UNAVAILABLE, probe, reason),
                ),
                _descriptor(
                    id="model.tool_calling",
                    category=self.category,
                    title="模型工具调用",
                    description="当前模型是否支持工具调用。",
                    status=CapabilityStatus.UNAVAILABLE,
                    reason=reason,
                    usage="由管理员配置支持工具调用的模型。",
                    source="execution_model",
                    health=_health(CapabilityStatus.UNAVAILABLE, probe, reason),
                ),
            ]
        provider = await ctx.db.get(ModelProvider, config.provider_id)
        capabilities = dict(config.capabilities or {})
        available = bool(
            config.enabled
            and provider is not None
            and provider.enabled
            and capabilities.get("supports_tools", True)
        )
        reason = "" if available else "模型配置或 Provider 未启用，或模型不支持工具调用。"
        return [
            _descriptor(
                id="model.current",
                category=self.category,
                title="当前模型",
                description="本次执行实际调用的模型配置与供应商。",
                status=_status(available),
                constraints={
                    "config_id": config.id,
                    "model": config.model_name,
                    "provider": provider.name if provider else "",
                    "provider_type": provider.provider_type if provider else "",
                    "context_window": capabilities.get("context_window"),
                    "supports_tools": bool(capabilities.get("supports_tools", True)),
                },
                reason=reason,
                usage="每次执行按用户选择的模型配置解析；未选择时使用 Agent 默认模型。",
                source="execution_model+model_repository",
                health=_health(
                    _status(available),
                    "model_config+model_provider",
                    reason or "模型配置与 Provider 均可用。",
                ),
            ),
            _descriptor(
                id="model.tool_calling",
                category=self.category,
                title="模型工具调用",
                description="当前模型是否支持工具调用。",
                status=_status(available),
                constraints={
                    "model": config.model_name,
                    "provider": provider.name if provider else "",
                    "capabilities": capabilities,
                },
                reason=reason,
                usage="运行时自动使用。",
                source="execution_model+model_repository",
                health=_health(
                    _status(available),
                    "model_config+model_provider+supports_tools",
                    reason or "模型配置与 Provider 均可用，且支持工具调用。",
                ),
            ),
        ]


class MemoryCapabilityProvider:
    category = CapabilityCategory.MEMORY

    async def resolve(self, ctx: CapabilityContext) -> list[CapabilityDescriptor]:
        count = await ctx.db.scalar(
            select(func.count()).select_from(UserMemory).where(
                UserMemory.user_id == ctx.user.user_id
            )
        )
        return [
            _descriptor(
                id="memory.long_term",
                category=self.category,
                title="长期记忆",
                description="自动抽取并注入跨对话的用户事实、偏好和目标。",
                status=CapabilityStatus.AVAILABLE,
                constraints={"stored_facts": int(count or 0)},
                usage="运行时自动注入；无需手动调用。",
                source="runtime",
            )
        ]


_PROVIDERS: tuple[CapabilityProvider, ...] = (
    DocumentCapabilityProvider(),
    RuntimeCapabilityProvider(),
    ToolCapabilityProvider(),
    SkillCapabilityProvider(),
    KnowledgeCapabilityProvider(),
    WorkspaceCapabilityProvider(),
    ModelCapabilityProvider(),
    MemoryCapabilityProvider(),
)


async def _load_snapshot(
    db: AsyncSession, execution_id: str | None, agent_id: str | None
) -> AgentSnapshot | None:
    if execution_id:
        execution = await db.get(AgentExecution, execution_id)
        if execution is not None:
            version = await db.get(AgentVersion, execution.agent_version_id)
            if version is not None:
                snapshot = AgentSnapshot.model_validate(version.snapshot)
                # Capabilities describe the model this execution actually
                # runs, not the model pinned on the Agent version.
                return apply_model_override(
                    snapshot,
                    (execution.input_payload or {}).get("model_config_id"),
                )
            agent_id = agent_id or execution.agent_id
    if agent_id:
        agent = await db.get(Agent, agent_id)
        if agent is not None and agent.current_version_id:
            version = await db.get(AgentVersion, agent.current_version_id)
            if version is not None:
                return AgentSnapshot.model_validate(version.snapshot)
    return None


def _matches(query: str, item: CapabilityDescriptor) -> bool:
    terms: list[str] = []
    for token in query.casefold().split():
        terms.append(token)
        # Chinese queries usually have no spaces; two-character bigrams keep
        # keyword filtering useful without matching on single characters.
        if len(token) > 2 and any("\u4e00" <= ch <= "\u9fff" for ch in token):
            terms.extend(token[index : index + 2] for index in range(len(token) - 1))
    haystack = " ".join(
        [item.id, item.title, item.description, item.reason, item.usage, str(item.constraints)]
    ).casefold()
    return any(term in haystack for term in terms)


async def _resolve_providers(
    providers: tuple[CapabilityProvider, ...], context: CapabilityContext
) -> tuple[list[CapabilityDescriptor], dict[str, str]]:
    async def run(
        provider: CapabilityProvider,
    ) -> tuple[CapabilityCategory, list[CapabilityDescriptor] | Exception]:
        try:
            return provider.category, await provider.resolve(context)
        except Exception as exc:  # noqa: BLE001 - one provider must not break all
            return provider.category, exc

    resolved = await asyncio.gather(*(run(provider) for provider in providers))
    capabilities: list[CapabilityDescriptor] = []
    errors: dict[str, str] = {}
    for provider_category, result in resolved:
        if isinstance(result, Exception):
            errors[provider_category.value] = f"{type(result).__name__}: {result}"
        else:
            capabilities.extend(result)
    return capabilities, errors


class CapabilityService:
    """Resolve capabilities only when the model explicitly asks for them."""

    def __init__(
        self,
        db: AsyncSession,
        *,
        providers: tuple[CapabilityProvider, ...] = _PROVIDERS,
        settings: Settings | None = None,
    ) -> None:
        self.db = db
        self.providers = providers
        self.settings = settings or get_settings()

    def _context(
        self,
        *,
        user: UserContext,
        agent: AgentSnapshot | None,
        execution_id: str | None,
        workspace_path: str | None,
        workspace_writable: bool,
    ) -> CapabilityContext:
        return CapabilityContext(
            user=user,
            agent=agent,
            execution_id=execution_id,
            workspace_path=workspace_path,
            workspace_writable=workspace_writable,
            settings=self.settings,
            db=self.db,
        )

    async def manifest(self, *, user: UserContext) -> dict[str, Any]:
        """Stable metadata for every registered capability, resolved lazily."""
        context = self._context(
            user=user,
            agent=None,
            execution_id=None,
            workspace_path=None,
            workspace_writable=False,
        )
        capabilities, errors = await _resolve_providers(self.providers, context)
        capabilities.sort(key=lambda item: (item.category.value, item.id))
        return CapabilityManifestResponse(
            generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
            manifest_version=CAPABILITY_MANIFEST_VERSION,
            capabilities=capabilities,
            provider_errors=errors,
        ).model_dump(mode="json")

    async def query(
        self,
        *,
        user: UserContext,
        execution_id: str | None = None,
        agent_id: str | None = None,
        workspace_path: str | None = None,
        workspace_writable: bool = False,
        category: str | None = None,
        query: str | None = None,
        include_unavailable: bool = True,
        limit: int = 20,
    ) -> dict[str, Any]:
        requested = CapabilityCategory(category) if category else None
        search = " ".join((query or "").split()) or None
        limit = max(1, min(50, int(limit)))
        snapshot = await _load_snapshot(self.db, execution_id, agent_id)
        context = self._context(
            user=user,
            agent=snapshot,
            execution_id=execution_id,
            workspace_path=workspace_path,
            workspace_writable=workspace_writable,
        )
        selected = tuple(
            provider
            for provider in self.providers
            if requested is None or provider.category is requested
        )
        capabilities, errors = await _resolve_providers(selected, context)
        observed_at = datetime.now(UTC).isoformat(timespec="seconds")
        if requested is None and search is None:
            summaries: dict[str, dict[str, Any]] = {}
            for item in capabilities:
                summary = summaries.setdefault(
                    item.category.value,
                    {"category": item.category.value, "count": 0, "available": 0, "degraded": 0, "unavailable": 0},
                )
                summary["count"] += 1
                summary[item.status.value] += 1
            return CapabilityResponse(
                observed_at=observed_at,
                categories=sorted(summaries.values(), key=lambda item: item["category"]),
                provider_errors=errors,
            ).model_dump(mode="json")
        if search is not None:
            capabilities = [item for item in capabilities if _matches(search, item)]
        if not include_unavailable:
            capabilities = [
                item for item in capabilities if item.status is not CapabilityStatus.UNAVAILABLE
            ]
        capabilities.sort(key=lambda item: (item.category.value, item.id))
        truncated = len(capabilities) > limit
        return CapabilityResponse(
            observed_at=observed_at,
            category=requested,
            query=search,
            capabilities=capabilities[:limit],
            provider_errors=errors,
            truncated=truncated,
        ).model_dump(mode="json")


__all__ = ["CapabilityService"]
