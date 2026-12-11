<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import MarkdownIt from 'markdown-it'
import DOMPurify from 'dompurify'
import hljs from 'highlight.js/lib/core'
import bash from 'highlight.js/lib/languages/bash'
import css from 'highlight.js/lib/languages/css'
import go from 'highlight.js/lib/languages/go'
import java from 'highlight.js/lib/languages/java'
import javascript from 'highlight.js/lib/languages/javascript'
import json from 'highlight.js/lib/languages/json'
import markdown from 'highlight.js/lib/languages/markdown'
import python from 'highlight.js/lib/languages/python'
import rust from 'highlight.js/lib/languages/rust'
import sql from 'highlight.js/lib/languages/sql'
import typescript from 'highlight.js/lib/languages/typescript'
import xml from 'highlight.js/lib/languages/xml'
import yaml from 'highlight.js/lib/languages/yaml'
import katex from 'katex'
import 'highlight.js/styles/github.css'
import 'katex/dist/katex.min.css'

const props = withDefaults(
  defineProps<{
    content: string
    streaming?: boolean
  }>(),
  { streaming: false },
)

const root = ref<HTMLElement | null>(null)
const rendered = ref('')
let queued = 0
let lastRender = 0
let mermaidSeq = 0
let mermaidLoader: Promise<typeof import('mermaid').default> | null = null
let mermaidChain: Promise<unknown> = Promise.resolve()
const mermaidCache = new Map<string, string>()
const MERMAID_CACHE_LIMIT = 60

hljs.registerLanguage('bash', bash)
hljs.registerLanguage('shell', bash)
hljs.registerLanguage('css', css)
hljs.registerLanguage('go', go)
hljs.registerLanguage('java', java)
hljs.registerLanguage('javascript', javascript)
hljs.registerLanguage('js', javascript)
hljs.registerLanguage('json', json)
hljs.registerLanguage('markdown', markdown)
hljs.registerLanguage('md', markdown)
hljs.registerLanguage('python', python)
hljs.registerLanguage('py', python)
hljs.registerLanguage('rust', rust)
hljs.registerLanguage('sql', sql)
hljs.registerLanguage('typescript', typescript)
hljs.registerLanguage('ts', typescript)
hljs.registerLanguage('html', xml)
hljs.registerLanguage('xml', xml)
hljs.registerLanguage('yaml', yaml)
hljs.registerLanguage('yml', yaml)

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function mathInline(state: any, silent: boolean): boolean {
  const start = state.pos
  if (state.src.charCodeAt(start) !== 0x24 || state.src.charCodeAt(start + 1) === 0x24) {
    return false
  }
  let end = start + 1
  while (true) {
    end = state.src.indexOf('$', end + 1)
    if (end < 0) return false
    if (state.src[end - 1] !== '\\') break
  }
  const content = state.src.slice(start + 1, end)
  if (!content || content.includes('\n')) return false
  if (/\s/.test(content[0]) || /\s/.test(content[content.length - 1])) return false
  if (!silent) {
    const token = state.push('math_inline', 'math', 0)
    token.content = content
    token.markup = '$'
  }
  state.pos = end + 1
  return true
}

function mathBlock(state: any, startLine: number, endLine: number, silent: boolean): boolean {
  const start = state.bMarks[startLine] + state.tShift[startLine]
  const max = state.eMarks[startLine]
  const line = state.src.slice(start, max).trim()
  if (!line.startsWith('$$')) return false
  if (line.length > 4 && line.endsWith('$$')) {
    if (silent) return true
    const token = state.push('math_block', 'math', 0)
    token.content = line.slice(2, -2).trim()
    token.markup = '$$'
    state.line = startLine + 1
    return true
  }
  let nextLine = startLine + 1
  let content = line.slice(2)
  while (nextLine < endLine) {
    const lineStart = state.bMarks[nextLine] + state.tShift[nextLine]
    const lineMax = state.eMarks[nextLine]
    const current = state.src.slice(lineStart, lineMax)
    const closing = current.indexOf('$$')
    if (closing >= 0) {
      content += `\n${current.slice(0, closing)}`
      if (!silent) {
        const token = state.push('math_block', 'math', 0)
        token.content = content.trim()
        token.markup = '$$'
      }
      state.line = nextLine + 1
      return true
    }
    content += `\n${current}`
    nextLine += 1
  }
  return false
}

