import DOMPurify from 'dompurify'

const CSP =
  "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; " +
  "media-src data:; form-action 'none'; base-uri 'none'; script-src 'none'"

const BASE_CSS =
  'html,body{margin:0;padding:14px;font-family:"Noto Sans CJK SC","Microsoft YaHei",system-ui,sans-serif;font-size:14px;line-height:1.7;color:#1f2937;background:#fff}' +
  'img{max-width:100%;height:auto} table{border-collapse:collapse;max-width:100%} td,th{border:1px solid #d7dee8;padding:5px 8px}' +
  'pre{overflow:auto;background:#f6f8fa;padding:10px;border-radius:6px} a{color:#2f6bff}'

const STRIPPED_ATTRIBUTES = ['href', 'src', 'srcset', 'poster', 'action', 'xlink:href']

/**
 * Builds the isolated `srcdoc` document for an HTML artifact.
 *
 * `sandbox=""` does not stop an anchor from navigating the frame itself and CSP
 * has no portable `navigate-to`, so every navigation/network reference except
 * same-document anchors and inline data: images is removed before display.
 */
export function sanitizeHtmlArtifact(source: string): string {
  if (!source.trim()) return ''
  const clean = DOMPurify.sanitize(source, {
    WHOLE_DOCUMENT: true,
    FORBID_TAGS: ['script', 'iframe', 'object', 'embed', 'link', 'meta', 'base', 'form'],
    FORBID_ATTR: ['srcset', 'ping', 'formaction'],
  })
  const doc = new DOMParser().parseFromString(clean, 'text/html')
  for (const element of Array.from(doc.body.querySelectorAll('*'))) {
    for (const name of STRIPPED_ATTRIBUTES) {
      const value = element.getAttribute(name)
      if (value === null) continue
      if (name === 'href' && value.startsWith('#')) continue
      if (name === 'src' && /^data:/i.test(value)) continue
      element.removeAttribute(name)
    }
  }
  const styles = Array.from(doc.head.querySelectorAll('style'))
    .map((node) => node.outerHTML)
    .join('')
  return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${CSP}"><style>${BASE_CSS}</style>${styles}</head><body>${doc.body.innerHTML}</body></html>`
}
