from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.core.config import get_settings
from tests.test_agents import create_user

API = "/api/v1"
USER = f"{API}/user"
MB = 1024 * 1024


async def upload(
    client: AsyncClient,
    headers: dict[str, str],
    path: str,
    data: bytes,
    *,
    owner_id: str | None = None,
):
    form = {"path": path}
    if owner_id is not None:
        form["owner_id"] = owner_id
    return await client.post(
        f"{USER}/files/upload",
        headers=headers,
        data=form,
        files={"file": (path.rsplit("/", 1)[-1], data, "application/octet-stream")},
    )


async def make_dir(
    client: AsyncClient,
    headers: dict[str, str],
    path: str,
    *,
    owner_id: str | None = None,
):
    payload: dict[str, str] = {"path": path}
    if owner_id is not None:
        payload["owner_id"] = owner_id
    return await client.post(f"{USER}/files/directories", headers=headers, json=payload)


async def list_files(
    client: AsyncClient,
    headers: dict[str, str],
    path: str = "",
    *,
    owner_id: str | None = None,
):
    params: dict[str, str] = {"path": path}
    if owner_id is not None:
        params["owner_id"] = owner_id
    return await client.get(f"{USER}/files", headers=headers, params=params)


async def download(
    client: AsyncClient,
    headers: dict[str, str],
    path: str,
    *,
    owner_id: str | None = None,
):
    params: dict[str, str] = {"path": path}
    if owner_id is not None:
        params["owner_id"] = owner_id
    return await client.get(f"{USER}/files/download", headers=headers, params=params)


async def grant(
    client: AsyncClient,
    headers: dict[str, str],
    directory_id: str,
    grantee_id: str,
    *,
    allow: list[str],
    deny: list[str] | None = None,
    inherit: bool = True,
):
    return await client.put(
        f"{USER}/directories/{directory_id}/permissions",
        headers=headers,
        json={
            "grantee_id": grantee_id,
            "allow": allow,
            "deny": deny or [],
            "inherit": inherit,
        },
    )


