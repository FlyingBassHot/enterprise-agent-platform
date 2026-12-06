from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import init_db
from app.modules.memory.models import (
    UserMemory,
    UserMemorySettings,
    fingerprint_for,
)
from app.modules.memory.service import MemoryService


def _memory(
    user_id: str,
    content: str,
    *,
    scope: str = "agent",
    agent_id: str | None = None,
    workspace_id: str | None = None,
    confidence: float = 0.6,
    importance: float = 0.5,
    status: str = "active",
    kind: str = "fact",
    source_agent_id: str | None = None,
    source_session_id: str | None = None,
) -> UserMemory:
    if scope == "user":
        scope_key = "user"
    elif scope == "workspace":
        scope_key = f"workspace:{workspace_id}"
    else:
        scope_key = f"agent:{agent_id}" if agent_id else "agent:legacy"
    return UserMemory(
        user_id=user_id,
        agent_id=agent_id if scope == "agent" else None,
        scope=scope,
        workspace_id=workspace_id if scope == "workspace" else None,
        scope_key=scope_key,
        source_agent_id=source_agent_id,
        source_session_id=source_session_id,
        status=status,
        importance=importance,
        revision=1,
        kind=kind,
        content=content,
        fingerprint=fingerprint_for(content),
        confidence=confidence,
    )


class ExtractionGateway:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls = 0

    async def chat(self, **kwargs: object):
        from app.core.contracts import ChatMessage, ChatResult, Usage

        self.calls += 1
        return ChatResult(
            message=ChatMessage(role="assistant", content=self.content),
            finish_reason="stop",
            usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )


async def test_retrieve_items_respects_switches_and_workspace_authorization(
    db: AsyncSession,
) -> None:
    await init_db()
    user_id = "scope-retrieve-user"
    agent_id = "agent-r"
    db.add_all(
        [
            _memory(user_id, "预算讨论：研发优先", agent_id=agent_id, confidence=0.7),
            _memory(user_id, "共享预算偏好：表格", scope="user", confidence=0.8),
            _memory(
                user_id,
                "工作区A预算规范",
                scope="workspace",
                workspace_id="ws-a",
                confidence=0.8,
            ),
            _memory(
                user_id,
                "工作区B预算规范",
                scope="workspace",
                workspace_id="ws-b",
                confidence=0.8,
            ),
            _memory(
                user_id,
                "已删除的预算结论",
                agent_id=agent_id,
                status="deleted",
            ),
            _memory("scope-retrieve-other", "别人的预算秘密", agent_id=agent_id),
        ]
    )
    await db.commit()

    service = MemoryService()
    hits = await service.retrieve_items(user_id, agent_id, "预算")
    contents = {hit.content for hit in hits}
    assert "预算讨论：研发优先" in contents
    assert "共享预算偏好：表格" not in contents
    assert "工作区A预算规范" not in contents
    assert "工作区B预算规范" not in contents
    assert "已删除的预算结论" not in contents
    assert "别人的预算秘密" not in contents

    db.add(UserMemorySettings(user_id=user_id, share_user=True))
    await db.commit()
    hits = await service.retrieve_items(user_id, agent_id, "预算")
    contents = {hit.content for hit in hits}
    assert "共享预算偏好：表格" in contents
    assert "工作区A预算规范" not in contents

    settings = await db.scalar(
        select(UserMemorySettings).where(UserMemorySettings.user_id == user_id)
    )
    assert settings is not None
    settings.share_workspace = True
    await db.commit()

    hits = await service.retrieve_items(
        user_id, agent_id, "预算", workspace_id="ws-b"
    )
    contents = {hit.content for hit in hits}
    assert "工作区B预算规范" in contents
    assert "工作区A预算规范" not in contents

    # No authorized workspace id: the workspace scope stays invisible.
    hits = await service.retrieve_items(user_id, agent_id, "预算")
    assert "工作区B预算规范" not in {hit.content for hit in hits}

    # Read switch off hides everything.
    settings.read_enabled = False
    await db.commit()
    assert await service.retrieve_items(user_id, agent_id, "预算") == []


async def test_retrieve_items_dedupes_and_prefers_narrow_scope(db: AsyncSession) -> None:
    await init_db()
    user_id = "scope-dedup-user"
    agent_id = "agent-d"
    db.add(UserMemorySettings(user_id=user_id, share_user=True))
    db.add_all(
        [
            _memory(user_id, "用户偏好表格呈现", agent_id=agent_id, confidence=0.4),
            _memory(user_id, "用户偏好表格呈现", scope="user", confidence=0.9),
            _memory(user_id, "用户偏好图表呈现", agent_id=agent_id, confidence=0.8),
            _memory(user_id, "用户偏好图表呈现", scope="user", confidence=0.8),
        ]
    )
    await db.commit()

    hits = await MemoryService().retrieve_items(user_id, agent_id, "偏好")
    by_content = {hit.content: hit for hit in hits}
    assert len(hits) == 2
    # Higher confidence wins before scope priority.
    assert by_content["用户偏好表格呈现"].scope == "user"
    # Equal confidence: the narrower agent scope wins.
    assert by_content["用户偏好图表呈现"].scope == "agent"


