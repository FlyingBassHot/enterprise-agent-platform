import type { Component } from 'vue'

export type PreviewFormatKind =
  | 'markdown'
  | 'html'
  | 'pdf'
  | 'docx'
  | 'xlsx'
  | 'csv'
  | 'image'
  | 'code'
  | 'text'
  | 'unknown'

export type PreviewMode = 'preview' | 'source'

/**
 * Read-only view of a previewable document.
 *
 * Business layers provide an adapter with a loader; renderers never know
 * whether the bytes came from a workspace file, an artifact or a chat
 * attachment. `download` is optional and falls back to `load`.
 */
export interface PreviewSource {
  id: string
  name: string
  format?: string | null
  mimeType?: string | null
  size?: number | null
  version?: string | number | null
  status?: 'ready' | 'pending' | 'generating' | 'failed' | string
  error?: string | null
  load: (signal?: AbortSignal) => Promise<Blob>
  download?: () => Promise<Blob | void>
}

export interface PreviewSibling {
  id: string
  label: string
}

export interface PreviewAction {
  key: string
  label: string
  title?: string
  icon?: Component
  disabled?: boolean
  active?: boolean
  handler: () => void | Promise<void>
}

export interface PreviewRenderProps {
  blob: Blob
  filename: string
  format: PreviewFormatKind
  rawFormat?: string | null
}