async def test_upload_list_download_rename_delete(client: AsyncClient, admin) -> None:
    _, a, a_id = await create_user(client, admin)

    assert (await make_dir(client, a, "docs")).status_code == 201
    created = await upload(client, a, "docs/a.txt", b"hello")
    assert created.status_code == 201, created.text
    entry = created.json()
    assert entry["kind"] == "file"
    assert entry["path"] == "docs/a.txt"
    assert entry["owner_id"] == a_id

    listed = await list_files(client, a, "docs")
    assert listed.status_code == 200, listed.text
    assert [item["name"] for item in listed.json()["entries"]] == ["a.txt"]

    fetched = await download(client, a, "docs/a.txt")
    assert fetched.status_code == 200
    assert fetched.content == b"hello"

    moved = await client.patch(
        f"{USER}/files",
        headers=a,
        json={"path": "docs/a.txt", "new_path": "docs/b.txt"},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["id"] == entry["id"]
    assert moved.json()["path"] == "docs/b.txt"
    assert (await download(client, a, "docs/a.txt")).status_code == 404
    assert (await download(client, a, "docs/b.txt")).content == b"hello"

    deleted = await client.delete(
        f"{USER}/files", headers=a, params={"path": "docs/b.txt"}
    )
    assert deleted.status_code == 204
    assert (await download(client, a, "docs/b.txt")).status_code == 404
    assert (await list_files(client, a, "docs")).json()["entries"] == []

    quota = await client.get(f"{USER}/storage/quota", headers=a)
    assert quota.status_code == 200
    assert quota.json()["used_bytes"] == 0
    assert quota.json()["file_bytes"] == 0


async def test_quota_rejects_and_releases_reservation(
    client: AsyncClient, admin, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, a, _ = await create_user(client, admin)
    monkeypatch.setattr(get_settings(), "user_storage_quota_mb", 1)

    too_big = await upload(client, a, "big.bin", b"x" * (2 * MB))
    assert too_big.status_code == 413, too_big.text

    quota = (await client.get(f"{USER}/storage/quota", headers=a)).json()
    assert quota["used_bytes"] == 0
    assert quota["limit_bytes"] == 1 * MB

    small = await upload(client, a, "small.bin", b"y" * 1024)
    assert small.status_code == 201, small.text
    quota = (await client.get(f"{USER}/storage/quota", headers=a)).json()
    assert quota["used_bytes"] == 1024

    replaced = await upload(client, a, "small.bin", b"z" * 2048)
    assert replaced.status_code == 201, replaced.text
    quota = (await client.get(f"{USER}/storage/quota", headers=a)).json()
    assert quota["used_bytes"] == 2048


async def test_quota_concurrent_uploads_do_not_oversubscribe(
    client: AsyncClient, admin, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, a, _ = await create_user(client, admin)
    monkeypatch.setattr(get_settings(), "user_storage_quota_mb", 1)

    first, second = await asyncio.gather(
        upload(client, a, "one.bin", b"a" * (800 * 1024)),
        upload(client, a, "two.bin", b"b" * (800 * 1024)),
    )
    assert sorted([first.status_code, second.status_code]) == [201, 413]

    quota = (await client.get(f"{USER}/storage/quota", headers=a)).json()
    assert quota["used_bytes"] <= 1 * MB
    assert quota["used_bytes"] == 800 * 1024
    listing = await list_files(client, a, "")
    assert len(listing.json()["entries"]) == 1


async def test_acl_read_write_deny_revoke(client: AsyncClient, admin) -> None:
    _, a, a_id = await create_user(client, admin)
    _, b, b_id = await create_user(client, admin)

    research = await make_dir(client, a, "research")
    private = await make_dir(client, a, "research/private")
    sibling = await make_dir(client, a, "sibling")
    assert (await upload(client, a, "research/share.txt", b"original")).status_code == 201
    assert (
        await upload(client, a, "research/private/secret.txt", b"secret")
    ).status_code == 201
    assert (await upload(client, a, "sibling/other.txt", b"other")).status_code == 201

    allowed = await grant(
        client, a, research.json()["id"], b_id, allow=["READ"]
    )
    assert allowed.status_code == 200, allowed.text

    authorized = await client.get(f"{USER}/authorized-directories", headers=b)
    assert authorized.status_code == 200
    shared = authorized.json()
    assert [item["directory_id"] for item in shared] == [research.json()["id"]]
    assert shared[0]["permissions"] == ["READ"]

    listed = await list_files(client, b, "research", owner_id=a_id)
    assert listed.status_code == 200, listed.text
    assert listed.json()["owner_id"] == a_id
    assert "share.txt" in {item["name"] for item in listed.json()["entries"]}

    # Without owner_id the shared path is still resolvable for the grantee.
    fallback = await list_files(client, b, "research")
    assert fallback.status_code == 200, fallback.text
    assert fallback.json()["owner_id"] == a_id

    read = await download(client, b, "research/share.txt", owner_id=a_id)
    assert read.status_code == 200
    assert read.content == b"original"

    assert (
        await upload(client, b, "research/new.txt", b"nope", owner_id=a_id)
    ).status_code == 403
    assert (
        await upload(client, b, "research/share.txt", b"nope", owner_id=a_id)
    ).status_code == 403

    assert (
        await grant(
            client, a, research.json()["id"], b_id, allow=["READ", "WRITE"]
        )
    ).status_code == 200
    overwritten = await upload(
        client, b, "research/share.txt", b"edited", owner_id=a_id
    )
    assert overwritten.status_code == 201, overwritten.text
    assert (await download(client, a, "research/share.txt")).content == b"edited"

    denied = await grant(
        client,
        a,
        private.json()["id"],
        b_id,
        allow=[],
        deny=["READ"],
    )
    assert denied.status_code == 200, denied.text
    assert (
        await list_files(client, b, "research/private", owner_id=a_id)
    ).status_code == 403
    assert (
        await download(client, b, "research/private/secret.txt", owner_id=a_id)
    ).status_code == 403
    # The explicitly denied child must not hide the parent grant.
    assert (await list_files(client, b, "research", owner_id=a_id)).status_code == 200

    # Ungranted siblings are not reachable.
    assert (await list_files(client, b, "sibling", owner_id=a_id)).status_code == 403
    assert (
        await download(client, b, "sibling/other.txt", owner_id=a_id)
    ).status_code == 403
    assert sibling.json()["id"] != research.json()["id"]

    revoked = await client.delete(
        f"{USER}/directories/{research.json()['id']}/permissions/{b_id}",
        headers=a,
    )
    assert revoked.status_code == 204
    assert (
        await list_files(client, b, "research", owner_id=a_id)
    ).status_code == 403
    assert (
        await download(client, b, "research/share.txt", owner_id=a_id)
    ).status_code == 403
    assert (await client.get(f"{USER}/authorized-directories", headers=b)).json() == []


async def test_directory_id_survives_rename(client: AsyncClient, admin) -> None:
    _, a, a_id = await create_user(client, admin)
    _, b, b_id = await create_user(client, admin)

    docs = await make_dir(client, a, "docs")
    assert (await upload(client, a, "docs/note.txt", b"note")).status_code == 201
    assert (await grant(client, a, docs.json()["id"], b_id, allow=["READ"])).status_code == 200

    moved = await client.patch(
        f"{USER}/files",
        headers=a,
        json={"path": "docs", "new_path": "papers"},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["id"] == docs.json()["id"]

    assert (
        await list_files(client, b, "papers", owner_id=a_id)
    ).status_code == 200
    assert (
        await download(client, b, "papers/note.txt", owner_id=a_id)
    ).content == b"note"

    perms = await client.get(
        f"{USER}/directories/{docs.json()['id']}/permissions", headers=a
    )
    assert perms.status_code == 200
    assert [item["grantee_id"] for item in perms.json()] == [b_id]


async def test_path_traversal_and_symlink_escape_rejected(
    client: AsyncClient, admin
) -> None:
    _, a, a_id = await create_user(client, admin)
    assert (await make_dir(client, a, "docs")).status_code == 201

    assert (await list_files(client, a, "../etc")).status_code == 422
    assert (
        await upload(client, a, "../escape.txt", b"x")
    ).status_code == 422
    assert (await make_dir(client, a, "../escape")).status_code == 422
    assert (
        await download(client, a, "/etc/passwd")
    ).status_code == 422

    data_root = Path(get_settings().storage_dir) / "users" / a_id / "data"
    link = data_root / "passwd-link"
    link.symlink_to("/etc/passwd")
    try:
        assert (await download(client, a, "passwd-link")).status_code == 422
        assert (await list_files(client, a, "")).status_code == 200
    finally:
        link.unlink(missing_ok=True)