async def test_retrieve_items_ranking_is_not_fixed_user_first(db: AsyncSession) -> None:
    await init_db()
    user_id = "scope-rank-user"
    agent_id = "agent-rank"
    db.add(UserMemorySettings(user_id=user_id, share_user=True))
    db.add_all(
        [
            _memory(user_id, "用户喜欢音乐", agent_id=agent_id, confidence=0.2, importance=0.2),
            _memory(user_id, "预算审批流程与预算表", scope="user", confidence=0.9, importance=0.9),
        ]
    )
    await db.commit()

    hits = await MemoryService().retrieve_items(user_id, agent_id, "预算")
    assert hits[0].content == "预算审批流程与预算表"
    assert hits[0].scope == "user"


async def test_add_fact_enforces_scopes_and_switches(db: AsyncSession) -> None:
    await init_db()
    user_id = "scope-write-user"
    agent_id = "agent-w"
    service = MemoryService()

    assert (
        await service.add_fact(
            user_id, agent_id, "用户偏好共享信息", kind="preference", confidence=0.8,
            scope="user",
        )
        is False
    )
    rows = await db.scalars(select(UserMemory).where(UserMemory.user_id == user_id))
    assert rows.all() == []

    db.add(UserMemorySettings(user_id=user_id, share_user=True))
    await db.commit()
    assert await service.add_fact(
        user_id,
        agent_id,
        "用户偏好共享信息",
        kind="preference",
        confidence=0.8,
        scope="user",
        source_agent_id=agent_id,
        source_session_id="session-1",
        importance=0.7,
    )

    row = await db.scalar(select(UserMemory).where(UserMemory.user_id == user_id))
    assert row is not None
    assert row.scope == "user"
    assert row.scope_key == "user"
    assert row.agent_id is None
    assert row.workspace_id is None
    assert row.source_agent_id == agent_id
    assert row.source_session_id == "session-1"
    assert row.status == "active"
    assert row.importance == 0.7
    assert row.revision == 1

    # Duplicate write is idempotent but bumps the revision.
    assert (
        await service.add_fact(
            user_id, agent_id, "用户偏好共享信息", kind="preference", confidence=0.9,
            scope="user",
        )
        is False
    )
    await db.refresh(row)
    assert row.revision == 2
    assert row.confidence == 0.9

    # Workspace still requires its own switch and an authorized id.
    assert (
        await service.add_fact(
            user_id, agent_id, "工作区约定A", kind="fact", confidence=0.6,
            scope="workspace", workspace_id="ws-w",
        )
        is False
    )
    settings = await db.scalar(
        select(UserMemorySettings).where(UserMemorySettings.user_id == user_id)
    )
    assert settings is not None
    settings.share_workspace = True
    await db.commit()
    assert (
        await service.add_fact(
            user_id, agent_id, "工作区约定A", kind="fact", confidence=0.6,
            scope="workspace", workspace_id="ws-w",
        )
        is True
    )
    assert (
        await service.add_fact(
            user_id, agent_id, "工作区约定B", kind="fact", confidence=0.6,
            scope="workspace",
        )
        is False
    )
    workspace_row = await db.scalar(
        select(UserMemory).where(
            UserMemory.user_id == user_id, UserMemory.content == "工作区约定A"
        )
    )
    assert workspace_row is not None
    assert workspace_row.scope_key == "workspace:ws-w"
    assert workspace_row.agent_id is None

    # Agent scope stays the default; NULL agent is the legacy namespace.
    assert await service.add_fact(
        user_id, agent_id, "用户偏好深色主题", kind="preference", confidence=0.8
    )
    assert await service.add_fact(
        user_id, None, "遗留偏好：表格", kind="preference", confidence=0.8
    )
    agent_row = await db.scalar(
        select(UserMemory).where(
            UserMemory.user_id == user_id, UserMemory.content == "用户偏好深色主题"
        )
    )
    legacy_row = await db.scalar(
        select(UserMemory).where(
            UserMemory.user_id == user_id, UserMemory.content == "遗留偏好：表格"
        )
    )
    assert agent_row is not None and agent_row.scope == "agent"
    assert agent_row.scope_key == f"agent:{agent_id}"
    assert legacy_row is not None and legacy_row.scope_key == "agent:legacy"


async def test_soft_deleted_row_blocks_rewrite(db: AsyncSession) -> None:
    await init_db()
    user_id = "scope-tombstone-user"
    agent_id = "agent-t"
    service = MemoryService()
    assert await service.add_fact(
        user_id, agent_id, "用户负责预算审批", kind="fact", confidence=0.8
    )

    row = await db.scalar(select(UserMemory).where(UserMemory.user_id == user_id))
    assert row is not None
    row.status = "deleted"
    await db.commit()
    revision = row.revision

    assert (
        await service.add_fact(
            user_id, agent_id, "用户负责预算审批", kind="fact", confidence=0.9
        )
        is False
    )
    await db.refresh(row)
    assert row.status == "deleted"
    assert row.revision == revision


