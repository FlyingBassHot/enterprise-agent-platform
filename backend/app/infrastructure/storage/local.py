from __future__ import annotations

import asyncio
import os
from pathlib import Path

from app.core.config import get_settings
from app.infrastructure.storage.base import StoredObject
from app.infrastructure.storage.paths import (
    assert_no_symlink,
    owner_from_key,
)
from app.infrastructure.storage.paths import (
    is_shared_object_key as _is_shared_object_key,
)


class LocalFileStorage:
    """Filesystem-backed object storage; key paths are server-generated."""

    def __init__(self, root: str | None = None) -> None:
        self.root = Path(root or get_settings().storage_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        # Reject traversal, symlinked components, and ``users/<a>`` keys that
        # resolve into another owner's subtree. The owner prefix is implied by
        # the server-generated key, so callers cannot opt out.
        return assert_no_symlink(
            self.root,
            key,
            owner_id=owner_from_key(key),
        )

    async def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> StoredObject:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, data)
        return StoredObject(key=key, uri=path.as_uri(), size=len(data), content_type=content_type)

    async def promote(self, source_key: str, target_key: str) -> None:
        """Atomically move a validated temp object into its final key."""

        source = self._path(source_key)
        target = self._path(target_key)
        target.parent.mkdir(parents=True, exist_ok=True)

        def _move() -> None:
            os.replace(source, target)

        await asyncio.to_thread(_move)

    async def get(self, key: str) -> bytes:
        path = self._path(key)
        return await asyncio.to_thread(path.read_bytes)

    def open(self, key: str):
        return self._path(key).open("rb")

    async def delete(self, key: str, *, include_objects: bool = False) -> None:
        # Content-addressed blobs under users/<owner>/objects are shared by
        # knowledge originals and artifacts. Raw deletion (e.g. deleting one
        # document version) must never remove a blob another row still points
        # at; only UserObjectStore/cleanup may do that with include_objects.
        if not include_objects and _is_shared_object_key(key):
            return
        path = self._path(key)
        if path.exists():
            await asyncio.to_thread(path.unlink)


_storage: LocalFileStorage | None = None


def get_storage() -> LocalFileStorage:
    global _storage
    if _storage is None:
        _storage = LocalFileStorage()
    return _storage
