from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import init_db
from app.modules.execution.models import Conversation, Message
from app.modules.memory.service import MemoryService


async def test_memory_retrieval_is_user_scoped(db: AsyncSession) -> None:
    await init_db()
    user_id = "memory-user-1"
    other_id = "memory-user-2"
    first = Conversation(agent_id="agent-1", user_id=user_id, title="预算讨论")
    other = Conversation(agent_id="agent-1", user_id=other_id, title="别人的预算")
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
    context = await service.context_for(user_id, "预算")
    assert "预算讨论" in context
    assert "研发投入" in context
    assert "另一个用户" not in context

    profile = await service.context_for(user_id, "生成我的画像")
    assert "常见主题" in profile
    assert "综合归纳" in profile
    assert "另一个用户" not in profile


async def test_memory_empty_for_unknown_user(db: AsyncSession) -> None:
    await init_db()
    service = MemoryService()
    assert await service.context_for("no-such-user", "anything") == ""
