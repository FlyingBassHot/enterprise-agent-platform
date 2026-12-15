import { defineAsyncComponent, type Component } from 'vue'
import type { PreviewFormatKind } from './types'

/**
 * Single registry mapping a format kind to the shared renderer component.
 *
 * Renderers are loaded lazily and receive `PreviewRenderProps` (already-loaded
 * Blob + metadata). They must not call business APIs.
 */
const RENDERERS: Record<PreviewFormatKind, Component> = {
  markdown: defineAsyncComponent(() =>
    import('../renderers/MarkdownArtifactRenderer.vue'),
  ),
  html: defineAsyncComponent(() => import('../renderers/HtmlArtifactRenderer.vue')),
  pdf: defineAsyncComponent(() => import('../renderers/PdfArtifactRenderer.vue')),
  docx: defineAsyncComponent(() => import('../renderers/DocxArtifactRenderer.vue')),
  xlsx: defineAsyncComponent(() => import('../renderers/XlsxArtifactRenderer.vue')),
  csv: defineAsyncComponent(() => import('../renderers/XlsxArtifactRenderer.vue')),
  image: defineAsyncComponent(() => import('../renderers/ImageRenderer.vue')),
  code: defineAsyncComponent(() => import('../renderers/CodeRenderer.vue')),
  text: defineAsyncComponent(() => import('../renderers/TextArtifactRenderer.vue')),
  unknown: defineAsyncComponent(() => import('../renderers/FileInfoRenderer.vue')),
}

export function resolvePreviewRenderer(kind: PreviewFormatKind): Component | null {
  return RENDERERS[kind] ?? RENDERERS.unknown
}
