export interface WebCitation {
  label: string
  title: string
  url: string
  snippet: string
  source: string
}

function asText(value: unknown): string {
  if (value === null || value === undefined) return ''
  return String(value)
}

export function isSafeWebUrl(value: string): boolean {
  try {
    const parsed = new URL(value)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:'
  } catch {
    return false
  }
}

export function webCitationDomain(url: string): string {
  try {
    return new URL(url).hostname || url
  } catch {
    return url
  }
}

/**
 * Accepts the `citations` payload of `web_citations_updated` or the
 * `output_payload.web_citations` array. Drops non-http(s), duplicate and
 * malformed entries; unknown shapes yield `[]`.
 */
export function parseWebCitations(value: unknown): WebCitation[] {
  let raw = value
  if (
    !Array.isArray(raw) &&
    typeof raw === 'object' &&
    raw !== null &&
    Array.isArray((raw as Record<string, unknown>).citations)
  ) {
    raw = (raw as Record<string, unknown>).citations
  }
  if (!Array.isArray(raw)) return []

  const seen = new Set<string>()
  const citations: WebCitation[] = []
  for (const entry of raw) {
    if (typeof entry !== 'object' || entry === null) continue
    const item = entry as Record<string, unknown>
    const url = asText(item.url).trim()
    if (!isSafeWebUrl(url) || seen.has(url)) continue
    seen.add(url)
    citations.push({
      label: asText(item.label) || `W${citations.length + 1}`,
      title: asText(item.title) || webCitationDomain(url),
      url,
      snippet: asText(item.snippet),
      source: asText(item.source),
    })
  }
  return citations
}

/** Merge web citations in order, keeping the first occurrence of a URL. */
export function mergeWebCitations(...groups: WebCitation[][]): WebCitation[] {
  const seen = new Set<string>()
  const merged: WebCitation[] = []
  for (const group of groups) {
    for (const citation of group) {
      if (seen.has(citation.url)) continue
      seen.add(citation.url)
      merged.push(citation)
    }
  }
  return merged
}
