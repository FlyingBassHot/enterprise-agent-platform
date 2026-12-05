from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.memory.models import UserMemory
from tests.test_agents import create_user

API = "/api/v1/memories"


async def _seed_memory(
    db: AsyncSession,
    *,
    user_id: str,
    content: str,
    kind: str = "fact",
    confidence: float = 0.8,
    conversation_id: str | None = None,
) -> str:
    memory = UserMemory(
        user_id=user_id,
        kind=kind,
        content=content,
        fingerprint=f"fp-{user_id}-{content}",
        conversation_id=conversation_id,
        confidence=confidence,
    )
    db.add(memory)
    await db.flush()
    await db.commit()
    return memory.id


async def test_list_only_own_memories(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, owner, owner_id = await create_user(client, admin)
    _, other, other_id = await create_user(client, admin)
    owner_memory = await _seed_memory(
        db,
        user_id=owner_id,
        content="偏好简洁回答",
        kind="preference",
        confidence=0.9,
        conversation_id="conversation-1",
    )
    await _seed_memory(db, user_id=other_id, content="另一个用户的事实")

    response = await client.get(API, headers=owner)
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body) == 1
    assert body[0] == {
        "id": owner_memory,
        "kind": "preference",
        "content": "偏好简洁回答",
        "confidence": 0.9,
        "conversation_id": "conversation-1",
        "updated_at": body[0]["updated_at"],
    }

    other_response = await client.get(API, headers=other)
    assert other_response.status_code == 200, other_response.text
    assert [item["content"] for item in other_response.json()] == ["另一个用户的事实"]

    anonymous = await client.get(API)
    assert anonymous.status_code == 401, anonymous.text


async def test_cannot_delete_another_users_memory(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, owner, owner_id = await create_user(client, admin)
    _, other, _ = await create_user(client, admin)
    memory_id = await _seed_memory(db, user_id=owner_id, content="仅自己可见")

    denied = await client.delete(f"{API}/{memory_id}", headers=other)
    assert denied.status_code == 404, denied.text

    still_there = await client.get(API, headers=owner)
    assert [item["id"] for item in still_there.json()] == [memory_id]

    deleted = await client.delete(f"{API}/{memory_id}", headers=owner)
    assert deleted.status_code == 204, deleted.text
    assert (await client.get(API, headers=owner)).json() == []


async def test_clear_only_own_memories(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, owner, owner_id = await create_user(client, admin)
    _, other, other_id = await create_user(client, admin)
    await _seed_memory(db, user_id=owner_id, content="事实一")
    await _seed_memory(db, user_id=owner_id, content="事实二")
    await _seed_memory(db, user_id=other_id, content="保留的事实")

    cleared = await client.delete(API, headers=owner)
    assert cleared.status_code == 204, cleared.text
    assert (await client.get(API, headers=owner)).json() == []
    other_body = (await client.get(API, headers=other)).json()
    assert [item["content"] for item in other_body] == ["保留的事实"]


async def test_empty_state(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, headers, _ = await create_user(client, admin)
    assert (await client.get(API, headers=headers)).json() == []
    assert (await client.delete(API, headers=headers)).status_code == 204
    assert (await client.get(API, headers=headers)).json() == []


async def test_delete_unknown_memory_is_404(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, headers, _ = await create_user(client, admin)
    response = await client.delete(f"{API}/no-such-memory", headers=headers)
    assert response.status_code == 404, response.text
