export type ThinkingStepKind = 'thinking' | 'tool' | 'model' | 'status'

export interface ThinkingStep {
  id: string
  kind: ThinkingStepKind
  title: string
  detail?: string | null
  status?: string | null
  durationMs?: number | null
  tokens?: Record<string, number> | null
  arguments?: Record<string, unknown> | null
  output?: unknown
  error?: string | null
}

export function formatTokenCount(value?: number | null): string {
  const parsed = Number(value)
  if (!Number.isFinite(parsed) || parsed <= 0) return '0'
  return parsed.toLocaleString('zh-CN')
}
