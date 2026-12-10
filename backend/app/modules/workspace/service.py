"""Agent-scoped workspace: usable agents, conversations, runs, tasks, files."""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.ids import new_id
from app.modules.agent.models import Agent
from app.modules.agent.repository import AgentRepository
from app.modules.agent.service import AgentService
from app.modules.audit_log.service import AuditService
from app.modules.execution.models import Artifact
from app.modules.execution.repository import ExecutionRepository
from app.modules.execution.schemas import (
    ConversationBranchOut,
    ConversationOut,
    ExecutionOut,
    MessageOut,
    TaskOut,
)
from app.modules.files.paths import normalize_relative, safe_entry, safe_target
from app.modules.files.service import FilesService
from app.modules.permission.service import PermissionService
from app.modules.workspace.models import (
    FILE_ROOT_KIND_PERSONAL,
    AgentFileRoot,
    FileRoot,
)
from app.modules.workspace.repository import WorkspaceRepository
from app.modules.workspace.schemas import (
    DirectoryEntryOut,
    DirectoryListingOut,
    FileRootAccessOut,
    FileRootCreate,
    FileRootEntryOut,
    FileRootFromPathCreate,
    FileRootGrantCreate,
    FileRootGrantOut,
    FileRootOut,
    UsableAgentOut,
)

_CHUNK_SIZE = 1024 * 1024
# Attachment markers rendered into user messages by the runtime context.
_ARTIFACT_MARKER = re.compile(r"artifact_id=([0-9A-Za-z-]+)")


def normalize_workspace_path(raw: str | None) -> str:
    """Validate a virtual folder path; ``""`` means the default directory."""

    value = (raw or "").strip()
    if not value:
        return ""
    if "\\" in value:
        raise ValidationError("工作区路径中不允许使用反斜杠")
    try:
        normalized = normalize_relative(value)
    except AppError as exc:
        raise ValidationError(exc.message) from exc
    text = normalized.as_posix()
    return "" if text == "." else text


@dataclass(frozen=True, slots=True)
class WorkspaceFacts:
    """The file-root workspace visible to one execution, if any.

    ``path`` and ``workspace_id`` stay ``None`` whenever the execution,
    conversation, agent grant or user ACL does not authorize a workspace.
    Callers must treat that as "unbound" and never fall back to a default
    directory. ``workspace_id`` is ``FileRoot.id`` and is the only value memory
    may use as a workspace scope; ``path`` is never a security boundary.
    """

    path: str | None = None
    writable: bool = False
    # FileRoot.id, the only namespace memory may use as its workspace scope.
    # ``None`` whenever any authorization link is missing or revoked; never
    # populate this from ``path``.
    workspace_id: str | None = None
    # True when the workspace is the caller's own personal root, which needs
    # no agent grant and no per-root ACL.
    personal: bool = False
    owner_id: str | None = None

    @property
    def bound(self) -> bool:
        return self.path is not None


