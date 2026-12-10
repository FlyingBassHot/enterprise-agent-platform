"""Agent writes into the personal workspace stay visible to the user file API."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import ToolContext, UserContext
from app.core.exceptions import PayloadTooLargeError
from app.modules.files.service import FilesService
from app.modules.tool.builtin.files import (
    delete_file_tool,
    replace_in_file_tool,
    write_file_tool,
)

API = "/api/v1"
MB = 1024 * 1024


async def _actor(client: AsyncClient, headers: dict[str, str]) -> UserContext:
    me = await client.get(f"{API}/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    body = me.json()
    return UserContext(user_id=body["id"], username=body["username"])


def _context(service: FilesService, actor: UserContext, tool_name: str) -> ToolContext:
    return ToolContext(
        user=actor,
        tool_name=tool_name,
        workspace_path=str(service.owner_root(actor.user_id)),
        workspace_writable=True,
        workspace_personal=True,
        workspace_owner_id=actor.user_id,
    )


async def test_agent_write_visible_to_user_api(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    actor = await _actor(client, admin)
    service = FilesService(db)

    empty = await client.get(f"{API}/user/files", headers=admin)
    assert empty.json()["entries"] == []

    written = await write_file_tool(
        {"path": "notes/todo.md", "content": "hello"},
        _context(service, actor, "platform_write_file"),
    )
    assert written == {
        "path": "notes/todo.md",
        "size": 5,
        "created": True,
        "appended": False,
    }

    listing = await client.get(
        f"{API}/user/files", headers=admin, params={"path": "notes"}
    )
    assert [entry["name"] for entry in listing.json()["entries"]] == ["todo.md"]
    fetched = await client.get(
        f"{API}/user/files/download",
        headers=admin,
        params={"path": "notes/todo.md"},
    )
    assert fetched.status_code == 200
    assert fetched.content == b"hello"
    quota = (await client.get(f"{API}/user/storage/quota", headers=admin)).json()
    assert quota["used_bytes"] == 5


async def test_agent_replace_and_delete_visible_to_user_api(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    actor = await _actor(client, admin)
    service = FilesService(db)

    await write_file_tool(
        {"path": "notes/todo.md", "content": "hello world"},
        _context(service, actor, "platform_write_file"),
    )
    await write_file_tool(
        {"path": "notes/other.txt", "content": "other"},
        _context(service, actor, "platform_write_file"),
    )
    replaced = await replace_in_file_tool(
        {"path": "notes/todo.md", "old": "hello", "new": "goodbye"},
        _context(service, actor, "platform_replace_in_file"),
    )
    assert replaced["size"] == len("goodbye world")

    fetched = await client.get(
        f"{API}/user/files/download",
        headers=admin,
        params={"path": "notes/todo.md"},
    )
    assert fetched.content == b"goodbye world"

    deleted = await delete_file_tool(
        {"path": "notes"}, _context(service, actor, "platform_delete_file")
    )
    assert deleted["recursive"] is True
    listing = await client.get(f"{API}/user/files", headers=admin)
    assert listing.json()["entries"] == []
    missing = await client.get(
        f"{API}/user/files/download",
        headers=admin,
        params={"path": "notes/todo.md"},
    )
    assert missing.status_code == 404
    quota = (await client.get(f"{API}/user/storage/quota", headers=admin)).json()
    assert quota["used_bytes"] == 0


async def test_personal_quota_rejects_oversized_agent_write(
    client: AsyncClient,
    admin: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actor = await _actor(client, admin)
    service = FilesService(db)
    monkeypatch.setattr(get_settings(), "user_storage_quota_mb", 1)
    context = _context(service, actor, "platform_write_file")

    # Pre-existing data outside the tool (as a prior agent run would leave it).
    (service.owner_root(actor.user_id) / "big.bin").write_bytes(b"x" * (900 * 1024))
    await FilesService.note_workspace_write(actor)

    with pytest.raises(PayloadTooLargeError, match="Storage quota exceeded"):
        await write_file_tool(
            {"path": "more.bin", "content": "y" * (200 * 1024)}, context
        )
    assert not (service.owner_root(actor.user_id) / "more.bin").exists()

    await write_file_tool({"path": "small.txt", "content": "seed"}, context)
    with pytest.raises(PayloadTooLargeError, match="Storage quota exceeded"):
        await write_file_tool(
            {"path": "small.txt", "content": "z" * (200 * 1024), "append": True},
            context,
        )
    assert (service.owner_root(actor.user_id) / "small.txt").read_bytes() == b"seed"

    # Replacing a file with content of the same size stays inside the quota.
    overwritten = await write_file_tool(
        {"path": "big.bin", "content": "x" * (900 * 1024)}, context
    )
    assert overwritten["created"] is False


async def test_direct_disk_changes_require_invalidate(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    actor = await _actor(client, admin)
    service = FilesService(db)
    root = service.owner_root(actor.user_id)

    assert (await service.list_directory(actor)).entries == []
    (root / "agent.txt").write_bytes(b"0123456789")
    assert (await service.list_directory(actor)).entries == []

    service.invalidate_owner(actor.user_id)
    listing = await service.list_directory(actor)
    assert [entry.name for entry in listing.entries] == ["agent.txt"]
    downloaded = await service.download_path(actor, path="agent.txt")
    assert downloaded.read_bytes() == b"0123456789"
    quota = await service.quota(actor)
    assert quota.used_bytes == 10
    assert quota.file_bytes == 10

    (root / "agent.txt").unlink()
    await FilesService.note_workspace_delete(actor)
    assert (await service.list_directory(actor)).entries == []
    assert (await service.quota(actor)).used_bytes == 0
