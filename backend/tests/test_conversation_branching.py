from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.execution.models import Artifact, Conversation
from app.modules.execution.repository import ExecutionRepository
from tests.test_agents import create_user  # noqa: F401  (registers models)
from tests.test_workspace import published_agent, wait_for_execution

API = "/api/v1"
WORKSPACES = f"{API}/workspaces"


async def current_user_id(client: AsyncClient, headers: dict[str, str]) -> str:
    response = await client.get(f"{API}/auth/me", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def create_conversation(
    client: AsyncClient, headers: dict[str, str], agent_id: str, title: str = "source"
) -> dict:
    response = await client.post(
        f"{WORKSPACES}/agents/{agent_id}/conversations",
        headers=headers,
        json={"title": title},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def branch(
    client: AsyncClient,
    headers: dict[str, str],
    agent_id: str,
    conversation_id: str,
    **payload,
):
    return await client.post(
        f"{WORKSPACES}/agents/{agent_id}/conversations/{conversation_id}/branches",
        headers=headers,
        json=payload,
    )


async def source_messages(
    client: AsyncClient, headers: dict[str, str], agent_id: str, conversation_id: str
) -> list[dict]:
    response = await client.get(
        f"{WORKSPACES}/agents/{agent_id}/conversations/{conversation_id}/messages",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_branch_copies_prefix_and_leaves_source_untouched(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await published_agent(client, admin)
    conversation = await create_conversation(client, admin, agent["id"])
    repo = ExecutionRepository(db)
    base = datetime(2026, 1, 1, tzinfo=UTC)
    tool_calls = [
        {"id": "call-1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
    ]
    first = await repo.add_message(
        conversation_id=conversation["id"],
        role="user",
        content="first question",
        created_at=base,
    )
    second = await repo.add_message(
        conversation_id=conversation["id"],
        role="assistant",
        content="first answer",
        tool_calls=tool_calls,
        created_at=base + timedelta(seconds=1),
    )
    await repo.add_message(
        conversation_id=conversation["id"],
        role="tool",
        content="tool output",
        created_at=base + timedelta(seconds=2),
    )
    last = await repo.add_message(
        conversation_id=conversation["id"],
        role="user",
        content="second question",
        created_at=base + timedelta(seconds=3),
    )
    await db.commit()
    before = await source_messages(client, admin, agent["id"], conversation["id"])

    response = await branch(
        client,
        admin,
        agent["id"],
        conversation["id"],
        message_id=second.id,
        title="try again",
    )
    assert response.status_code == 201, response.text
    branched = response.json()
    assert branched["id"] != conversation["id"]
    assert branched["agent_id"] == agent["id"]
    assert branched["title"] == "try again"
    assert branched["parent_conversation_id"] == conversation["id"]
    assert branched["branch_from_message_id"] == second.id
    assert branched["copied_message_count"] == 2

    copied = await source_messages(client, admin, agent["id"], branched["id"])
    assert [row["role"] for row in copied] == ["user", "assistant"]
    assert [row["content"] for row in copied] == ["first question", "first answer"]
    assert copied[1]["tool_calls"] == tool_calls
    assert all(row["execution_id"] is None for row in copied)
    assert {row["id"] for row in copied}.isdisjoint(
        {first.id, second.id, last.id}
    )

    after = await source_messages(client, admin, agent["id"], conversation["id"])
    assert after == before
    assert len(after) == 4


async def test_branch_without_message_copies_all_and_rewrites_artifact_markers(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await published_agent(client, admin)
    conversation = await create_conversation(client, admin, agent["id"])
    owner_id = await current_user_id(client, admin)
    artifact = Artifact(
        owner_id=owner_id,
        filename="report.csv",
        content_type="text/csv",
        size=5,
        storage_key="artifacts/source/report.csv",
        conversation_id=conversation["id"],
    )
    db.add(artifact)
    await db.flush()
    repo = ExecutionRepository(db)
    await repo.add_message(
        conversation_id=conversation["id"],
        role="user",
        content=f"[附件] report.csv artifact_id={artifact.id}",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    await db.commit()

    response = await branch(client, admin, agent["id"], conversation["id"])
    assert response.status_code == 201, response.text
    branched = response.json()
    assert branched["copied_message_count"] == 1
    assert branched["branch_from_message_id"] is None
    assert branched["parent_conversation_id"] == conversation["id"]

    copied = await source_messages(client, admin, agent["id"], branched["id"])
    assert len(copied) == 1
    copied_artifact_id = copied[0]["content"].split("artifact_id=")[1]
    assert copied_artifact_id != artifact.id
    meta = await client.get(f"{API}/artifacts/{copied_artifact_id}/meta", headers=admin)
    assert meta.status_code == 200, meta.text
    copied_artifact = meta.json()
    assert copied_artifact["conversation_id"] == branched["id"]
    assert copied_artifact["storage_key"] == artifact.storage_key
    assert copied_artifact["owner_id"] == artifact.owner_id
    assert f"artifact_id={artifact.id}" not in copied[0]["content"]

    source = await source_messages(client, admin, agent["id"], conversation["id"])
    assert source[0]["content"] == f"[附件] report.csv artifact_id={artifact.id}"


async def test_branch_conversation_accepts_new_executions(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await published_agent(client, admin)
    conversation = await create_conversation(client, admin, agent["id"])
    repo = ExecutionRepository(db)
    await repo.add_message(
        conversation_id=conversation["id"],
        role="user",
        content="original question",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    await repo.add_message(
        conversation_id=conversation["id"],
        role="assistant",
        content="original answer",
        created_at=datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC),
    )
    await db.commit()

    branched = await branch(client, admin, agent["id"], conversation["id"])
    assert branched.status_code == 201, branched.text
    branch_id = branched.json()["id"]

    execution = await client.post(
        f"{API}/executions",
        headers=admin,
        json={
            "agent_id": agent["id"],
            "conversation_id": branch_id,
            "input": "continue on the branch",
        },
    )
    assert execution.status_code == 201, execution.text
    await wait_for_execution(client, admin, execution.json()["id"])

    messages = await source_messages(client, admin, agent["id"], branch_id)
    assert messages[0]["content"] == "original question"
    assert messages[1]["content"] == "original answer"
    assert any(row["content"] == "continue on the branch" for row in messages)


async def test_branch_missing_message_is_404(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent = await published_agent(client, admin)
    conversation = await create_conversation(client, admin, agent["id"])

    response = await branch(
        client,
        admin,
        agent["id"],
        conversation["id"],
        message_id=str(uuid.uuid4()),
    )
    assert response.status_code == 404, response.text


async def test_branch_denies_other_users(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await published_agent(client, admin, required_permissions=[])
    conversation = await create_conversation(client, admin, agent["id"], title="private")
    await ExecutionRepository(db).add_message(
        conversation_id=conversation["id"],
        role="user",
        content="secret",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    await db.commit()
    _, other_headers, _ = await create_user(client, admin)

    response = await branch(
        client, other_headers, agent["id"], conversation["id"]
    )
    assert response.status_code in {403, 404}, response.text

    conversations = await db.execute(
        Conversation.__table__.select().where(
            Conversation.parent_conversation_id == conversation["id"]
        )
    )
    assert conversations.first() is None


def test_metadata_has_branch_columns_and_single_alembic_head() -> None:
    columns = Conversation.__table__.columns
    assert "parent_conversation_id" in columns
    assert "branch_from_message_id" in columns
    assert columns["parent_conversation_id"].nullable
    assert columns["branch_from_message_id"].nullable

    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    script = ScriptDirectory.from_config(config)
    heads = script.get_heads()
    assert len(heads) == 1
    branch = script.get_revision("b8c9d0e1f2a3")
    assert branch is not None
    assert branch.down_revision == "d4e5f6a7b8c9"
    # The single head must descend from the conversation-branch revision.
    ancestors = {rev.revision for rev in script.iterate_revisions(heads[0], "base")}
    assert "b8c9d0e1f2a3" in ancestors
