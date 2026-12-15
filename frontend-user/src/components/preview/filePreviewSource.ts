import type { PreviewSource } from '@shared/components/preview/types'
import { filesApi } from '@own/api/user'
import type { UserFileEntry } from '@own/types'

export function createFilePreviewSource(file: UserFileEntry, ownerId?: string): PreviewSource {
  const load = (signal?: AbortSignal) =>
    filesApi.download(file.path, ownerId || undefined, signal)

  return {
    id: file.path,
    name: file.name,
    format: null,
    size: file.size,
    status: 'ready',
    load,
    download: load,
  }
}
