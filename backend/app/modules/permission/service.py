from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import UserContext
from app.core.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.security import create_access_token, hash_password, verify_password
from app.modules.permission.models import AccessPolicy, Permission, Role, User
from app.modules.permission.repository import PermissionRepository
from app.modules.permission.schemas import (
    AccessPolicyCreate,
    AccessPolicyOut,
    AccessPolicyUpdate,
    PermissionOut,
    RoleOut,
    UserCreate,
    UserOut,
    UserUpdate,
)

SYSTEM_PERMISSIONS: list[tuple[str, str, str]] = [
    ("agents:read", "查看 Agent", "agent"),
    ("agents:write", "编辑 Agent", "agent"),
    ("agents:publish", "发布 Agent", "agent"),
    ("prompts:read", "查看 Prompt", "prompt"),
    ("prompts:write", "编辑 Prompt", "prompt"),
    ("models:read", "查看模型配置", "model"),
    ("models:write", "编辑模型配置", "model"),
    ("tools:read", "查看工具", "tool"),
    ("tools:write", "编辑工具", "tool"),
    ("tools:admin", "工具安全策略管理", "tool"),
    ("executions:read", "查看执行记录", "execution"),
    ("executions:write", "创建/取消执行", "execution"),
    ("approvals:read", "查看审批", "approval"),
    ("approvals:write", "处理审批", "approval"),
    ("approvals:read_all", "查看所有审批", "approval"),
    ("approvals:override", "审批例外/自批", "approval"),
    ("users:manage", "用户管理", "user"),
    ("roles:manage", "角色管理", "role"),
    ("dashboard:read", "查看仪表盘", "platform"),
    ("audit:read", "访问审计演示", "audit"),
    ("knowledge:read", "查看知识库", "knowledge"),
    ("knowledge:write", "管理知识库与文档", "knowledge"),
    ("knowledge:read_all", "管理员读取他人知识库正文", "knowledge"),
    ("knowledge:write_all", "管理员写入他人知识库", "knowledge"),
    ("memory:read_all", "管理员读取他人长期记忆", "memory"),
    ("memory:write_all", "管理员写入他人长期记忆", "memory"),
    ("skills:read", "查看 Skill", "skill"),
    ("skills:write", "同步与启停 Skill", "skill"),
    ("workflows:read", "查看工作流", "workflow"),
    ("workflows:write", "编辑工作流", "workflow"),
    ("workflows:publish", "发布工作流", "workflow"),
    ("audit:logs:read", "查看审计日志", "audit"),
]

# Cross-user writes are never granted implicitly: an administrator must be
# explicitly granted these on top of the read-all default.
ADMIN_DENIED_PERMISSIONS: frozenset[str] = frozenset(
    {"knowledge:write_all", "memory:write_all"}
)

_BOOTSTRAP_LOCKS: dict[int, asyncio.Lock] = {}


def _bootstrap_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    return _BOOTSTRAP_LOCKS.setdefault(id(loop), asyncio.Lock())

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "admin": {code for code, _name, _resource in SYSTEM_PERMISSIONS}
    - ADMIN_DENIED_PERMISSIONS,
    "user": {
        "executions:read",
        "executions:write",
        "approvals:read",
        "approvals:write",
        "knowledge:read",
        "knowledge:write",
    },
}

ROLE_DESCRIPTIONS: dict[str, str] = {
    "admin": "平台管理员",
    "user": "普通用户",
}


def role_permissions(role: str) -> set[str]:
    """Fixed permission set for one of the two supported roles."""

    return set(ROLE_PERMISSIONS.get(role, set()))


def effective_role(user: User) -> str:
    """Collapse the legacy superuser flag onto the single stored role."""

    return "admin" if user.is_superuser or user.role == "admin" else "user"


