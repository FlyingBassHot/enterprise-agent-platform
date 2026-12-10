# W46：普通用户自批 + 显式审批审计

日期：2026-12-10　范围：后端与测试；未部署、未重启容器、未迁移、未提交 git。

## 1. `user` 角色默认获得 `approvals:write`

`backend/app/modules/permission/service.py`

- `ROLE_PERMISSIONS["user"]` 新增 `approvals:write`，保留 `approvals:read`。
- 未授予 `approvals:read_all` / `approvals:override`；权限码仍在目录中，admin 行为不变。
- 系统角色 seed 每次启动按代码集合重写，因此已有库重启后普通用户自动获得该码（无需迁移）。

## 2. 删除“禁止自批”，保留跨用户检查

`backend/app/modules/execution/service.py::resolve_approval`

- 入口仍是 `_require(actor, "approvals:write")`。
- 删除 `execution.user_id == actor.user_id and not can_override → 403` 分支；`can_override` 局部变量一并移除，权限码 `approvals:override` 保留。
- 保留：非 owner 且无 `approvals:read_all` 时必须通过 `require_resource_access(... action="write")`。
- 已 resolved 再批仍在入口与条件 UPDATE 两处返回 409；后者失败先 rollback，不写审计。

## 3. 显式审计，与审批状态同事务

在条件 UPDATE 成功后、`commit()` 之前：

```python
await AuditService(self.db).record(
    actor_id=actor.user_id,
    actor_username=actor.username,
    action="approval.approve" if approved else "approval.reject",
    resource_type="approval",
    resource_id=approval.id,
    result="success",
    details={
        "execution_id": execution.id,
        "target_user_id": execution.user_id,
        "tool_name": approval.tool_name,
        "approved": approved,
        "self_approval": execution.user_id == actor.user_id,
    },
    commit=False,
)
await self.db.commit()
```

`record(commit=False)` 只 flush；审计行与状态更新同一事务提交/回滚。details 不含 tool arguments、审批 payload 或评论正文。

## 4. 测试

`backend/tests/test_approvals.py`

- `test_owner_self_approval_is_allowed_and_audited`：user 角色 owner 自批 → 200/approved，`resolved_by` 为本人；审计 1 行 `approval.approve`、`self_approval=true`、details 精确匹配且无 arguments/amount；再批 409 且审计仍 1 行；执行恢复并完成。同时断言 `/auth/me` 含 `approvals:read`+`approvals:write`，不含 `read_all`/`override`。
- `test_owner_self_rejection_is_allowed_and_audited`：owner reject → 200/rejected，审计 `approval.reject`、`approved=false`、`self_approval=true`；再批 409 不重复写审计；工具未执行。
- 原有 `test_non_owner_cannot_list_or_resolve_approval` 保持：另一 `user` 审批他人 → 403（现走资源访问检查），列表为空、执行详情 403。

受影响的旧权限断言仅加入 `approvals:write`，未放宽：

- `backend/tests/test_auth.py`
- `backend/tests/test_identity_data.py`
- `backend/tests/test_user_admin.py`

## 5. 验证

```
uv run ruff check app/modules/execution/service.py app/modules/permission/service.py \
  tests/test_approvals.py tests/test_auth.py tests/test_identity_data.py tests/test_user_admin.py
# All checks passed!

uv run pytest -q tests/test_approvals.py tests/test_auth.py tests/test_identity_data.py tests/test_user_admin.py
# 23 passed

uv run pytest -q tests/test_access_policies.py tests/test_runtime_identity.py \
  tests/test_dual_role_personal_workspace_acceptance.py
# 13 passed

uv run pytest -q tests/test_audit_logs.py tests/test_audit_http.py tests/test_audit_domain.py
# 26 passed
```

## 6. 风险与说明

- 自批是产品决策：普通用户获得 `approvals:write` 后即可批准/拒绝自己的待审批执行；审计以 `self_approval` 区分。
- 审计写入失败会使审批状态一起回滚（同事务），接口返回 500，不会出现“状态已变但无审计”。
- 前端未改：用户端审批按钮是否对本人可见不在本次范围；后端已允许。
- `approvals:override` 现在没有任何自批用途，仅为兼容保留；后续若清理需单独迁移/评审。
