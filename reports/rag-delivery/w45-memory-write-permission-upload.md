# W45 收口：跨用户写授权、seed 保留、个人上传 422

日期：2026-12-10　范围：仅代码与测试，未部署、未重启、未动 `/data`。

## 1. 跨用户写守卫只认 `memory:write_all`（缺陷 1）

`backend/app/modules/memory/router.py`

- `require_memory_admin_write` 不再接受 `is_superuser` 旁路；只接受 `user.has("memory:write_all")`。
- 读守卫未改：`is_superuser or "admin" in roles or has("memory:read_all")`。admin 默认集合含 `memory:read_all`，superuser 亦可读；写入没有被扩大。

## 2. `ensure_seed` 不再抹掉显式授予，并让授予在运行时生效（缺陷 2）

`backend/app/modules/permission/service.py`

- `ensure_seed`：对系统角色先读取库里已有的角色权限码，仅把 `ADMIN_DENIED_PERMISSIONS`（`knowledge:write_all`、`memory:write_all`）中已存在的链接并入默认集合后整体重写。默认集合仍然不含这两个码；`_upsert_permissions` 先删除“已下线”权限行，因此已删除的 code 不会被保留。
- 新增 `PermissionService._explicit_cross_user_grants(role)`：按用户实际持有的角色查 `RolePermission`，只取这两个码。
- `load_context` 用 `role_permissions(role) | explicit` 作为运行时权限。此前 `load_context` 完全按代码内集合计算，DB 授权对请求守卫**根本不可见**，等于任何“显式授予”都不生效；这是让缺陷 2 能端到端成立的必要修复。其他权限仍以代码目录为准，陈旧 DB 行无法扩大角色。

## 3. 个人上传不再急切构造 legacy env embedder（缺陷 3）

`backend/app/modules/knowledge/service.py`

- `_ingestor()` 传 `self._embedding_provider`（注入槽，可能为 `None`），而不是 `self.embeddings` 属性。`DocumentIngestor._embedding_provider()` 已在首次需要时走 `resolve_embedding_binding`（角色绑定优先）。
- `_enqueue_index` 改用新增 `_embedding_generation()`：有注入 provider 时用其 `index_version`，否则 `resolve_embedding_binding` 取 `index_version`，不再为取 generation 而构造 env provider（revise/reprocess 同一 422 类）。

## 4. 测试

- `backend/tests/test_memory_admin_permissions.py`
  - 新增 superuser 无 `memory:write_all` 时跨用户写 403（通过 `require_memory_write`），读仍放行。
  - 新增“授予 → 两次 `ensure_seed` → 仍保留”，且只保留被授予的那一个码；`load_context` 携带该权限。
  - 新增“已下线 code 不复活、默认仍无 `write_all`”。
- `backend/tests/test_memories_api.py`：`test_admin_memory_access_and_audit` 改为先断言 superuser DELETE 403（数据仍在），再给 admin 角色挂 `memory:write_all` 后 DELETE 204。
- `backend/tests/test_personal_knowledge.py`
  - 新增 `bind_mock_embedding_role` 帮助函数（mock provider + `embedding_dimensions` + `/model-roles/embedding`）。
  - 新增 `test_personal_upload_uses_bound_embedding_role_not_env_provider`：把 env embedder 置为生产形态（`openai_compatible` + 空 model + 空 base_url，断言其构造确实抛错），绑定角色后 `POST /api/v1/user/knowledge/documents` 返回 201 并最终 `ready`。

### 回归灵敏度验证

临时把 `_ingestor()` 改回 `embeddings=self.embeddings` 运行该新测试：复现
`422 {"code":"validation_error","message":"embedding_base_url is required when embedding_provider=openai_compatible"}`
（生产为同类 `embedding_model is required`）。恢复后测试 1 passed。

## 5. 待授权：两个范围外测试仍断言旧契约

这两个文件不在本单允许写入清单，未修改；它们因缺陷 1 的修复而红：

1. `backend/tests/test_memory_lifecycle.py::test_admin_cross_user_write_requires_purpose_and_audits` — admin 为 bootstrap superuser，PATCH 期望 422/200，现为 403。
2. `backend/tests/test_memory_scope_api.py::test_clear_by_scope_soft_deletes_and_admin_stats_by_scope` — admin DELETE `/admin/memories/{user_id}/{memory_id}` 期望 204，现为 403。

修复方式（两处相同，先授予再断言写成功，或保留 403 断言）：

```python
from app.modules.permission.models import Permission, RolePermission
from app.modules.permission.repository import PermissionRepository

repo = PermissionRepository(db)
admin_role = await repo.get_role_by_name("admin")
perm = await db.scalar(select(Permission).where(Permission.code == "memory:write_all"))
db.add(RolePermission(role_id=admin_role.id, permission_id=perm.id))
await db.commit()
```

## 6. 风险

- **历史库遗留链接**：若某部署在上一个“seed 剥离 `ADMIN_DENIED`”版本之后从未执行过 `ensure_seed`，其 admin 角色上残留的 `memory:write_all` 链接会被本次保留并生效。当前版本每次启动都会 `ensure_seed` 剥离，正常升级不受影响；这是“保留显式授予”的固有代价。
- **`/auth/me`、用户列表的 `permissions`** 仍来自代码集合（`_user_out`），不会显示运行时生效的显式授予；授权状态以 DB 角色链接为准，UI 可见性未改（避免 `list_users` N+1）。
- 运行时每次鉴权多两次查询（`get_role_by_name` + `role_permission_codes`），用于判定这两个码；`permission/repository.py` 不在允许范围内，未合并为单条 JOIN 查询。
