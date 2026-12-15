import { artifactsApi } from '@own/api/user'
import type { ArtifactInfo } from '@own/types'
import type { PreviewSource } from '@shared/components/preview/types'

/**
 * Adapter from ArtifactInfo (chat attachments and generated artifacts) to the
 * shared preview contract. Chat attachments are ArtifactInfo too, so both
 * paths use the same preview/download endpoints.
 */
export function createArtifactPreviewSource(artifact: ArtifactInfo): PreviewSource {
  return {
    id: artifact.id,
    name: artifact.filename,
    format: artifact.format,
    mimeType: artifact.content_type,
    size: artifact.size,
    version: artifact.version,
    status: artifact.status,
    error: artifact.error,
    load: (signal) => artifactsApi.preview(artifact.id, signal),
    download: () => artifactsApi.download(artifact.id),
  }
}
