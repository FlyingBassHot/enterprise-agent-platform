import DOMPurify from 'dompurify'

const CSP =
  "default-src 'none'; img-src data: blob: https: http:; style-src 'unsafe-inline'; " +
  "font-src data: https:; media-src data: blob: https: http:; script-src 'none'; " +
  "object-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'"

const BASE_CSS =
  'html,body{margin:0;padding:14px;font-family:"Noto Sans CJK SC","Microsoft YaHei",system-ui,sans-serif;font-size:14px;line-height:1.7;color:#1f2937;background:#fff}' +
  'img{max-width:100%;height:auto} table{border-collapse:collapse;max-width:100%} td,th{border:1px solid #d7dee8;padding:5px 8px}' +
  'pre{overflow:auto;background:#f6f8fa;padding:10px;border-radius:6px} a{color:#1f6fa8}'

const FORBIDDEN_TAGS = [
  'script',
  'iframe',
  'frame',
  'frameset',
  'object',
  'embed',
  'applet',
  'form',
  'meta',
  'base',
  'link',
  'template',
]

const FORBIDDEN_ATTRS = ['srcset', 'ping', 'formaction', 'action', 'srcdoc', 'background']

const SAFE_IMAGE_SRC = /^(?:data:image\/|blob:|https?:\/\/|\/\/)/i
const SAFE_MEDIA_SRC = /^(?:data:|blob:|https?:\/\/|\/\/)/i
const MEDIA_TAGS: Record<string, true> = {
  video: true,
  audio: true,
  source: true,
  track: true,
}

/**
 * Builds the isolated `srcdoc` document for an HTML artifact.
 *
 * DOMPurify removes scripts, frames, forms, event attributes and unsafe URLs
 * while keeping inline `<style>` tags and `style` attributes so CSS-based
 * documents still render. The sandboxed iframe and injected CSP (`script-src
 * 'none'`, no frames/objects/forms) are the second line of defence; anchor
 * navigation is stripped because CSP has no portable `navigate-to`.
 */
export function sanitizeHtmlArtifact(source: string): string {
  if (!source.trim()) return ''
  const clean = DOMPurify.sanitize(source, {
    WHOLE_DOCUMENT: true,
    FORBID_TAGS: FORBIDDEN_TAGS,
    FORBID_ATTR: FORBIDDEN_ATTRS,
    ADD_TAGS: ['style'],
    ADD_ATTR: ['style'],
  })
  const doc = new DOMParser().parseFromString(clean, 'text/html')
  for (const element of Array.from(doc.querySelectorAll('*'))) {
    const tag = element.tagName.toLowerCase()
    for (const attr of Array.from(element.attributes)) {
      const name = attr.name.toLowerCase()
      if (name.startsWith('on')) {
        element.removeAttribute(attr.name)
        continue
      }
      const normalized = attr.value.replace(/[\u0000-\u0020]+/g, '').toLowerCase()
      if (
        name !== 'style' &&
        (normalized.startsWith('javascript:') ||
          normalized.startsWith('vbscript:') ||
          normalized.startsWith('data:text/html'))
      ) {
        element.removeAttribute(attr.name)
        continue
      }
      if (name === 'href' || name === 'xlink:href') {
        if (!attr.value.trim().startsWith('#')) element.removeAttribute(attr.name)
        continue
      }
      if (name === 'src') {
        const value = attr.value.trim()
        const allowed =
          tag === 'img'
            ? SAFE_IMAGE_SRC.test(value)
            : MEDIA_TAGS[tag] === true && SAFE_MEDIA_SRC.test(value)
        if (!allowed) element.removeAttribute(attr.name)
        continue
      }
      if (name === 'poster') {
        if (!SAFE_MEDIA_SRC.test(attr.value.trim())) element.removeAttribute(attr.name)
        continue
      }
      if (FORBIDDEN_ATTRS.includes(name)) element.removeAttribute(attr.name)
    }
  }
  const styles = Array.from(doc.querySelectorAll('style'))
    .map((node) => node.outerHTML)
    .join('')
  for (const node of Array.from(doc.querySelectorAll('style'))) node.remove()
  return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${CSP}"><style>${BASE_CSS}</style>${styles}</head><body>${doc.body.innerHTML}</body></html>`
}