const md = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
  highlight(code: string, language: string): string {
    if (language && hljs.getLanguage(language)) {
      try {
        return hljs.highlight(code, { language, ignoreIllegals: true }).value
      } catch {
        return escapeHtml(code)
      }
    }
    return escapeHtml(code)
  },
})

md.inline.ruler.after('escape', 'math_inline', mathInline)
md.block.ruler.before('fence', 'math_block', mathBlock, {
  alt: ['paragraph', 'reference', 'blockquote', 'list'],
})
md.renderer.rules.math_inline = (tokens: any[], index: number) =>
  katex.renderToString(tokens[index].content, { throwOnError: false })
md.renderer.rules.math_block = (tokens: any[], index: number) =>
  `<div class="math-block">${katex.renderToString(tokens[index].content, {
    throwOnError: false,
    displayMode: true,
  })}</div>`

md.renderer.rules.fence = (tokens: any[], index: number) => {
  const token = tokens[index]
  const language = (token.info || '').trim().split(/\s+/)[0].toLowerCase()
  if (language === 'mermaid') {
    return `<div class="mermaid-block"><pre class="mermaid-source">${escapeHtml(
      token.content,
    )}</pre></div>`
  }
  const highlighted =
    language && hljs.getLanguage(language)
      ? hljs.highlight(token.content, { language, ignoreIllegals: true }).value
      : escapeHtml(token.content)
  return `<div class="code-block"><button type="button" class="code-copy" aria-label="复制代码">复制</button><pre class="hljs"><code class="language-${escapeHtml(
    language,
  )}">${highlighted}</code></pre><span class="code-raw" hidden>${escapeHtml(
    token.content,
  )}</span></div>`
}

DOMPurify.addHook('afterSanitizeAttributes', (node) => {
  if (node.tagName === 'A') {
    node.setAttribute('target', '_blank')
    node.setAttribute('rel', 'noopener noreferrer')
  }
  if (node.tagName === 'IMG') {
    const src = node.getAttribute('src') || ''
    if (!src.startsWith('data:image/')) {
      node.removeAttribute('src')
      node.setAttribute('alt', node.getAttribute('alt') || '外部图片已阻止')
      node.setAttribute('class', 'external-image-blocked')
    }
    node.setAttribute('referrerpolicy', 'no-referrer')
  }
})

function sanitize(html: string): string {
  return DOMPurify.sanitize(html, {
    USE_PROFILES: { html: true, svg: true, mathMl: true },
    ADD_ATTR: ['target', 'rel', 'aria-hidden', 'encoding'],
  })
}

function renderMarkdown(): void {
  rendered.value = sanitize(md.render(props.content || ''))
  void nextTick(() => {
    decorateTables()
    void renderMermaid()
  })
}

function scheduleRender(): void {
  if (!props.streaming) {
    renderMarkdown()
    return
  }
  const now = performance.now()
  if (now - lastRender >= 90) {
    lastRender = now
    renderMarkdown()
    return
  }
  if (queued) return
  queued = window.setTimeout(() => {
    queued = 0
    lastRender = performance.now()
    renderMarkdown()
  }, 90)
}

function decorateTables(): void {
  const element = root.value
  if (!element) return
  for (const table of Array.from(element.querySelectorAll('table'))) {
    if (table.parentElement?.classList.contains('table-scroll')) continue
    const wrapper = document.createElement('div')
    wrapper.className = 'table-scroll'
    table.parentNode?.insertBefore(wrapper, table)
    wrapper.appendChild(table)
  }
}

async function loadMermaid(): Promise<typeof import('mermaid').default> {
  if (!mermaidLoader) {
    mermaidLoader = import('mermaid')
      .then((module) => {
        const mermaid = module.default
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: 'strict',
          theme: 'base',
          fontFamily: 'inherit',
          themeVariables: {
            primaryColor: '#eef4ff',
            primaryBorderColor: '#9db8e8',
            lineColor: '#39476a',
            fontSize: '13px',
          },
        })
        return mermaid
      })
      .catch((error) => {
        mermaidLoader = null
        throw error
      })
  }
  return mermaidLoader
}

