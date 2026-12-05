import DOMPurify from 'dompurify'
import type { Options } from 'docx-preview'

/**
 * DOCX render options shared by the viewer.
 *
 * `renderAltChunks` is deliberately off: docx-preview renders
 * `word/afchunk.html` into an unsandboxed `<iframe srcdoc>`, which runs arbitrary
 * HTML/JS from the document with the application origin (audit F1).
 */
export const DOCX_RENDER_OPTIONS: Partial<Options> = {
  className: 'docx-view',
  inWrapper: true,
  breakPages: true,
  ignoreWidth: false,
  ignoreHeight: true,
  useBase64URL: true,
  renderHeaders: true,
  renderFooters: true,
  renderFootnotes: true,
  renderAltChunks: false,
}

const FORBIDDEN_TAGS = [
  'script',
  'iframe',
  'frame',
  'object',
  'embed',
  'link',
  'meta',
  'base',
  'form',
  'template',
  'audio',
  'video',
  'source',
  'track',
]

const ALLOWED_HREF = /^(?:https?:|mailto:|tel:|#)/i

/**
 * Second line of defence for DOCX preview: after rendering, hostile markup that
 * a document could still smuggle in is stripped (scripts, iframes/objects, inline
 * event handlers, `javascript:` URLs, VML/raw-HTML links) while the rendered
 * styles, tables, SVG shapes and base64 images are kept.
 */
export function scrubDocxContainer(container: HTMLElement): void {
  if (!container.innerHTML) return
  const clean = DOMPurify.sanitize(container.innerHTML, {
    // docx-preview emits the wrapper, page styles and body content; without
    // FORCE_BODY the leading <style> nodes are parsed into <head> and dropped.
    FORCE_BODY: true,
    USE_PROFILES: { html: true, svg: true, svgFilters: true, mathMl: true },
    FORBID_TAGS: FORBIDDEN_TAGS,
    FORBID_ATTR: ['srcdoc', 'srcset', 'ping', 'formaction', 'background'],
    ADD_TAGS: ['style'],
  })
  container.innerHTML = clean
  for (const anchor of Array.from(container.querySelectorAll('a[href]'))) {
    const href = (anchor.getAttribute('href') || '').trim()
    if (!ALLOWED_HREF.test(href)) anchor.removeAttribute('href')
  }
}
