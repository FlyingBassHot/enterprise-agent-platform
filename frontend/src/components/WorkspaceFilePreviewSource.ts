import type { PreviewSource } from '@/components/preview/types'
import { workspaceApi } from '@/api/platform'
import type { FileRootEntry } from '@/types/api'

export function createWorkspaceFilePreviewSource(
  agentId: string,
  rootId: string,
  file: FileRootEntry,
): PreviewSource {
  const load = () => workspaceApi.downloadFile(agentId, rootId, file.path)

  return {
    id: `${agentId}/${rootId}/${file.path}`,
    name: file.name,
    format: null,
    size: file.size,
    status: 'ready',
    load,
    download: load,
  }
}
