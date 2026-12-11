# frontend-user 工具调用审批弹窗

状态：done（仅前端，未改后端、未部署）

## 变更

- `frontend-user/src/api/approvals.ts`（新增）
  - `toApprovalRequest()`：兼容 SSE `approval_required` payload 与 `GET /api/v1/approvals` 行（`approval_id`/`id`、JSON 字符串参数、policy 对象/字符串）。
  - `approvalsApi.list(executionId, status='pending')`、`approve(id, comment)`、`reject(id, comment)`；均 `silent: true`，错误由调用方提示。
- `frontend-user/src/views/ChatView.vue`
  - 新状态：`pendingApprovals`、`approvalVisible`、`approvalComment`、`approvalSubmitting`；`currentApproval` 及风险/策略/参数格式化 computed。
  - SSE：`approval_required` → 入队并打开弹窗（同步，不阻塞渲染）；`approval_resolved` → 移除对应项，恢复 `running`，队列空则清 thinking hint；所有终态经 `finalizeRun` 清空审批态。
  - 弹窗：工具名、风险等级 tag（低/中/高/严重）、policy reason、参数 JSON pretty、可选备注、批准/拒绝。
  - 批准/拒绝成功：关闭（若还有排队项则继续显示下一项），状态回 `running`，清 hint；失败：`ElMessage.error`，403/409 时重新拉取 pending 审批对齐服务端。
  - 恢复：`adoptExecution`（活动执行）与历史会话（取最后一条消息的 execution_id）调用 `loadPendingApprovals`；执行结束/切换会话清空。
  - 弹窗可关闭（X），关闭后页面底部出现“工具等待审批”悬浮条可重新打开；弹窗 `close-on-click-modal/press-escape` 关闭防误触，宽度 `min(560px, calc(100vw - 32px))`，≤768px 参数区限高。

## 验证

- `cd frontend-user && npm run build`（vue-tsc -b && vite build）→ 通过，`✓ built in 2.28s`。
- 独立校验 `toApprovalRequest`：SSE payload（risk_level/policy/arguments/execution_id）、API 行（字符串 arguments、缺省 risk/policy）、缺 id 拒绝 → 全部通过。

## 风险

- 后端 `ApprovalOut` 不返回 `risk_level`/`policy`，刷新/恢复的待审批项显示“风险：未标注”、无策略说明；实时 SSE 事件完整。建议后端补字段。
- 普通 user 的 `approvals:write` 由后端另一 worker 同步；未同步前批准/拒绝会 403，UI 提示并刷新。
- 未做浏览器 E2E（无浏览器工具），仅 vue-tsc + build + 纯函数校验。
