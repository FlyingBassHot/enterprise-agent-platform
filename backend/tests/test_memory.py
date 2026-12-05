from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import init_db
from app.modules.execution.models import Conversation, Message
from app.modules.memory.service import MemoryService


async def test_memory_retrieval_is_user_scoped(db: AsyncSession) -> None:
    await init_db()
    user_id = "memory-user-1"
    other_id = "memory-user-2"
    agent_id = "agent-1"
    first = Conversation(agent_id=agent_id, user_id=user_id, title="预算讨论")
    other = Conversation(agent_id=agent_id, user_id=other_id, title="别人的预算")
    db.add_all([first, other])
    await db.flush()
    db.add_all(
        [
            Message(
                conversation_id=first.id,
                role="user",
                content="请帮我分析明年的预算并说明依据",
                execution_id="exec-memory-1",
            ),
            Message(
                conversation_id=first.id,
                role="assistant",
                content="预算结论：优先保障研发投入，压缩低效市场费用。",
                execution_id="exec-memory-1",
            ),
            Message(
                conversation_id=other.id,
                role="user",
                content="这是另一个用户的预算",
                execution_id="exec-memory-2",
            ),
        ]
    )
    await db.commit()

    service = MemoryService()
    context = await service.context_for(user_id, agent_id, "预算")
    assert "预算讨论" in context
    assert "研发投入" in context
    assert "另一个用户" not in context

    profile = await service.context_for(user_id, agent_id, "生成我的画像")
    assert "常见主题" in profile
    assert "综合归纳" in profile
    assert "另一个用户" not in profile


async def test_memory_empty_for_unknown_user(db: AsyncSession) -> None:
    await init_db()
    service = MemoryService()
    assert await service.context_for("no-such-user", "agent-1", "anything") == ""


async def test_memory_isolated_between_agents(db: AsyncSession) -> None:
    await init_db()
    user_id = "memory-agent-user"
    alpha = Conversation(agent_id="agent-alpha", user_id=user_id, title="阿尔法预算")
    beta = Conversation(agent_id="agent-beta", user_id=user_id, title="贝塔招聘")
    db.add_all([alpha, beta])
    await db.flush()
    db.add_all(
        [
            Message(
                conversation_id=alpha.id,
                role="user",
                content="阿尔法项目的预算怎么排",
                execution_id="exec-agent-alpha",
            ),
            Message(
                conversation_id=beta.id,
                role="user",
                content="贝塔项目的招聘怎么排",
                execution_id="exec-agent-beta",
            ),
        ]
    )
    await db.commit()

    service = MemoryService()
    assert await service.add_fact(
        user_id, "agent-alpha", "用户在阿尔法项目负责预算", kind="fact", confidence=0.8
    )
    assert await service.add_fact(
        user_id, "agent-beta", "用户在贝塔项目负责招聘", kind="fact", confidence=0.8
    )

    alpha_context = await service.context_for(user_id, "agent-alpha", "预算")
    assert "阿尔法预算" in alpha_context
    assert "用户在阿尔法项目负责预算" in alpha_context
    assert "贝塔" not in alpha_context
    assert "招聘" not in alpha_context

    beta_context = await service.context_for(user_id, "agent-beta", "招聘")
    assert "贝塔招聘" in beta_context
    assert "用户在贝塔项目负责招聘" in beta_context
    assert "阿尔法" not in beta_context
    assert "预算" not in beta_context


async def test_memory_isolated_between_users(db: AsyncSession) -> None:
    await init_db()
    service = MemoryService()
    agent_id = "agent-shared"
    assert await service.add_fact(
        "memory-iso-user-a", agent_id, "用户A偏好表格呈现", kind="preference", confidence=0.7
    )
    assert await service.add_fact(
        "memory-iso-user-b", agent_id, "用户B偏好文字呈现", kind="preference", confidence=0.7
    )

    context_a = await service.context_for("memory-iso-user-a", agent_id, "偏好")
    assert "用户A偏好表格呈现" in context_a
    assert "用户B" not in context_a

    context_b = await service.context_for("memory-iso-user-b", agent_id, "偏好")
    assert "用户B偏好文字呈现" in context_b
    assert "用户A" not in context_b


async def test_legacy_null_memory_stays_out_of_agent_scope(db: AsyncSession) -> None:
    await init_db()
    user_id = "memory-legacy-user"
    service = MemoryService()
    assert await service.add_fact(
        user_id, None, "遗留偏好：喜欢表格", kind="preference", confidence=0.8
    )
    assert await service.add_fact(
        user_id, "agent-new", "新偏好：喜欢图表", kind="preference", confidence=0.8
    )

    agent_context = await service.context_for(user_id, "agent-new", "偏好")
    assert "新偏好：喜欢图表" in agent_context
    assert "遗留偏好" not in agent_context

    # Legacy two-argument call path sees only NULL-agent rows.
    legacy_context = await service.context_for(user_id, "偏好")
    assert "遗留偏好：喜欢表格" in legacy_context
    assert "新偏好" not in legacy_context


async def test_add_fact_deduplicates_per_user_and_agent(db: AsyncSession) -> None:
    await init_db()
    service = MemoryService()
    user_id = "memory-dedup-user"

    first = await service.add_fact(
        user_id, "agent-d", "用户喜欢简短回答", kind="preference", confidence=0.8
    )
    repeated = await service.add_fact(
        user_id, "agent-d", "用户喜欢简短回答", kind="preference", confidence=0.9
    )
    other_agent = await service.add_fact(
        user_id, "agent-e", "用户喜欢简短回答", kind="preference", confidence=0.8
    )

    assert first is True
    assert repeated is False
    assert other_agent is True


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


async def test_memory_extraction_deduplicates_facts(db: AsyncSession) -> None:
    await init_db()
    user_id = "memory-user-3"
    agent_id = "agent-extract"
    gateway = ExtractionGateway(
        '```json\n[{"kind":"preference","content":"用户偏好简洁回答",'
        '"confidence":0.9}]\n```'
    )
    service = MemoryService()

    stored = await service.extract_and_store(
        user_id=user_id,
        agent_id=agent_id,
        conversation_id="conversation-memory-3",
        user_text="请以后都简洁回答，不要展开",
        assistant_text="好的，我会保持简洁。",
        model_gateway=gateway,
    )
    assert stored == 1

    repeated = await service.extract_and_store(
        user_id=user_id,
        agent_id=agent_id,
        conversation_id="conversation-memory-3",
        user_text="请以后都简洁回答，不要展开",
        assistant_text="好的，我会保持简洁。",
        model_gateway=gateway,
    )
    assert repeated == 0

    context = await service.context_for(user_id, agent_id, "帮我总结一下")
    assert "用户偏好简洁回答" in context
    assert context.count("用户偏好简洁回答") == 1
