from __future__ import annotations

import asyncio
import uuid

from httpx import AsyncClient

API = "/api/v1"


async def test_concurrent_prompt_creates_are_unique_and_persisted(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    names = [f"concurrent-prompt-{uuid.uuid4().hex[:10]}" for _ in range(10)]
    responses = await asyncio.gather(
        *[
            client.post(f"{API}/prompts", headers=admin, json={"name": name})
            for name in names
        ]
    )
    assert all(response.status_code == 201 for response in responses), [
        (response.status_code, response.text) for response in responses
    ]
    ids = {response.json()["id"] for response in responses}
    assert len(ids) == len(names)
    assert {response.json()["name"] for response in responses} == set(names)

    listing = await client.get(f"{API}/prompts", headers=admin)
    assert listing.status_code == 200
    persisted = {item["name"] for item in listing.json()}
    assert set(names) <= persisted


async def test_concurrent_artifact_uploads_keep_separate_data(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    payloads = {
        f"concurrent-{uuid.uuid4().hex[:8]}.txt": uuid.uuid4().hex.encode()
        for _ in range(6)
    }
    responses = await asyncio.gather(
        *[
            client.post(
                f"{API}/artifacts",
                headers=admin,
                files={"file": (name, data, "text/plain")},
            )
            for name, data in payloads.items()
        ]
    )
    assert all(response.status_code == 201 for response in responses), [
        (response.status_code, response.text) for response in responses
    ]
    artifacts = {response.json()["id"]: response.json() for response in responses}
    assert len(artifacts) == len(payloads)

    for artifact in artifacts.values():
        download = await client.get(
            f"{API}/artifacts/{artifact["id"]}", headers=admin
        )
        assert download.status_code == 200
        name = artifact["filename"]
        assert download.content == payloads[name]