class WorkspaceService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = WorkspaceRepository(db)
        self.executions = ExecutionRepository(db)
        self.permissions = PermissionService(db)
        self.agents = AgentService(db)

    # ---------------------------------------------------------- personal workspace

    @staticmethod
    def _personal_root_name(username: str) -> str:
        return f"个人工作区-{username}"[:120]

    @staticmethod
    def _personal_storage_path(user_id: str) -> str:
        return f"users/{user_id}/data"

    async def personal_root(self, actor: UserContext) -> FileRoot | None:
        """Return the actor's personal root without creating it."""

        return await self.repo.get_personal_root(actor.user_id)

    async def ensure_personal_root(self, user_id: str, username: str) -> FileRoot:
        """Create or reuse ``<storage_dir>/users/<user_id>/data`` for a user.

        Idempotent: an existing personal root for the owner wins. A root that
        already occupies the fixed storage path is reused only when it belongs
        to the same user; another owner's root at that path is a conflict.
        """

        existing = await self.repo.get_personal_root(user_id)
        if existing is not None:
            return existing

        storage_path = self._personal_storage_path(user_id)
        name = self._personal_root_name(username)
        by_path = await self.repo.get_root_by_storage_path(storage_path)
        if by_path is not None and by_path.owner_id != user_id:
            raise ConflictError("个人工作区路径属于其他用户")
        clash = await self.repo.get_root_by_name(name)
        if clash is not None and (by_path is None or clash.id != by_path.id):
            raise ConflictError("个人工作区名称已存在")

        await asyncio.to_thread(FilesService(self.db).owner_root, user_id)
        if by_path is not None:
            by_path.kind = FILE_ROOT_KIND_PERSONAL
            by_path.name = name
            await self.db.commit()
            await self.db.refresh(by_path)
            return by_path

        root = FileRoot(
            id=new_id(),
            name=name,
            description=f"用户 {username} 的个人工作区",
            owner_id=user_id,
            storage_path=storage_path,
            kind=FILE_ROOT_KIND_PERSONAL,
        )
        self.db.add(root)
        await self.db.commit()
        await self.db.refresh(root)
        return root

    async def _username_for(self, user_id: str) -> str:
        from app.modules.permission.models import User

        user = await self.db.get(User, user_id)
        if user is None:
            raise NotFoundError("用户不存在")
        return user.username

    # ------------------------------------------------------------- agent access

    async def list_usable_agents(self, actor: UserContext) -> list[UsableAgentOut]:
        return [
            UsableAgentOut(
                id=agent.id,
                name=agent.name,
                description=agent.description,
                status=agent.status,
                current_version=snapshot.version,
                published_at=agent.published_at,
            )
            for agent, snapshot in await self.agents.list_usable(actor)
        ]

    async def _usable_agent(self, agent_id: str, actor: UserContext) -> Agent:
        agent, _ = await self.agents.load_usable_agent(agent_id, actor)
        return agent

    # -------------------------------------------------------------- conversations

    async def list_conversations(
        self, actor: UserContext, agent_id: str, *, limit: int = 100
    ) -> list[ConversationOut]:
        agent = await self._usable_agent(agent_id, actor)
        can_read_all = actor.has("approvals:read_all")
        rows = await self.executions.list_conversations(
            user_id=None if can_read_all else actor.user_id,
            agent_id=agent.id,
            limit=limit,
        )
        return [ConversationOut.model_validate(row) for row in rows]

    async def create_conversation(
        self,
        actor: UserContext,
        agent_id: str,
        *,
        title: str = "",
        root_id: str | None = None,
        workspace_path: str = "",
    ) -> ConversationOut:
        agent = await self._usable_agent(agent_id, actor)
        if root_id:
            root = await self._root_or_404(root_id)
            await self._require_agent_root(actor, agent, root, "read")
        else:
            # A conversation without an explicit shared root always starts in
            # the caller's personal workspace.
            root_id = (await self.ensure_personal_root(actor.user_id, actor.username)).id
        conversation = await self.executions.create_conversation(
            agent_id=agent.id,
            user_id=actor.user_id,
            root_id=root_id or None,
            title=title.strip() or "新对话",
            workspace_path=normalize_workspace_path(workspace_path),
        )
        await self.db.commit()
        return ConversationOut.model_validate(conversation)

    async def require_agent_root(
        self, actor: UserContext, agent_id: str, root_id: str
    ) -> FileRoot:
        """Public guard reused by execution creation and file tools."""

        agent = await self._usable_agent(agent_id, actor)
        root = await self._root_or_404(root_id)
        await self._require_agent_root(actor, agent, root, "read")
        return root

    async def resolve_execution_workspace(
        self,
        actor: UserContext,
        execution_id: str,
        *,
        agent_id: str | None = None,
    ) -> WorkspaceFacts:
        """Resolve the file-root workspace for an execution, fail closed.

        This is the single authorized lookup used by the file tools, the
        execution runtime and the capability provider: the execution must
        belong to the caller, its conversation must bind a root, the agent must
        hold a grant on that root, and the caller must pass the root's ACL.
        Any missing or revoked link yields an unbound result, never a path.
        """

        from app.modules.execution.models import AgentExecution, Conversation
        from app.modules.permission.service import PermissionService

        execution = await self.db.get(AgentExecution, execution_id)
        if execution is None or not execution.conversation_id:
            return WorkspaceFacts()
        if execution.user_id != actor.user_id:
            return WorkspaceFacts()
        conversation = await self.db.get(Conversation, execution.conversation_id)
        if conversation is None:
            return WorkspaceFacts()
        if conversation.user_id != actor.user_id:
            return WorkspaceFacts()
        if not conversation.root_id:
            # Legacy agent conversations predate personal roots. Bind the
            # owner's personal workspace on first use so resumed executions
            # resolve a workspace instead of staying unbound. Workflow
            # executions keep their existing unbound behaviour.
            if execution.mode == "workflow":
                return WorkspaceFacts()
            personal_root = await self.ensure_personal_root(
                actor.user_id, actor.username
            )
            conversation.root_id = personal_root.id
            await self.db.commit()
        root = await self.repo.get_root(conversation.root_id)
        if root is None:
            return WorkspaceFacts()
        if getattr(root, "kind", "shared") == FILE_ROOT_KIND_PERSONAL:
            # The owner's personal root needs neither an agent grant nor a
            # per-root user ACL; anyone else stays unbound.
            if root.owner_id != actor.user_id:
                return WorkspaceFacts()
            try:
                return WorkspaceFacts(
                    path=str(self.root_path(root)),
                    writable=True,
                    workspace_id=root.id,
                    personal=True,
                    owner_id=root.owner_id,
                )
            except AppError:
                return WorkspaceFacts()
        effective_agent_id = agent_id or execution.agent_id
        if not effective_agent_id:
            return WorkspaceFacts()
        grant = await self.repo.get_agent_root(effective_agent_id, root.id)
        if grant is None:
            return WorkspaceFacts()
        permissions = PermissionService(self.db)
        if not await permissions.can_access_resource(
            actor,
            resource_type="file_root",
            resource_id=root.id,
            action="read",
            owner_id=root.owner_id,
        ):
            return WorkspaceFacts()
        writable = grant.permission == "write" and await permissions.can_access_resource(
            actor,
            resource_type="file_root",
            resource_id=root.id,
            action="write",
            owner_id=root.owner_id,
        )
        try:
            return WorkspaceFacts(
                path=str(self.root_path(root)),
                writable=writable,
                workspace_id=root.id,
            )
        except AppError:
            return WorkspaceFacts()

    async def _conversation_for_agent(
        self,
        actor: UserContext,
        agent_id: str,
        conversation_id: str,
        *,
        action: str = "read",
    ):
        agent = await self._usable_agent(agent_id, actor)
        conversation = await self.executions.get_conversation(conversation_id)
        if conversation is None or conversation.agent_id != agent.id:
            # Cross-agent IDs are indistinguishable from missing resources.
            raise NotFoundError("此 Agent 下不存在该会话")
        if conversation.user_id != actor.user_id and not actor.has("approvals:read_all"):
            await self.permissions.require_resource_access(
                actor,
                resource_type="conversation",
                resource_id=conversation.id,
                action=action,
                owner_id=conversation.user_id,
            )
        return conversation

    async def get_conversation(
        self, actor: UserContext, agent_id: str, conversation_id: str
    ) -> ConversationOut:
        conversation = await self._conversation_for_agent(actor, agent_id, conversation_id)
        return ConversationOut.model_validate(conversation)

    async def delete_conversation(
        self, actor: UserContext, agent_id: str, conversation_id: str
    ) -> None:
        """Delete a conversation and its messages.

        Executions, tasks and branch links are detached by the database
        (``ON DELETE SET NULL``); they stay in the execution centre as audit
        history. Only the owner or an explicitly granted writer may delete a
        conversation; administrator status alone is not enough.
        """

        conversation = await self._conversation_for_agent(
            actor, agent_id, conversation_id, action="write"
        )
        if conversation.user_id != actor.user_id:
            await self.permissions.require_resource_access(
                actor,
                resource_type="conversation",
                resource_id=conversation.id,
                action="write",
                owner_id=conversation.user_id,
            )
        await self._audit(
            actor,
            "conversation.delete",
            conversation.id,
            details={
                "agent_id": conversation.agent_id,
                "workspace_path": conversation.workspace_path,
            },
        )
        await self.db.delete(conversation)
        await self.db.commit()

    async def list_messages(
        self,
        actor: UserContext,
        agent_id: str,
        conversation_id: str,
        *,
        limit: int = 500,
    ) -> list[MessageOut]:
        conversation = await self._conversation_for_agent(actor, agent_id, conversation_id)
        rows = await self.executions.list_messages(conversation.id, limit=limit)
        return [MessageOut.model_validate(row) for row in rows]

    async def branch_conversation(
        self,
        actor: UserContext,
        agent_id: str,
        conversation_id: str,
        *,
        message_id: str | None = None,
        title: str | None = None,
    ) -> ConversationBranchOut:
        """Fork a conversation's history into a new independently usable chat.

        The source conversation, its messages and its artifacts stay untouched:
        message rows are recreated with fresh IDs and artifact metadata is
        duplicated with the same storage key but the branch's conversation ID.
        """

        source = await self._conversation_for_agent(actor, agent_id, conversation_id)
        agent = await self._usable_agent(agent_id, actor)
        if source.root_id:
            root = await self._root_or_404(source.root_id)
            await self._require_agent_root(actor, agent, root, "read")
            branch_root_id = source.root_id
        else:
            # Legacy conversations without a root inherit the owner's personal
            # workspace rather than branching unbound.
            branch_root_id = (
                await self.ensure_personal_root(
                    source.user_id, await self._username_for(source.user_id)
                )
            ).id

        rows = await self.executions.list_messages_chronological(source.id)
        if message_id is not None:
            index = next(
                (position for position, row in enumerate(rows) if row.id == message_id),
                None,
            )
            if index is None:
                raise NotFoundError("此会话中不存在该消息")
            prefix = rows[: index + 1]
        else:
            prefix = rows

        branch_title = (title or "").strip() or f"{source.title} 分支"[:255]
        branch = await self.executions.create_conversation(
            agent_id=source.agent_id,
            user_id=source.user_id,
            root_id=branch_root_id,
            title=branch_title,
            workspace_path=source.workspace_path,
            parent_conversation_id=source.id,
            branch_from_message_id=message_id,
        )

        # Copy attachment metadata referenced by the prefix so the branch's
        # markers resolve to artifacts it owns rather than borrowing the source.
        artifact_ids = {
            marker
            for row in prefix
            for marker in _ARTIFACT_MARKER.findall(row.content)
        }
        artifact_map: dict[str, str] = {}
        if artifact_ids:
            artifacts = await self.executions.list_artifacts(sorted(artifact_ids))
            for artifact in artifacts:
                copy = Artifact(
                    id=new_id(),
                    owner_id=artifact.owner_id,
                    filename=artifact.filename,
                    content_type=artifact.content_type,
                    size=artifact.size,
                    storage_key=artifact.storage_key,
                    conversation_id=branch.id,
                )
                await self.executions.create_artifact(copy)
                artifact_map[artifact.id] = copy.id

        last_created_at: datetime | None = None
        for row in prefix:
            content = row.content
            if artifact_map:
                content = _ARTIFACT_MARKER.sub(
                    lambda match: (
                        f"artifact_id={artifact_map.get(match.group(1), match.group(1))}"
                    ),
                    content,
                )
            created_at = row.created_at
            if last_created_at is not None and created_at <= last_created_at:
                created_at = last_created_at + timedelta(microseconds=1)
            last_created_at = created_at
            await self.executions.add_message(
                conversation_id=branch.id,
                role=row.role,
                content=content,
                tool_calls=list(row.tool_calls) if row.tool_calls else None,
                created_at=created_at,
            )

        await self.db.commit()
        return ConversationBranchOut(
            **ConversationOut.model_validate(branch).model_dump(),
            copied_message_count=len(prefix),
        )

    # ----------------------------------------------------------- executions/tasks

    async def list_executions(
        self,
        actor: UserContext,
        agent_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ExecutionOut]:
        agent = await self._usable_agent(agent_id, actor)
        can_read_all = actor.has("approvals:read_all")
        rows = await self.executions.list_executions(
            user_id=None if can_read_all else actor.user_id,
            agent_id=agent.id,
            limit=limit,
            offset=offset,
        )
        return [ExecutionOut.model_validate(row) for row in rows]

    async def list_tasks(
        self, actor: UserContext, agent_id: str, *, limit: int = 100
    ) -> list[TaskOut]:
        agent = await self._usable_agent(agent_id, actor)
        can_read_all = actor.has("approvals:read_all")
        rows = await self.executions.list_tasks(
            user_id=None if can_read_all else actor.user_id,
            agent_id=agent.id,
            limit=limit,
        )
        return [TaskOut.model_validate(row) for row in rows]

    # ---------------------------------------------------------------- audit helpers

    async def _audit(
        self,
        actor: UserContext,
        action: str,
        resource_id: str,
        *,
        details: dict | None = None,
        result: str = "success",
    ) -> None:
        await AuditService(self.db).record(
            actor_id=actor.user_id,
            actor_username=actor.username,
            action=action,
            resource_type="file_root",
            resource_id=resource_id,
            result=result,
            details=details or {},
            commit=False,
        )

    # ---------------------------------------------------------------- file roots

    async def list_agent_roots(
        self, actor: UserContext, agent_id: str
    ) -> list[FileRootAccessOut]:
        agent = await self._usable_agent(agent_id, actor)
        result: list[FileRootAccessOut] = []
        seen: set[str] = set()
        personal = await self.repo.get_personal_root(actor.user_id)
        if personal is not None:
            seen.add(personal.id)
            result.append(
                FileRootAccessOut(
                    id=personal.id,
                    name=personal.name,
                    description=personal.description,
                    permission="write",
                    kind=FILE_ROOT_KIND_PERSONAL,
                )
            )
        for grant in await self.repo.list_agent_roots(agent.id):
            root = await self.repo.get_root(grant.root_id)
            if root is None or root.id in seen:
                continue
            kind = getattr(root, "kind", "shared")
            if kind == FILE_ROOT_KIND_PERSONAL and root.owner_id != actor.user_id:
                # Another user's personal workspace is never a shared root.
                continue
            if not await self.permissions.can_access_resource(
                actor,
                resource_type="file_root",
                resource_id=root.id,
                action="read",
                owner_id=root.owner_id,
            ):
                continue
            user_can_write = await self.permissions.can_access_resource(
                actor,
                resource_type="file_root",
                resource_id=root.id,
                action="write",
                owner_id=root.owner_id,
            )
            permission = (
                "write" if grant.permission == "write" and user_can_write else "read"
            )
            result.append(
                FileRootAccessOut(
                    id=root.id,
                    name=root.name,
                    description=root.description,
                    permission=permission,  # type: ignore[arg-type]
                    kind=kind,  # type: ignore[arg-type]
                )
            )
        return result

    async def _root_or_404(self, root_id: str) -> FileRoot:
        root = await self.repo.get_root(root_id)
        if root is None:
            raise NotFoundError("文件根目录不存在")
        return root

    @staticmethod
    def _require_root_manager(actor: UserContext, root: FileRoot) -> None:
        if actor.is_superuser or root.owner_id == actor.user_id:
            return
        # Other owners' roots are invisible to this administrator.
        raise NotFoundError("文件根目录不存在")

    async def _require_agent_root(
        self, actor: UserContext, agent: Agent, root: FileRoot, action: str
    ) -> AgentFileRoot | None:
        if getattr(root, "kind", "shared") == FILE_ROOT_KIND_PERSONAL:
            # Personal workspaces are authorized by ownership alone; no agent
            # grant or per-root ACL entry is required. Anyone else sees a 404.
            if root.owner_id == actor.user_id:
                return None
            raise NotFoundError("文件根目录不存在")
        grant = await self.repo.get_agent_root(agent.id, root.id)
        if grant is None:
            # Unauthorized roots are indistinguishable from missing ones.
            raise NotFoundError("文件根目录不存在")
        allowed = await self.permissions.can_access_resource(
            actor,
            resource_type="file_root",
            resource_id=root.id,
            action=action,
            owner_id=root.owner_id,
        )
        if not allowed:
            raise NotFoundError("文件根目录不存在")
        if action == "write" and grant.permission != "write":
            raise PermissionDeniedError("Agent 对此文件根目录只有只读权限")
        return grant

    def _storage_base(self) -> Path:
        return Path(get_settings().storage_dir).resolve()

    def _workspace_roots(self) -> list[Path]:
        roots: list[Path] = []
        for raw in get_settings().workspace_roots:
            try:
                roots.append(Path(raw).expanduser().resolve())
            except OSError:
                continue
        return roots

    def _root_path(self, root: FileRoot) -> Path:
        raw = Path(root.storage_path).expanduser()
        if raw.is_absolute():
            path = raw.resolve()
            allowed = self._workspace_roots()
            if not any(path == base or base in path.parents for base in allowed):
                raise ValidationError("文件根目录位于已配置的工作区根目录之外")
            return path
        base = self._storage_base()
        try:
            path = (base / raw).resolve()
            path.relative_to(base)
        except ValueError as exc:
            raise ValidationError("无效的文件根目录存储路径") from exc
        return path

    def root_path(self, root: FileRoot) -> Path:
        """Public containment-checked path used by file tools."""

        return self._root_path(root)

    @staticmethod
    def adopt_ownership(target: Path, root: Path) -> None:
        """When running as root in Docker, hand new files to the mount owner."""

        if os.geteuid() != 0 or target == root:
            return
        try:
            stat = root.stat()
        except OSError:
            return
        if stat.st_uid == 0:
            return
        current = target
        while current != root:
            try:
                os.chown(current, stat.st_uid, stat.st_gid)
            except OSError:
                pass
            if root not in current.parents:
                break
            current = current.parent

    @staticmethod
    def _relative_path(raw: str | None) -> PurePosixPath:
        return normalize_relative(raw)

    def _safe_target(self, root_path: Path, relative: PurePosixPath) -> Path:
        return safe_target(root_path, relative)

    def _safe_entry(self, root_path: Path, relative: PurePosixPath) -> Path:
        """Containment-checked path that still refers to the directory entry.

        Unlike :meth:`_safe_target` this does not follow a final symlink, so
        deleting a link removes the link instead of its resolved target.
        """

        return safe_entry(root_path, relative)

    def _directory_entries(
        self, root_path: Path, relative: PurePosixPath
    ) -> list[FileRootEntryOut]:
        target = self._safe_target(root_path, relative)
        if not target.exists():
            raise NotFoundError("路径不存在")
        if not target.is_dir():
            raise ValidationError("路径不是目录")

        entries: list[FileRootEntryOut] = []
        for child in sorted(target.iterdir(), key=lambda item: item.name):
            try:
                resolved = child.resolve()
                resolved.relative_to(root_path)
            except (OSError, ValueError):
                # Never expose symlinks that escape the root.
                continue
            if resolved == root_path:
                continue
            stat = resolved.stat()
            entries.append(
                FileRootEntryOut(
                    name=child.name,
                    path=child.relative_to(root_path).as_posix(),
                    type="directory" if resolved.is_dir() else "file",
                    size=0 if resolved.is_dir() else stat.st_size,
                    modified_at=datetime.fromtimestamp(stat.st_mtime, UTC),
                )
            )
        return entries

    async def list_entries(
        self,
        actor: UserContext,
        agent_id: str,
        root_id: str,
        *,
        path: str | None = None,
    ) -> list[FileRootEntryOut]:
        agent = await self._usable_agent(agent_id, actor)
        root = await self._root_or_404(root_id)
        await self._require_agent_root(actor, agent, root, "read")
        return self._directory_entries(
            self._root_path(root), self._relative_path(path)
        )

    async def file_path(
        self, actor: UserContext, agent_id: str, root_id: str, *, path: str | None = None
    ) -> Path:
        agent = await self._usable_agent(agent_id, actor)
        root = await self._root_or_404(root_id)
        await self._require_agent_root(actor, agent, root, "read")
        relative = self._relative_path(path)
        target = self._safe_target(self._root_path(root), relative)
        if not target.exists():
            raise NotFoundError("文件不存在")
        if not target.is_file():
            raise ValidationError("路径不是文件")
        return target

    async def upload(
        self,
        actor: UserContext,
        agent_id: str,
        root_id: str,
        upload: UploadFile,
        *,
        path: str,
    ) -> FileRootEntryOut:
        agent = await self._usable_agent(agent_id, actor)
        root = await self._root_or_404(root_id)
        await self._require_agent_root(actor, agent, root, "write")
        relative = self._relative_path(path)
        if relative == PurePosixPath("."):
            raise ValidationError("上传路径不能为空")
        root_path = self._root_path(root)
        target = self._safe_entry(root_path, relative)
        if target.is_symlink():
            raise ValidationError("上传目标不能是符号链接")
        if target.exists() and target.is_dir():
            raise ValidationError("上传路径是目录")

        max_bytes = get_settings().max_upload_mb * 1024 * 1024
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await upload.read(_CHUNK_SIZE)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValidationError(
                    f"文件超过 {get_settings().max_upload_mb} MB 上限"
                )
            chunks.append(chunk)
        data = b"".join(chunks)

        target.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(target.write_bytes, data)
        await asyncio.to_thread(self.adopt_ownership, target, root_path)
        stat = target.stat()
        return FileRootEntryOut(
            name=target.name,
            path=relative.as_posix(),
            type="file",
            size=stat.st_size,
            modified_at=datetime.fromtimestamp(stat.st_mtime, UTC),
        )

    async def delete_file(
        self, actor: UserContext, agent_id: str, root_id: str, *, path: str | None = None
    ) -> None:
        agent = await self._usable_agent(agent_id, actor)
        root = await self._root_or_404(root_id)
        await self._require_agent_root(actor, agent, root, "write")
        relative = self._relative_path(path)
        if relative == PurePosixPath("."):
            raise ValidationError("文件路径不能为空")
        entry = self._safe_entry(self._root_path(root), relative)
        if not entry.exists() and not entry.is_symlink():
            raise NotFoundError("文件不存在")
        if entry.is_dir():
            raise ValidationError("此接口不能删除目录")
        await asyncio.to_thread(entry.unlink)
        await self._audit(
            actor,
            "file_root.file.delete",
            root.id,
            details={
                "agent_id": agent.id,
                "path": relative.as_posix(),
                "filename": entry.name,
            },
        )
        await self.db.commit()

    # ------------------------------------------------------- admin: file roots

    async def _resolve_root_owner(
        self, actor: UserContext, owner_id: str | None
    ) -> str:
        """Return the workspace owner a root is managed for.

        Only administrators may manage another user's workspace; everyone else
        is pinned to their own id so the target can never be spoofed.
        """

        target = (owner_id or "").strip()
        if not target or target == actor.user_id:
            return actor.user_id
        if not actor.is_superuser:
            raise PermissionDeniedError("只有管理员才能管理其他用户的工作区")
        if await self.permissions.repo.get_user(target) is None:
            raise NotFoundError("用户不存在")
        return target

    async def list_root_entries(
        self, actor: UserContext, root_id: str, *, path: str | None = None
    ) -> list[FileRootEntryOut]:
        """List a root's directory for its manager (owner or administrator)."""

        await self.permissions.require_permission(actor, "agents:write")
        root = await self._root_or_404(root_id)
        self._require_root_manager(actor, root)
        return self._directory_entries(
            self._root_path(root), self._relative_path(path)
        )

    async def root_file_path(
        self, actor: UserContext, root_id: str, *, path: str | None = None
    ) -> Path:
        """Resolve one file inside a root for its manager."""

        await self.permissions.require_permission(actor, "agents:write")
        root = await self._root_or_404(root_id)
        self._require_root_manager(actor, root)
        target = self._safe_target(self._root_path(root), self._relative_path(path))
        if not target.exists():
            raise NotFoundError("文件不存在")
        if not target.is_file():
            raise ValidationError("路径不是文件")
        return target

    async def create_root(self, actor: UserContext, payload: FileRootCreate) -> FileRootOut:
        await self.permissions.require_permission(actor, "agents:write")
        owner_id = await self._resolve_root_owner(actor, payload.owner_id)
        if await self.repo.get_root_by_name(payload.name):
            raise ConflictError("文件根目录名称已存在")
        root_id = new_id()
        storage_path = f"file_roots/{root_id}"
        base = self._storage_base()
        path = (base / storage_path).resolve()
        try:
            path.relative_to(base)
        except ValueError as exc:  # pragma: no cover - defensive
            raise ValidationError("无效的文件根目录存储路径") from exc
        await asyncio.to_thread(path.mkdir, parents=True, exist_ok=True)
        root = FileRoot(
            id=root_id,
            name=payload.name,
            description=payload.description,
            owner_id=owner_id,
            storage_path=storage_path,
        )
        self.db.add(root)
        await self._audit(
            actor,
            "file_root.create",
            root_id,
            details={
                "name": payload.name,
                "storage_path": storage_path,
                "owner_id": owner_id,
            },
        )
        await self.db.commit()
        await self.db.refresh(root)
        return FileRootOut.model_validate(root)

    async def list_roots(
        self, actor: UserContext, *, owner_id: str | None = None
    ) -> list[FileRootOut]:
        await self.permissions.require_permission(actor, "agents:write")
        roots = await self.repo.list_roots()
        target = await self._resolve_root_owner(actor, owner_id) if owner_id else None
        if target is not None:
            roots = [root for root in roots if root.owner_id == target]
        elif not actor.is_superuser:
            roots = [root for root in roots if root.owner_id == actor.user_id]
        return [FileRootOut.model_validate(root) for root in roots]

    def _resolve_local_path(self, raw: str) -> tuple[Path, Path]:
        bases = self._workspace_roots()
        if not bases:
            raise ValidationError("未配置本地工作区根目录")
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            raise ValidationError("目录路径必须是绝对路径")
        path = candidate.resolve()
        for base in bases:
            if path == base or base in path.parents:
                return path, base
        raise NotFoundError("目录不存在")

    async def browse_directories(
        self, actor: UserContext, path: str | None = None
    ) -> DirectoryListingOut:
        await self.permissions.require_permission(actor, "agents:write")
        bases = self._workspace_roots()
        if not bases:
            raise ValidationError("未配置本地工作区根目录")
        target, base = self._resolve_local_path(path or str(bases[0]))
        if not target.is_dir():
            raise NotFoundError("目录不存在")

        entries: list[DirectoryEntryOut] = []
        for child in sorted(target.iterdir(), key=lambda item: item.name):
            if child.name.startswith("."):
                continue
            try:
                resolved = child.resolve()
                if not resolved.is_dir():
                    continue
                resolved.relative_to(base)
            except (OSError, ValueError):
                continue
            entries.append(DirectoryEntryOut(name=child.name, path=str(resolved)))

        parent = None if target == base else str(target.parent)
        return DirectoryListingOut(
            path=str(target),
            name=target.name or str(target),
            parent=parent,
            roots=[str(item) for item in bases],
            entries=entries,
        )

    async def create_root_from_path(
        self, actor: UserContext, payload: FileRootFromPathCreate
    ) -> FileRootOut:
        await self.permissions.require_permission(actor, "agents:write")
        owner_id = await self._resolve_root_owner(actor, payload.owner_id)
        path, _ = self._resolve_local_path(payload.path)
        if not path.is_dir():
            raise NotFoundError("目录不存在")

        existing = await self.repo.get_root_by_storage_path(str(path))
        if existing is not None:
            self._require_root_manager(actor, existing)
            if existing.owner_id != owner_id:
                raise ConflictError(
                    "该目录已注册为其他工作区"
                )
            return FileRootOut.model_validate(existing)

        base_name = (payload.name or path.name or "workspace").strip() or "workspace"
        name = base_name
        suffix = 2
        while await self.repo.get_root_by_name(name):
            name = f"{base_name}-{suffix}"
            suffix += 1
        root = FileRoot(
            name=name,
            description=f"本地目录 {path}",
            owner_id=owner_id,
            storage_path=str(path),
        )
        self.db.add(root)
        await self.db.flush()
        await self._audit(
            actor,
            "file_root.register_local",
            root.id,
            details={"name": name, "path": str(path), "owner_id": owner_id},
        )
        await self.db.commit()
        await self.db.refresh(root)
        return FileRootOut.model_validate(root)

    async def list_root_grants(
        self, actor: UserContext, root_id: str
    ) -> list[FileRootGrantOut]:
        await self.permissions.require_permission(actor, "agents:write")
        root = await self._root_or_404(root_id)
        self._require_root_manager(actor, root)
        agents = AgentRepository(self.db)
        result: list[FileRootGrantOut] = []
        for grant in await self.repo.list_root_grants(root_id):
            agent = await agents.get_agent(grant.agent_id)
            item = FileRootGrantOut.model_validate(grant)
            item.agent_name = agent.name if agent else ""
            result.append(item)
        return result

    async def grant_agent(
        self,
        actor: UserContext,
        root_id: str,
        payload: FileRootGrantCreate,
    ) -> FileRootGrantOut:
        await self.permissions.require_permission(actor, "agents:write")
        root = await self._root_or_404(root_id)
        self._require_root_manager(actor, root)
        agent = await AgentRepository(self.db).get_agent(payload.agent_id)
        if agent is None:
            raise NotFoundError("Agent 不存在")
        grant = await self.repo.upsert_agent_root(
            agent_id=agent.id, root_id=root.id, permission=payload.permission
        )
        await self._audit(
            actor,
            "file_root.grant",
            root.id,
            details={
                "agent_id": agent.id,
                "agent_name": agent.name,
                "permission": payload.permission,
            },
        )
        await self.db.commit()
        await self.db.refresh(grant)
        item = FileRootGrantOut.model_validate(grant)
        item.agent_name = agent.name
        return item

    async def revoke_agent(self, actor: UserContext, root_id: str, agent_id: str) -> None:
        await self.permissions.require_permission(actor, "agents:write")
        root = await self._root_or_404(root_id)
        self._require_root_manager(actor, root)
        grant = await self.repo.get_agent_root(agent_id, root.id)
        if grant is None:
            raise NotFoundError("Agent 未获授权访问此文件根目录")
        await self.repo.delete_agent_root(grant)
        await self._audit(
            actor,
            "file_root.revoke",
            root.id,
            details={"agent_id": agent_id},
        )
        await self.db.commit()


__all__ = ["WorkspaceFacts", "WorkspaceService"]
