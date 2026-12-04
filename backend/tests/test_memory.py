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
    gateway = ExtractionGateway(
        '```json\n[{"kind":"preference","content":"用户偏好简洁回答",'
        '"confidence":0.9}]\n```'
    )
    service = MemoryService()

    stored = await service.extract_and_store(
        user_id=user_id,
        conversation_id="conversation-memory-3",
        user_text="请以后都简洁回答，不要展开",
        assistant_text="好的，我会保持简洁。",
        model_gateway=gateway,
    )
    assert stored == 1

    repeated = await service.extract_and_store(
        user_id=user_id,
        conversation_id="conversation-memory-3",
        user_text="请以后都简洁回答，不要展开",
        assistant_text="好的，我会保持简洁。",
        model_gateway=gateway,
    )
    assert repeated == 0

    context = await service.context_for(user_id, "帮我总结一下")
    assert "用户偏好简洁回答" in context
    assert context.count("用户偏好简洁回答") == 1
