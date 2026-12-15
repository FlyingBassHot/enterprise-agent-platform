import type { PreviewSource } from '@/components/preview/types'
import { artifactsApi } from '@/api/platform'
import type { ArtifactInfo } from '@/types/api'

export function createArtifactPreviewSource(artifact: ArtifactInfo): PreviewSource {
  const load = (signal?: AbortSignal) => artifactsApi.preview(artifact.id, signal)

  return {
    id: artifact.id,
    name: artifact.filename,
    format: artifact.format,
    mimeType: artifact.content_type,
    size: artifact.size,
    version: artifact.version,
    status: artifact.status,
    error: artifact.error,
    load,
    download: () => artifactsApi.download(artifact.id),
  }
}
