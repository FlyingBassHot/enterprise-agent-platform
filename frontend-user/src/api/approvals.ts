import client from './client'
import { asRecord, listFrom, readString } from './normalize'

/** Policy decision attached to an approval-required event. */
export interface ApprovalPolicyView {
  code: string
  reason: string
  effect: string
}

/**
 * One pending tool-call approval. The `approval_required` SSE event carries
 * risk_level + policy, while `/approvals` rows only store id/tool/arguments;
 * the extra fields are therefore optional and only used for display.
 */
export interface ApprovalRequest {
  id: string
  execution_id: string
  tool_call_id: string
  tool_name: string
  arguments: Record<string, unknown> | null
  risk_level: string
  policy: ApprovalPolicyView | null
  status: string
  comment: string | null
  requested_at: string | null
}

function parseArguments(value: unknown): Record<string, unknown> | null {
  const record = asRecord(value)
  if (record) return record
  if (typeof value === 'string' && value.trim()) {
    try {
      return asRecord(JSON.parse(value))
    } catch {
      return null
    }
  }
  return null
}

function parsePolicy(value: unknown): ApprovalPolicyView | null {
  const record = asRecord(value)
  if (!record) {
    if (typeof value === 'string' && value) {
      return { code: value, reason: '', effect: '' }
    }
    return null
  }
  return {
    code: readString(record, 'code', 'id') || '',
    reason: readString(record, 'reason', 'description') || '',
    effect: readString(record, 'effect') || '',
  }
}

/** Narrow an SSE payload or an `/approvals` row into a view model. */
export function toApprovalRequest(value: unknown): ApprovalRequest | null {
  const record = asRecord(value)
  if (!record) return null
  const id = readString(record, 'id', 'approval_id')
  if (!id) return null
  return {
    id,
    execution_id: readString(record, 'execution_id') || '',
    tool_call_id: readString(record, 'tool_call_id') || '',
    tool_name: readString(record, 'tool_name', 'name') || '工具',
    arguments: parseArguments(record.arguments),
    risk_level: readString(record, 'risk_level', 'riskLevel') || '',
    policy: parsePolicy(record.policy),
    status: readString(record, 'status') || 'pending',
    comment: readString(record, 'comment'),
    requested_at: readString(record, 'requested_at', 'created_at'),
  }
}

export const approvalsApi = {
  /** Pending approvals of one execution; best-effort, the SSE stream is primary. */
  list: (executionId: string, status = 'pending') =>
    client
      .get<unknown>('/approvals', {
        params: { execution_id: executionId, status },
        silent: true,
      })
      .then((r) =>
        listFrom<unknown>(r.data, 'items', 'approvals').flatMap((item) => {
          const approval = toApprovalRequest(item)
          return approval ? [approval] : []
        }),
      ),
  approve: (id: string, comment = '') =>
    client
      .post<unknown>(
        `/approvals/${encodeURIComponent(id)}/approve`,
        { comment },
        { silent: true },
      )
      .then((r) => toApprovalRequest(r.data)),
  reject: (id: string, comment = '') =>
    client
      .post<unknown>(
        `/approvals/${encodeURIComponent(id)}/reject`,
        { comment },
        { silent: true },
      )
      .then((r) => toApprovalRequest(r.data)),
}