function enqueueMermaid(
  mermaid: typeof import('mermaid').default,
  source: string,
): Promise<string> {
  const run = mermaidChain.then(async () => {
    mermaidSeq += 1
    const { svg } = await mermaid.render(`mermaid-artifact-${mermaidSeq}`, source)
    return svg
  })
  mermaidChain = run.catch(() => undefined)
  return run
}

function rememberMermaid(source: string, svg: string): void {
  if (mermaidCache.size >= MERMAID_CACHE_LIMIT) {
    const oldest = mermaidCache.keys().next().value
    if (oldest !== undefined) mermaidCache.delete(oldest)
  }
  mermaidCache.set(source, svg)
}

async function renderMermaid(): Promise<void> {
  const element = root.value
  if (!element) return
  const blocks = Array.from(
    element.querySelectorAll<HTMLElement>('.mermaid-block:not([data-rendered="1"])'),
  )
  if (!blocks.length) return
  let mermaid: typeof import('mermaid').default
  try {
    mermaid = await loadMermaid()
  } catch {
    // Keep the diagram source readable instead of rendering an empty block.
    for (const block of blocks) {
      block.dataset.rendered = '1'
      block.classList.add('mermaid-fallback')
    }
    return
  }
  for (const block of blocks) {
    if (block.dataset.rendered === '1') continue
    const source = block.querySelector('.mermaid-source')?.textContent || ''
    block.dataset.rendered = '1'
    if (!source.trim()) continue
    const cached = mermaidCache.get(source)
    if (cached) {
      block.innerHTML = cached
      continue
    }
    try {
      const svg = await enqueueMermaid(mermaid, source)
      if (!block.isConnected) continue
      rememberMermaid(source, svg)
      block.innerHTML = svg
    } catch (error) {
      if (!block.isConnected) continue
      block.innerHTML = `<div class="mermaid-error">流程图渲染失败：${escapeHtml(
        error instanceof Error && /[\u4e00-\u9fff]/.test(error.message) ? error.message : '内容渲染失败',
      )}</div><pre class="mermaid-error-source">${escapeHtml(source)}</pre>`
    }
  }
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // Insecure contexts have no async clipboard API; fall through to execCommand.
  }
  const area = document.createElement('textarea')
  area.value = text
  area.setAttribute('readonly', '')
  area.style.position = 'fixed'
  area.style.top = '-1000px'
  area.style.opacity = '0'
  document.body.appendChild(area)
  area.select()
  try {
    return document.execCommand('copy')
  } catch {
    return false
  } finally {
    area.remove()
  }
}

function onCopyClick(event: MouseEvent): void {
  const target = event.target as HTMLElement | null
  const button = target?.closest<HTMLElement>('.code-copy')
  if (!button) return
  const block = button.closest('.code-block')
  const raw = block?.querySelector('.code-raw')?.textContent
  if (!raw) return
  void copyText(raw).then((copied) => {
    button.textContent = copied ? '已复制' : '复制失败'
    window.setTimeout(() => {
      button.textContent = '复制'
    }, 1200)
  })
}

watch(
  () => [props.content, props.streaming] as const,
  () => scheduleRender(),
)

onMounted(renderMarkdown)
onBeforeUnmount(() => {
  if (queued) window.clearTimeout(queued)
})
</script>

<template>
  <div ref="root" class="markdown-body" @click="onCopyClick" v-html="rendered" />
</template>

