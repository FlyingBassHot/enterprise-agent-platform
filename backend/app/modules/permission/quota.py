"""Per-user storage quota resolution.

A user-specific limit wins; otherwise the platform default
``APP_USER_STORAGE_QUOTA_MB`` applies. File and artifact modules should call
:func:`effective_quota_bytes` instead of reading the setting directly.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.permission.models import User


async def effective_quota_bytes(db: AsyncSession, user_id: str) -> int:
    user = await db.get(User, user_id)
    if user is not None and user.storage_quota_bytes is not None:
        return max(0, int(user.storage_quota_bytes))
    return max(0, int(get_settings().user_storage_quota_mb)) * 1024 * 1024