async def test_write_switch_is_rechecked_before_insert(db: AsyncSession) -> None:
    await init_db()
    user_id = "scope-write-off-user"
    db.add(UserMemorySettings(user_id=user_id, write_enabled=False))
    await db.commit()

    assert (
        await MemoryService().add_fact(
            user_id, "agent-off", "用户喜欢简短回答", kind="preference", confidence=0.8
        )
        is False
    )
    rows = await db.scalars(select(UserMemory).where(UserMemory.user_id == user_id))
    assert rows.all() == []


async def test_extract_honours_scope_switches_and_source_ids(db: AsyncSession) -> None:
    await init_db()
    service = MemoryService()
    gateway = ExtractionGateway(
        '[{"kind":"preference","content":"用户偏好共享偏好",'
        '"confidence":0.9,"importance":0.7,"suggested_scope":"user"}]'
    )

    user_id = "scope-extract-default"
    stored = await service.extract_and_store(
        user_id=user_id,
        agent_id="agent-ex",
        conversation_id="session-ex",
        user_text="请记住我偏好共享偏好，以后都用它",
        assistant_text="好的，已记录。",
        model_gateway=gateway,
    )
    assert stored == 1
    row = await db.scalar(select(UserMemory).where(UserMemory.user_id == user_id))
    assert row is not None
    assert row.scope == "agent"
    assert row.scope_key == "agent:agent-ex"
    assert row.source_agent_id == "agent-ex"
    assert row.source_session_id == "session-ex"

    shared_user = "scope-extract-user"
    db.add(UserMemorySettings(user_id=shared_user, share_user=True))
    await db.commit()
    stored = await service.extract_and_store(
        user_id=shared_user,
        agent_id="agent-ex",
        conversation_id="session-share",
        user_text="请记住我偏好共享偏好，以后都用它",
        assistant_text="好的，已记录。",
        model_gateway=gateway,
    )
    assert stored == 1
    row = await db.scalar(select(UserMemory).where(UserMemory.user_id == shared_user))
    assert row is not None and row.scope == "user"

    unauthorized = "scope-extract-ws-denied"
    db.add(UserMemorySettings(user_id=unauthorized, share_workspace=True))
    await db.commit()
    stored = await service.extract_and_store(
        user_id=unauthorized,
        agent_id="agent-ex",
        conversation_id="session-denied",
        user_text="请记住我偏好共享偏好，以后都用它",
        assistant_text="好的，已记录。",
        model_gateway=gateway,
        workspace_id="ws-ex",
        workspace_authorized=False,
    )
    assert stored == 1
    row = await db.scalar(select(UserMemory).where(UserMemory.user_id == unauthorized))
    assert row is not None and row.scope == "agent"

    authorized = "scope-extract-ws"
    db.add(UserMemorySettings(user_id=authorized, share_workspace=True))
    await db.commit()
    workspace_gateway = ExtractionGateway(
        '[{"kind":"fact","content":"工作区约定：表格优先",'
        '"confidence":0.8,"suggested_scope":"workspace"}]'
    )
    stored = await service.extract_and_store(
        user_id=authorized,
        agent_id="agent-ex",
        conversation_id="session-ws",
        user_text="这个工作区以后都用表格呈现结果",
        assistant_text="好的，已记录。",
        model_gateway=workspace_gateway,
        workspace_id="ws-ex",
        workspace_authorized=True,
    )
    assert stored == 1
    row = await db.scalar(select(UserMemory).where(UserMemory.user_id == authorized))
    assert row is not None
    assert row.scope == "workspace"
    assert row.workspace_id == "ws-ex"


async def test_context_for_includes_shared_scopes(db: AsyncSession) -> None:
    await init_db()
    user_id = "scope-context-user"
    agent_id = "agent-c"
    db.add(UserMemorySettings(user_id=user_id, share_user=True, share_workspace=True))
    db.add_all(
        [
            _memory(user_id, "用户偏好：先给结论", scope="user", confidence=0.8),
            _memory(
                user_id,
                "工作区约定：预算表用万元",
                scope="workspace",
                workspace_id="ws-ctx",
                confidence=0.8,
            ),
        ]
    )
    await db.commit()

    service = MemoryService()
    without_workspace = await service.context_for(user_id, agent_id, "偏好")
    assert "用户偏好：先给结论" in without_workspace
    assert "工作区约定：预算表用万元" not in without_workspace

    with_workspace = await service.context_for(
        user_id, agent_id, "预算", workspace_id="ws-ctx"
    )
    assert "工作区约定：预算表用万元" in with_workspace
