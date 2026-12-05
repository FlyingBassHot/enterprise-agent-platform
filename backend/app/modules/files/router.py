from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_permission
from app.core.contracts import UserContext
from app.infrastructure.database.session import get_db
from app.modules.files.schemas import (
    AuthorizedDirectoryOut,
    DirectoryCreate,
    DirectoryPermissionIn,
    DirectoryPermissionOut,
    FileEntryOut,
    FileListingOut,
    FileMove,
    StorageQuotaOut,
)
from app.modules.files.service import FilesService

router = APIRouter(prefix="/user", tags=["user-files"])


def get_files_service(db: AsyncSession = Depends(get_db)) -> FilesService:
    return FilesService(db)


@router.get("/files", response_model=FileListingOut)
async def list_files(
    path: str = Query(default=""),
    owner_id: str | None = Query(default=None),
    user: UserContext = Depends(require_permission("executions:read")),
    service: FilesService = Depends(get_files_service),
):
    return await service.list_directory(user, path=path, owner_id=owner_id)


@router.post("/files/upload", response_model=FileEntryOut, status_code=201)
async def upload_file(
    file: UploadFile = File(...),
    path: str = Form(...),
    owner_id: str | None = Form(default=None),
    user: UserContext = Depends(require_permission("executions:write")),
    service: FilesService = Depends(get_files_service),
):
    return await service.upload(user, file, path=path, owner_id=owner_id)


@router.post("/files/directories", response_model=FileEntryOut, status_code=201)
async def create_directory(
    payload: DirectoryCreate,
    user: UserContext = Depends(require_permission("executions:write")),
    service: FilesService = Depends(get_files_service),
):
    return await service.create_directory(
        user, path=payload.path, owner_id=payload.owner_id
    )


@router.patch("/files", response_model=FileEntryOut)
async def move_file(
    payload: FileMove,
    user: UserContext = Depends(require_permission("executions:write")),
    service: FilesService = Depends(get_files_service),
):
    return await service.move(
        user,
        path=payload.path,
        new_path=payload.new_path,
        owner_id=payload.owner_id,
    )


@router.delete("/files", status_code=204)
async def delete_file(
    path: str = Query(...),
    owner_id: str | None = Query(default=None),
    user: UserContext = Depends(require_permission("executions:write")),
    service: FilesService = Depends(get_files_service),
):
    await service.delete(user, path=path, owner_id=owner_id)


@router.get("/files/download")
async def download_file(
    path: str = Query(...),
    owner_id: str | None = Query(default=None),
    user: UserContext = Depends(require_permission("executions:read")),
    service: FilesService = Depends(get_files_service),
):
    target = await service.download_path(user, path=path, owner_id=owner_id)
    return FileResponse(target, filename=target.name)


@router.get("/storage/quota", response_model=StorageQuotaOut)
async def get_storage_quota(
    user: UserContext = Depends(require_permission("executions:read")),
    service: FilesService = Depends(get_files_service),
):
    return await service.quota(user)


@router.get(
    "/authorized-directories", response_model=list[AuthorizedDirectoryOut]
)
async def list_authorized_directories(
    user: UserContext = Depends(require_permission("executions:read")),
    service: FilesService = Depends(get_files_service),
):
    return await service.authorized_directories(user)


@router.get(
    "/directories/{directory_id}/permissions",
    response_model=list[DirectoryPermissionOut],
)
async def list_directory_permissions(
    directory_id: str,
    user: UserContext = Depends(require_permission("executions:read")),
    service: FilesService = Depends(get_files_service),
):
    return await service.list_permissions(user, directory_id)


@router.put(
    "/directories/{directory_id}/permissions",
    response_model=DirectoryPermissionOut,
)
async def put_directory_permission(
    directory_id: str,
    payload: DirectoryPermissionIn,
    user: UserContext = Depends(require_permission("executions:write")),
    service: FilesService = Depends(get_files_service),
):
    return await service.put_permission(user, directory_id, payload)


@router.delete(
    "/directories/{directory_id}/permissions/{grantee_id}",
    status_code=204,
)
async def revoke_directory_permission(
    directory_id: str,
    grantee_id: str,
    user: UserContext = Depends(require_permission("executions:write")),
    service: FilesService = Depends(get_files_service),
):
    await service.revoke_permission(user, directory_id, grantee_id)


__all__ = ["get_files_service", "router"]
