from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.files.models import KIND_FILE, DirectoryPermission, FileMetadata


class FilesRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ----------------------------------------------------------------- metadata

    async def get_entry(self, owner_id: str, virtual_path: str) -> FileMetadata | None:
        return await self.db.scalar(
            select(FileMetadata).where(
                FileMetadata.owner_id == owner_id,
                FileMetadata.virtual_path == virtual_path,
            )
        )

    async def get_entry_by_id(self, entry_id: str) -> FileMetadata | None:
        return await self.db.get(FileMetadata, entry_id)

    async def list_owner_entries(self, owner_id: str) -> list[FileMetadata]:
        return list(
            (
                await self.db.scalars(
                    select(FileMetadata)
                    .where(FileMetadata.owner_id == owner_id)
                    .order_by(FileMetadata.virtual_path)
                )
            ).all()
        )

    async def list_children(self, owner_id: str, parent_id: str) -> list[FileMetadata]:
        return list(
            (
                await self.db.scalars(
                    select(FileMetadata)
                    .where(
                        FileMetadata.owner_id == owner_id,
                        FileMetadata.parent_id == parent_id,
                    )
                    .order_by(FileMetadata.kind.desc(), FileMetadata.name)
                )
            ).all()
        )

    async def list_subtree(self, owner_id: str, virtual_path: str) -> list[FileMetadata]:
        prefix = f"{virtual_path}/"
        return list(
            (
                await self.db.scalars(
                    select(FileMetadata)
                    .where(
                        FileMetadata.owner_id == owner_id,
                        (FileMetadata.virtual_path == virtual_path)
                        | FileMetadata.virtual_path.startswith(prefix),
                    )
                    .order_by(FileMetadata.virtual_path)
                )
            ).all()
        )

    async def list_directories(
        self, owner_id: str, virtual_paths: list[str]
    ) -> list[FileMetadata]:
        if not virtual_paths:
            return []
        return list(
            (
                await self.db.scalars(
                    select(FileMetadata).where(
                        FileMetadata.owner_id == owner_id,
                        FileMetadata.virtual_path.in_(virtual_paths),
                    )
                )
            ).all()
        )

    def add(self, entry: FileMetadata) -> FileMetadata:
        self.db.add(entry)
        return entry

    async def sum_file_sizes(self, owner_id: str) -> int:
        return int(
            await self.db.scalar(
                select(func.coalesce(func.sum(FileMetadata.size), 0)).where(
                    FileMetadata.owner_id == owner_id,
                    FileMetadata.kind == KIND_FILE,
                )
            )
            or 0
        )

    # -------------------------------------------------------------- permissions

    async def get_permission(
        self, directory_id: str, grantee_id: str
    ) -> DirectoryPermission | None:
        return await self.db.scalar(
            select(DirectoryPermission).where(
                DirectoryPermission.directory_id == directory_id,
                DirectoryPermission.grantee_id == grantee_id,
            )
        )

    async def list_directory_permissions(
        self, directory_id: str
    ) -> list[DirectoryPermission]:
        return list(
            (
                await self.db.scalars(
                    select(DirectoryPermission)
                    .where(DirectoryPermission.directory_id == directory_id)
                    .order_by(DirectoryPermission.created_at)
                )
            ).all()
        )

    async def permissions_for_directories(
        self, directory_ids: list[str], grantee_id: str
    ) -> list[DirectoryPermission]:
        if not directory_ids:
            return []
        return list(
            (
                await self.db.scalars(
                    select(DirectoryPermission).where(
                        DirectoryPermission.directory_id.in_(directory_ids),
                        DirectoryPermission.grantee_id == grantee_id,
                    )
                )
            ).all()
        )

    async def grants_for_grantee(
        self, grantee_id: str
    ) -> list[tuple[DirectoryPermission, FileMetadata]]:
        rows = (
            await self.db.execute(
                select(DirectoryPermission, FileMetadata)
                .join(FileMetadata, FileMetadata.id == DirectoryPermission.directory_id)
                .where(DirectoryPermission.grantee_id == grantee_id)
                .order_by(FileMetadata.virtual_path)
            )
        ).all()
        return [(permission, directory) for permission, directory in rows]

    async def delete_permissions_for_directory(self, directory_id: str) -> None:
        await self.db.execute(
            delete(DirectoryPermission).where(
                DirectoryPermission.directory_id == directory_id
            )
        )

    async def delete_permission(self, permission: DirectoryPermission) -> None:
        await self.db.delete(permission)
        await self.db.flush()


__all__ = ["FilesRepository"]