class PermissionService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = PermissionRepository(db)

    async def ensure_seed(self) -> None:
        await self._upsert_permissions()
        existing_roles = {role.name: role for role in await self.repo.list_roles()}
        all_permissions = {p.code: p for p in await self.repo.list_permissions()}
        for role_name in ROLE_PERMISSIONS:
            role = existing_roles.get(role_name)
            if role is None:
                role = Role(
                    name=role_name,
                    description=ROLE_DESCRIPTIONS[role_name],
                    is_system=True,
                )
                self.db.add(role)
                await self.db.flush()
            else:
                role.description = ROLE_DESCRIPTIONS[role_name]
                role.is_system = True
            codes = role_permissions(role_name)
            # A deliberate cross-user write grant is an operator decision, not a
            # default: keep the links already stored on the system role so a
            # restart does not silently revoke them. Only the two known codes
            # survive, and only while they exist in the catalogue above.
            explicit = set(await self.repo.role_permission_codes(role.id))
            codes |= explicit & ADMIN_DENIED_PERMISSIONS
            await self.repo.set_role_permissions(
                role.id,
                [all_permissions[code].id for code in codes if code in all_permissions],
            )
        await self.db.commit()

    async def _upsert_permissions(self) -> None:
        known = {code for code, _name, _resource in SYSTEM_PERMISSIONS}
        rows = await self.repo.list_permissions()
        # Permissions that left the code-owned catalogue must disappear from the
        # database as well, otherwise old role links keep granting dead codes.
        stale = [permission.id for permission in rows if permission.code not in known]
        if stale:
            await self.repo.delete_permissions_by_ids(stale)
        existing = {permission.code for permission in rows if permission.code in known}
        for code, name, resource_type in SYSTEM_PERMISSIONS:
            if code not in existing:
                self.db.add(
                    Permission(
                        code=code, name=name, resource_type=resource_type, description=name
                    )
                )
        await self.db.flush()

    async def count_users(self) -> int:
        return await self.repo.count_users()

    async def bootstrap_admin(
        self, username: str, password: str, display_name: str = "", email: str | None = None
    ) -> UserOut:
        async with _bootstrap_lock():
            await self.db.rollback()
            if await self.repo.count_users() > 0:
                raise ConflictError("Platform already initialized")
            await self.ensure_seed()
            user = User(
                username=username,
                password_hash=hash_password(password),
                display_name=display_name or username,
                email=email,
                is_superuser=True,
                role="admin",
            )
            self.db.add(user)
            await self.db.flush()
            await self.db.commit()
            await self._provision_personal_knowledge(user)
            await self._provision_personal_root(user)
            return await self._user_out(user)

    async def authenticate(self, username: str, password: str) -> User:
        user = await self.repo.get_user_by_username(username)
        if user is None or not verify_password(password, user.password_hash):
            raise AuthenticationError("Invalid username or password")
        if not user.is_active:
            raise AuthenticationError("User is disabled")
        user.last_login_at = datetime.now(UTC)
        await self.db.commit()
        return user

    async def issue_token(self, user: User) -> tuple[str, int]:
        from app.core.config import get_settings

        settings = get_settings()
        token = create_access_token(user.id, {"username": user.username})
        return token, settings.access_token_ttl_minutes * 60

    async def _explicit_cross_user_grants(self, role: str) -> set[str]:
        """Stored cross-user write links, restricted to the two gated codes.

        Everything else stays code-owned so a stale database row can never widen
        a role; these two are the only permissions an operator may grant beyond
        the default set, and only on the role the user actually holds.
        """

        role_row = await self.repo.get_role_by_name(role)
        if role_row is None:
            return set()
        stored = set(await self.repo.role_permission_codes(role_row.id))
        return stored & ADMIN_DENIED_PERMISSIONS

    async def load_context(self, user_id: str) -> UserContext:
        user = await self.repo.get_user(user_id)
        if user is None or not user.is_active:
            raise AuthenticationError("User not found or disabled")
        role = effective_role(user)
        permissions = role_permissions(role) | await self._explicit_cross_user_grants(
            role
        )
        return UserContext(
            user_id=user.id,
            username=user.username,
            display_name=user.display_name,
            is_superuser=role == "admin",
            roles=[role],
            permissions=permissions,
            role=role,
            storage_quota_bytes=user.storage_quota_bytes,
            department_id=user.department_id,
            tenant_id=user.tenant_id,
        )

    async def user_out(self, user: User) -> UserOut:
        return await self._user_out(user)

    async def _user_out(self, user: User) -> UserOut:
        role = effective_role(user)
        return UserOut(
            id=user.id,
            username=user.username,
            email=user.email,
            display_name=user.display_name,
            is_active=user.is_active,
            is_superuser=role == "admin",
            role=role,
            status="active" if user.is_active else "disabled",
            avatar=user.avatar or "",
            storage_quota_bytes=user.storage_quota_bytes,
            department_id=user.department_id,
            roles=[role],
            permissions=sorted(role_permissions(role)),
            created_at=user.created_at,
        )

    async def get_user(self, user_id: str) -> UserOut:
        user = await self.repo.get_user(user_id)
        if user is None:
            raise NotFoundError("User not found")
        return await self._user_out(user)

    async def list_users(self) -> list[UserOut]:
        return [await self._user_out(user) for user in await self.repo.list_users()]

    async def create_user(
        self, payload: UserCreate, actor: UserContext | None = None
    ) -> UserOut:
        if actor is not None:
            await self.require_permission(actor, "users:manage")
        actor_admin = self._actor_is_admin(actor)
        explicit_role = "role" in payload.model_fields_set
        role = self._resolve_role(
            payload.role,
            payload.role_names,
            explicit_role=explicit_role,
            default="user",
        )
        if payload.is_superuser:
            if (explicit_role or payload.role_names is not None) and role != "admin":
                raise ValidationError("is_superuser conflicts with role=user")
            role = "admin"
        if role == "admin" and not actor_admin:
            raise PermissionDeniedError("Only an administrator can create an administrator")
        if payload.storage_quota_bytes is not None and not actor_admin:
            raise PermissionDeniedError("Only an administrator can set a storage quota")
        if await self.repo.get_user_by_username(payload.username):
            raise ConflictError("Username already exists")
        user = User(
            username=payload.username,
            password_hash=hash_password(payload.password),
            display_name=payload.display_name or payload.username,
            email=payload.email,
            department_id=payload.department_id,
            is_superuser=role == "admin",
            role=role,
            avatar=payload.avatar,
            storage_quota_bytes=payload.storage_quota_bytes,
        )
        self.db.add(user)
        await self.db.flush()
        await self.db.commit()
        await self._provision_personal_knowledge(user)
        await self._provision_personal_root(user)
        return await self._user_out(user)

    async def _provision_personal_knowledge(self, user: User) -> None:
        """Every registered user gets exactly one private personal library."""

        from app.modules.knowledge.service import ensure_personal_base

        await ensure_personal_base(
            self.db,
            user_id=user.id,
            username=user.username,
            display_name=user.display_name,
            tenant_id=user.tenant_id,
        )

    async def _provision_personal_root(self, user: User) -> None:
        """Every registered user gets a personal workspace root."""

        from app.modules.workspace.service import WorkspaceService

        await WorkspaceService(self.db).ensure_personal_root(user.id, user.username)

    @staticmethod
    def _actor_is_admin(actor: UserContext | None) -> bool:
        if actor is None:
            return False
        return actor.role == "admin" or actor.is_superuser or "admin" in actor.roles

    @staticmethod
    def _resolve_role(
        role: str,
        role_names: list[str] | None,
        *,
        explicit_role: bool,
        default: str | None,
    ) -> str | None:
        alias: str | None = None
        if role_names is not None:
            if len(role_names) != 1:
                raise ValidationError("Exactly one role is allowed: admin or user")
            alias = role_names[0]
            if alias not in ROLE_PERMISSIONS:
                raise ValidationError(f"Unknown role: {alias}")
        if explicit_role:
            if role not in ROLE_PERMISSIONS:
                raise ValidationError(f"Unknown role: {role}")
            if alias is not None and alias != role:
                raise ValidationError("role and role_names conflict")
            return role
        if alias is not None:
            return alias
        return default

    async def update_user(
        self, user_id: str, payload: UserUpdate, actor: UserContext | None = None
    ) -> UserOut:
        user = await self.repo.get_user(user_id)
        if user is None:
            raise NotFoundError("User not found")
        if actor is not None:
            await self.require_permission(actor, "users:manage")
        actor_admin = self._actor_is_admin(actor)
        is_self = actor is not None and actor.user_id == user_id
        if effective_role(user) == "admin" and not actor_admin:
            raise PermissionDeniedError("Only an administrator can modify an administrator")
        if payload.role_names is not None or "role" in payload.model_fields_set:
            if not actor_admin:
                raise PermissionDeniedError("Only an administrator can change roles")
        if payload.is_superuser is not None and not actor_admin:
            raise PermissionDeniedError("Only an administrator can change superuser status")
        if payload.storage_quota_bytes is not None and not actor_admin:
            raise PermissionDeniedError("Only an administrator can change a storage quota")
        if payload.is_active is not None and not actor_admin:
            raise PermissionDeniedError("Only an administrator can change account status")

        explicit_role = "role" in payload.model_fields_set and payload.role is not None
        current_role = effective_role(user)
        new_role = current_role
        if explicit_role or payload.role_names is not None or payload.is_superuser is not None:
            selected = self._resolve_role(
                payload.role or "user",
                payload.role_names,
                explicit_role=explicit_role,
                default=None,
            )
            if payload.is_superuser is not None:
                implied = "admin" if payload.is_superuser else "user"
                if selected is not None and selected != implied:
                    raise ValidationError("is_superuser conflicts with role")
                selected = selected or implied
            if selected is not None:
                new_role = selected

        new_active = user.is_active if payload.is_active is None else payload.is_active
        if current_role == "admin" and user.is_active and (
            new_role != "admin" or not new_active
        ):
            if await self.repo.count_active_admins() <= 1:
                raise ValidationError("The last active administrator cannot be demoted or disabled")
        if is_self and payload.is_active is False:
            raise PermissionDeniedError("You cannot deactivate your own account")

        if payload.display_name is not None:
            user.display_name = payload.display_name
        if payload.email is not None:
            user.email = payload.email
        if payload.avatar is not None:
            user.avatar = payload.avatar
        if payload.storage_quota_bytes is not None:
            user.storage_quota_bytes = payload.storage_quota_bytes
        if payload.is_active is not None:
            user.is_active = payload.is_active
        if payload.department_id is not None:
            user.department_id = payload.department_id
        if payload.password:
            user.password_hash = hash_password(payload.password)
        user.role = new_role
        user.is_superuser = new_role == "admin"
        await self.db.commit()
        return await self._user_out(user)

    async def list_roles(self) -> list[RoleOut]:
        result: list[RoleOut] = []
        for role in await self.repo.list_roles():
            if role.name not in ROLE_PERMISSIONS:
                continue
            result.append(
                RoleOut(
                    id=role.id,
                    name=role.name,
                    description=ROLE_DESCRIPTIONS[role.name],
                    is_system=role.is_system,
                    permissions=sorted(role_permissions(role.name)),
                    created_at=role.created_at,
                )
            )
        return result

    async def list_permissions(self) -> list[PermissionOut]:
        return [
            PermissionOut.model_validate(permission)
            for permission in await self.repo.list_permissions()
        ]

    async def require_permission(self, user: UserContext, code: str) -> None:
        if not user.has(code):
            raise PermissionDeniedError(f"Missing permission: {code}")

    async def policy_effect(
        self,
        user: UserContext,
        *,
        resource_type: str,
        resource_id: str,
        action: str,
    ) -> bool | None:
        """Return an explicit ABAC decision, or None when no policy matches."""

        matches: list[AccessPolicy] = []
        for policy in await self.repo.list_policies(enabled_only=True):
            if policy.resource_type not in {resource_type, "*"}:
                continue
            if policy.action not in {action, "*"}:
                continue
            if policy.subject_roles and not set(policy.subject_roles).intersection(user.roles):
                continue
            if policy.subject_departments and user.department_id not in policy.subject_departments:
                continue
            if policy.tenant_ids and user.tenant_id not in policy.tenant_ids:
                continue
            if policy.resource_ids and resource_id not in policy.resource_ids:
                continue
            matches.append(policy)
        if not matches:
            return None
        matches.sort(key=lambda item: (-item.priority, 0 if item.effect == "deny" else 1))
        return matches[0].effect == "allow"

    async def can_access_resource(
        self,
        user: UserContext,
        *,
        resource_type: str,
        resource_id: str,
        action: str = "read",
        owner_id: str | None = None,
    ) -> bool:
        effect = await self.policy_effect(
            user,
            resource_type=resource_type,
            resource_id=resource_id,
            action=action,
        )
        if effect is not None:
            return effect
        if user.has(f"{resource_type}:manage"):
            return True
        if owner_id and owner_id == user.user_id:
            return True
        grants = await self.repo.resource_permissions_for(resource_type, resource_id)
        role_names = set(user.roles)
        for grant in grants:
            if grant.subject_type == "user":
                if grant.subject_id != user.user_id:
                    continue
            elif grant.subject_type == "role":
                if grant.subject_id not in role_names:
                    continue
            else:
                continue
            if "*" in grant.actions or action in grant.actions:
                return True
        return False

    async def decide_resource_access(
        self,
        user: UserContext,
        *,
        resource_type: str,
        resource_id: str,
        action: str = "read",
        owner_id: str | None = None,
    ):
        """Structured verdict; the raising helper below delegates to this."""

        from app.core.policy import allow, deny

        allowed = await self.can_access_resource(
            user,
            resource_type=resource_type,
            resource_id=resource_id,
            action=action,
            owner_id=owner_id,
        )
        if allowed:
            return allow(f"{action} {resource_type} {resource_id}")
        return deny(
            "permission_denied",
            f"No {action} access to {resource_type} {resource_id}",
        )

    async def require_resource_access(
        self,
        user: UserContext,
        *,
        resource_type: str,
        resource_id: str,
        action: str = "read",
        owner_id: str | None = None,
    ) -> None:
        decision = await self.decide_resource_access(
            user,
            resource_type=resource_type,
            resource_id=resource_id,
            action=action,
            owner_id=owner_id,
        )
        if not decision.allowed:
            raise PermissionDeniedError(decision.reason)

    async def list_policies(self, actor: UserContext) -> list[AccessPolicyOut]:
        await self.require_permission(actor, "roles:manage")
        return [
            AccessPolicyOut.model_validate(policy)
            for policy in await self.repo.list_policies()
        ]

    async def create_policy(
        self, actor: UserContext, payload: AccessPolicyCreate
    ) -> AccessPolicyOut:
        await self.require_permission(actor, "roles:manage")
        if await self.repo.get_policy_by_name(payload.name):
            raise ConflictError("Access policy name already exists")
        policy = AccessPolicy(**payload.model_dump())
        self.db.add(policy)
        await self.db.commit()
        await self.db.refresh(policy)
        return AccessPolicyOut.model_validate(policy)

    async def update_policy(
        self, actor: UserContext, policy_id: str, payload: AccessPolicyUpdate
    ) -> AccessPolicyOut:
        await self.require_permission(actor, "roles:manage")
        policy = await self.repo.get_policy(policy_id)
        if policy is None:
            raise NotFoundError("Access policy not found")
        for key, value in payload.model_dump(exclude_unset=True).items():
            if value is not None:
                setattr(policy, key, value)
        await self.db.commit()
        return AccessPolicyOut.model_validate(policy)

    async def delete_policy(self, actor: UserContext, policy_id: str) -> None:
        await self.require_permission(actor, "roles:manage")
        policy = await self.repo.get_policy(policy_id)
        if policy is None:
            raise NotFoundError("Access policy not found")
        await self.db.delete(policy)
        await self.db.commit()

    async def grant(self, payload, created_by: str | None = None):  # noqa: ANN001
        grant = await self.repo.grant_resource_permission(
            resource_type=payload.resource_type,
            resource_id=payload.resource_id,
            subject_type=payload.subject_type,
            subject_id=payload.subject_id,
            actions=payload.actions,
            created_by=created_by,
        )
        await self.db.commit()
        return grant
