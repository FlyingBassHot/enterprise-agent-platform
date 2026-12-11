from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import UserContext
from app.core.exceptions import AuthenticationError, PermissionDeniedError
from app.core.security import decode_access_token
from app.infrastructure.database.session import get_db
from app.modules.permission.service import PermissionService

_bearer = HTTPBearer(auto_error=False)


def get_permission_service(db: AsyncSession = Depends(get_db)) -> PermissionService:
    return PermissionService(db)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> UserContext:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError("缺少 Bearer 令牌")
    payload = decode_access_token(credentials.credentials)
    user_id = payload.get("sub")
    if not user_id:
        raise AuthenticationError("无效的令牌主体")
    return await PermissionService(db).load_context(user_id)


def require_permission(*codes: str) -> Callable:
    async def _checker(user: UserContext = Depends(get_current_user)) -> UserContext:
        missing = [code for code in codes if not user.has(code)]
        if missing:
            raise PermissionDeniedError(f"缺少权限：{'、'.join(missing)}")
        return user

    return _checker


async def require_superuser(user: UserContext = Depends(get_current_user)) -> UserContext:
    if not user.is_superuser:
        raise PermissionDeniedError("需要管理员权限")
    return user


def require_role(*roles: str) -> Callable:
    async def _checker(user: UserContext = Depends(get_current_user)) -> UserContext:
        if not user.is_superuser and not set(roles).intersection(user.roles):
            raise PermissionDeniedError("角色权限不足")
        return user

    return _checker