<style scoped>
.markdown-body {
  font-size: 13.5px;
  line-height: 1.72;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.markdown-body :deep(h1),
.markdown-body :deep(h2),
.markdown-body :deep(h3),
.markdown-body :deep(h4) {
  margin: 1em 0 0.45em;
  line-height: 1.35;
  font-weight: 680;
}

.markdown-body :deep(h1) {
  font-size: 1.45em;
  border-bottom: 1px solid var(--app-border);
  padding-bottom: 0.24em;
}

.markdown-body :deep(h2) {
  font-size: 1.26em;
}

.markdown-body :deep(h3) {
  font-size: 1.1em;
}

.markdown-body :deep(p) {
  margin: 0.5em 0;
}

.markdown-body :deep(ul),
.markdown-body :deep(ol) {
  padding-left: 1.35em;
  margin: 0.45em 0;
}

.markdown-body :deep(li) {
  margin: 0.18em 0;
}

.markdown-body :deep(blockquote) {
  margin: 0.6em 0;
  padding: 0.1em 0.85em;
  border-left: 3px solid var(--app-border);
  color: var(--app-muted);
  background: rgba(47, 107, 255, 0.04);
}

.markdown-body :deep(a) {
  color: var(--el-color-primary);
  text-decoration: none;
}

.markdown-body :deep(a:hover) {
  text-decoration: underline;
}

.markdown-body :deep(code) {
  font-family: 'JetBrains Mono', 'Fira Code', Consolas, monospace;
  font-size: 0.88em;
  padding: 0.12em 0.34em;
  border-radius: 4px;
  background: rgba(15, 23, 42, 0.065);
}

.markdown-body :deep(.code-block) {
  position: relative;
  margin: 0.7em 0;
  border: 1px solid var(--app-border);
  border-radius: 9px;
  overflow: hidden;
  background: #f8fafc;
}

.markdown-body :deep(.code-block pre) {
  margin: 0;
  padding: 12px 42px 12px 14px;
  overflow-x: auto;
  line-height: 1.55;
}

.markdown-body :deep(.code-block code) {
  background: transparent;
  padding: 0;
  font-size: 12.5px;
  white-space: pre;
}

.markdown-body :deep(.code-copy) {
  position: absolute;
  top: 6px;
  right: 6px;
  z-index: 1;
  border: 1px solid var(--app-border);
  border-radius: 5px;
  background: #fff;
  color: var(--app-muted);
  font-size: 10.5px;
  padding: 2px 7px;
  cursor: pointer;
}

.markdown-body :deep(.table-scroll) {
  max-width: 100%;
  overflow-x: auto;
  margin: 0.65em 0;
}

.markdown-body :deep(table) {
  border-collapse: collapse;
  min-width: 60%;
}

.markdown-body :deep(th),
.markdown-body :deep(td) {
  border: 1px solid var(--app-border);
  padding: 5px 9px;
  text-align: left;
  vertical-align: top;
}

.markdown-body :deep(th) {
  background: #f3f6fb;
  font-weight: 650;
}

.markdown-body :deep(img) {
  max-width: 100%;
  height: auto;
}

.markdown-body :deep(.external-image-blocked) {
  display: inline-block;
  padding: 4px 8px;
  border: 1px dashed var(--app-border);
  color: var(--app-muted);
  font-size: 12px;
}

.markdown-body :deep(.mermaid-block) {
  margin: 0.8em 0;
  padding: 10px;
  border: 1px solid var(--app-border);
  border-radius: 9px;
  overflow-x: auto;
  background: #fff;
  text-align: center;
}

.markdown-body :deep(.mermaid-block svg) {
  max-width: 100%;
  height: auto;
}

.markdown-body :deep(.mermaid-source) {
  display: none;
}

.markdown-body :deep(.mermaid-block.mermaid-fallback .mermaid-source) {
  display: block;
  margin: 0;
  text-align: left;
  font-size: 12px;
  white-space: pre-wrap;
}

.markdown-body :deep(.mermaid-error-source) {
  margin: 0.4em 0 0;
  padding: 8px;
  text-align: left;
  font-size: 12px;
  white-space: pre-wrap;
  background: #f8fafc;
  border-radius: 6px;
}

.markdown-body :deep(.mermaid-error) {
  color: var(--el-color-danger);
  font-size: 12px;
  text-align: left;
}

.markdown-body :deep(.math-block) {
  overflow-x: auto;
  padding: 4px 0;
}

.markdown-body :deep(.katex-display) {
  margin: 0.5em 0;
}
</style>
