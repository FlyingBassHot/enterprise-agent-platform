"""Artifact manager: validation, generation, storage, metadata and events.

The manager is deliberately independent from skills and MCP. Every Agent gets
``create_artifact`` through the native baseline tool registry, and the model
only ever supplies validated JSON content, never code.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.contracts import ToolContext
from app.core.exceptions import ToolError
from app.core.ids import new_id
from app.core.logging import get_logger
from app.infrastructure.database.session import get_session_factory
from app.infrastructure.storage.local import LocalFileStorage, get_storage
from app.modules.execution.events import ExecutionEventSink, get_broker
from app.modules.execution.generators import (
    FORMAT_EXTENSIONS,
    FORMAT_MIME_TYPES,
    ArtifactValidationError,
    generate_artifact,
    sanitize_filename,
    validate_content,
)
from app.modules.execution.models import AgentExecution, Artifact
from app.modules.execution.repository import ExecutionRepository

logger = get_logger(__name__)

STATUS_PENDING = "pending"
STATUS_GENERATING = "generating"
STATUS_READY = "ready"
STATUS_FAILED = "failed"

_MB = 1024 * 1024


async def storage_limit_bytes(
    db: AsyncSession,
    owner_id: str,
    *,
    settings: Any = None,
) -> int:
    """Effective per-user storage limit, capped by the platform setting.

    ``effective_quota_bytes`` resolves the explicit ``users.storage_quota_bytes``
    override (falling back to the setting). A zero means unlimited; the
    platform default also acts as a safety cap when both values are set.
    """

    from app.modules.permission.quota import effective_quota_bytes

    effective = await effective_quota_bytes(db, owner_id)
    runtime_settings = settings or get_settings()
    settings_limit = int(max(0.0, float(runtime_settings.user_storage_quota_mb)) * _MB)
    if not settings_limit:
        return effective
    if not effective:
        return 0
    return min(effective, settings_limit)


def quota_mb_label(quota_bytes: int) -> str:
    return f"{quota_bytes / _MB:.1f}"


def preview_url(artifact_id: str) -> str:
    return f"/api/v1/artifacts/{artifact_id}/preview"


def download_url(artifact_id: str) -> str:
    return f"/api/v1/artifacts/{artifact_id}/download"


def friendly_generation_error(raw: str) -> str:
    """Turn environment-level renderer failures into actionable text."""

    lowered = raw.lower()
    if "cannot open shared object file" in lowered or "libtiff" in lowered:
        return (
            "PDF 生成依赖库缺失（Pillow/libtiff 原生库不完整）。"
            "请重新构建并部署后端镜像，确认 pillow.libs 已打包；"
            f"原始错误：{raw}"
        )
    if "no space left" in lowered:
        return f"生成文件失败：磁盘空间不足。原始错误：{raw}"
    if isinstance(raw, str) and "生成文件超过" in raw:
        return raw
    return f"文件生成失败：{raw}"


def artifact_payload(artifact: Artifact) -> dict[str, Any]:
    return {
        "id": artifact.id,
        "artifact_id": artifact.id,
        "conversation_id": artifact.conversation_id,
        "execution_id": artifact.execution_id,
        "message_id": artifact.message_id,
        "filename": artifact.filename,
        "format": artifact.format,
        "mime_type": artifact.content_type,
        "content_type": artifact.content_type,
        "version": artifact.version,
        "status": artifact.status,
        "size": artifact.size,
        "checksum": artifact.checksum,
        "error": artifact.error,
        "preview_url": preview_url(artifact.id),
        "download_url": download_url(artifact.id),
        "created_at": artifact.created_at.isoformat() if artifact.created_at else None,
    }


class ArtifactManager:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        storage: LocalFileStorage | None = None,
    ) -> None:
        self.session_factory = session_factory or get_session_factory()
        self.storage = storage or get_storage()
        self.broker = get_broker()

    async def _emit(self, execution_id: str | None, event_type: str, payload: dict[str, Any]) -> None:
        if not execution_id:
            return
        try:
            await ExecutionEventSink(
                self.session_factory, execution_id, broker=self.broker
            ).emit(event_type, payload)
        except Exception:  # noqa: BLE001 - metadata stays authoritative
            logger.exception(
                "failed to emit artifact event",
                extra={"execution_id": execution_id, "event": event_type},
            )

    async def _mark_failed(
        self,
        *,
        artifact_id: str,
        execution_id: str,
        format: str,
        temp_key: str,
        message: str,
    ) -> None:
        try:
            await self.storage.delete(temp_key)
        except Exception:  # noqa: BLE001 - cleanup is best effort
            logger.exception(
                "failed to delete artifact temp file",
                extra={"artifact_id": artifact_id, "temp_key": temp_key},
            )
        async with self.session_factory() as db:
            repo = ExecutionRepository(db)
            row = await repo.get_artifact(artifact_id)
            if row is not None:
                row.status = STATUS_FAILED
                row.error = message[:2000]
                await db.commit()
                failed = artifact_payload(row)
            else:
                failed = {"id": artifact_id, "status": STATUS_FAILED, "error": message}
        await self._emit(
            execution_id,
            "artifact_failed",
            {
                "id": artifact_id,
                "execution_id": execution_id,
                "conversation_id": failed.get("conversation_id"),
                "format": format,
                "status": STATUS_FAILED,
                "error": message,
            },
        )

    async def create_from_tool(
        self,
        ctx: ToolContext,
        *,
        filename: str,
        format: str,
        content: dict[str, Any],
    ) -> dict[str, Any]:
        settings = get_settings()
        if not ctx.execution_id:
            raise ToolError(
                "create_artifact 只能在 Agent 执行过程中调用；当前没有执行上下文"
            )
        if format not in FORMAT_MIME_TYPES:
            raise ToolError(
                f"不支持的文件格式 {format!r}；可选：{', '.join(FORMAT_MIME_TYPES)}"
            )
        display_name = sanitize_filename(filename, format)

        async with self.session_factory() as db:
            execution = await db.get(AgentExecution, ctx.execution_id)
            if execution is None:
                raise ToolError("执行记录不存在，无法创建文件")
            if execution.user_id != ctx.user.user_id:
                from app.modules.permission.service import PermissionService

                await PermissionService(db).require_resource_access(
                    ctx.user,
                    resource_type="execution",
                    resource_id=execution.id,
                    action="write",
                    owner_id=execution.user_id,
                )
            execution_id = execution.id
            repo = ExecutionRepository(db)
            existing = None
            if ctx.tool_call_id:
                existing = await repo.find_generated_artifact(
                    execution_id, ctx.tool_call_id
                )
                # Ready, pending and in-flight calls are returned as-is. Failed
                # attempts are retried in place below so one tool call always
                # maps to exactly one artifact row with a stable id/preview URL.
                if existing is not None and existing.status != STATUS_FAILED:
                    return artifact_payload(existing)

            extension = FORMAT_EXTENSIONS[format]
            if existing is None:
                artifact = Artifact(
                    id=new_id(),
                    owner_id=ctx.user.user_id,
                    filename=display_name,
                    content_type=FORMAT_MIME_TYPES[format],
                    size=0,
                    storage_key="",
                    conversation_id=execution.conversation_id,
                    format=format,
                    status=STATUS_GENERATING,
                    version=1,
                    execution_id=execution_id,
                    tool_call_id=ctx.tool_call_id,
                    tenant_id=ctx.user.tenant_id or "default",
                    agent_id=ctx.agent_id or execution.agent_id or None,
                )
                await repo.create_artifact(artifact)
            else:
                artifact = existing
                artifact.filename = display_name
                artifact.content_type = FORMAT_MIME_TYPES[format]
                artifact.size = 0
                artifact.storage_key = ""
                artifact.format = format
                artifact.status = STATUS_GENERATING
                artifact.version = artifact.version or 1
                artifact.conversation_id = execution.conversation_id
                artifact.checksum = None
                artifact.error = None
                artifact.tenant_id = ctx.user.tenant_id or "default"
                artifact.agent_id = ctx.agent_id or execution.agent_id or None
            await db.commit()
            await db.refresh(artifact)
            artifact_id = artifact.id
            created_payload = {
                "id": artifact.id,
                "execution_id": execution_id,
                "conversation_id": artifact.conversation_id,
                "filename": artifact.filename,
                "format": artifact.format,
                "status": artifact.status,
            }
        await self._emit(execution_id, "artifact_created", created_payload)

        temp_key = f"artifacts/.tmp/{artifact_id}{extension}.part"
        final_key = f"artifacts/{artifact_id}{extension}"
        try:
            validate_content(format, content)
            generated = await asyncio.wait_for(
                asyncio.to_thread(generate_artifact, format, content),
                timeout=max(1, int(settings.artifact_generation_timeout_seconds)),
            )
            max_bytes = max(1, int(settings.artifact_max_mb)) * 1024 * 1024
            if len(generated.data) > max_bytes:
                raise ArtifactValidationError(
                    f"生成文件超过 {settings.artifact_max_mb} MB 限制"
                )
            if not generated.data:
                raise ArtifactValidationError("生成文件为空")
            async with self.session_factory() as db:
                repo = ExecutionRepository(db)
                current = await repo.sum_artifact_size(ctx.user.user_id)
                quota_bytes = await storage_limit_bytes(
                    db, ctx.user.user_id, settings=settings
                )
                if quota_bytes and current + len(generated.data) > quota_bytes:
                    raise ArtifactValidationError(
                        f"附件存储配额已满（实际配额 {quota_mb_label(quota_bytes)} MB）"
                    )
            await self.storage.put(temp_key, generated.data, generated.mime_type)
            stored_size = len(generated.data)
            if hasattr(self.storage, "promote"):
                await self.storage.promote(temp_key, final_key)  # type: ignore[attr-defined]
            else:
                await self.storage.put(final_key, generated.data, generated.mime_type)
                await self.storage.delete(temp_key)
            checksum = hashlib.sha256(generated.data).hexdigest()
            async with self.session_factory() as db:
                repo = ExecutionRepository(db)
                row = await repo.get_artifact(artifact_id)
                if row is None:
                    raise ArtifactValidationError("文件记录在生成期间被删除")
                row.storage_key = final_key
                row.content_type = generated.mime_type
                row.size = stored_size
                row.checksum = checksum
                row.status = STATUS_READY
                row.error = None
                await db.commit()
                await db.refresh(row)
                payload = artifact_payload(row)
            await self._emit(execution_id, "artifact_completed", payload)
            return payload
        except asyncio.CancelledError:
            # A cancelled execution must not leave a forever-'generating' row
            # or a stray temp file behind.
            await self._mark_failed(
                artifact_id=artifact_id,
                execution_id=execution_id,
                format=format,
                temp_key=temp_key,
                message="文件生成已取消",
            )
            raise
        except Exception as exc:  # noqa: BLE001 - cleanup and mark failed
            message = (
                str(exc)
                if isinstance(exc, ToolError)
                else friendly_generation_error(str(exc))
            )
            await self._mark_failed(
                artifact_id=artifact_id,
                execution_id=execution_id,
                format=format,
                temp_key=temp_key,
                message=message,
            )
            raise ToolError(message) from exc


__all__ = [
    "ArtifactManager",
    "STATUS_FAILED",
    "STATUS_GENERATING",
    "STATUS_PENDING",
    "STATUS_READY",
    "artifact_payload",
    "download_url",
    "preview_url",
    "quota_mb_label",
    "storage_limit_bytes",
]
