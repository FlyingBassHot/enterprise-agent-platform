<script setup lang="ts">
import { computed } from 'vue'
import { Link } from '@element-plus/icons-vue'
import {
  webCitationDomain,
  type WebCitation,
} from '@/components/webCitations'

const props = withDefaults(
  defineProps<{
    citations: WebCitation[]
    title?: string
    compact?: boolean
  }>(),
  { title: '网页引用', compact: false },
)

const groups = computed(() => {
  const byDomain = new Map<string, WebCitation[]>()
  for (const citation of props.citations) {
    const domain = webCitationDomain(citation.url)
    const list = byDomain.get(domain)
    if (list) list.push(citation)
    else byDomain.set(domain, [citation])
  }
  return [...byDomain.entries()].map(([domain, citations]) => ({ domain, citations }))
})

function sourceLabel(source: string): string {
  if (source === 'web_search') return '搜索'
  if (source === 'web_fetch') return '网页'
  return source
}
</script>

<template>
  <div class="web-block" :class="{ compact }">
    <div class="web-head">
      <div class="web-title">
        <span class="web-mark">WEB</span>
        {{ title }}
        <span class="web-count">{{ citations.length }}</span>
      </div>
      <span class="web-sub">来自网页搜索与读取的引用</span>
    </div>

    <details
      v-for="group in groups"
      :key="group.domain"
      class="web-group"
      open
    >
      <summary class="web-group-head">
        <el-icon class="web-group-icon"><Link /></el-icon>
        <span class="web-domain">{{ group.domain }}</span>
        <span class="web-group-count">{{ group.citations.length }}</span>
      </summary>
      <div class="web-list">
        <div
          v-for="citation in group.citations"
          :key="citation.url"
          class="web-citation"
        >
          <div class="web-meta">
            <span class="web-label">{{ citation.label }}</span>
            <span v-if="citation.source" class="web-source">
              {{ sourceLabel(citation.source) }}
            </span>
            <span class="web-host">{{ webCitationDomain(citation.url) }}</span>
          </div>
          <a
            class="web-link"
            :href="citation.url"
            target="_blank"
            rel="noopener noreferrer"
          >
            {{ citation.title || citation.url }}
          </a>
          <p v-if="citation.snippet" class="web-snippet">{{ citation.snippet }}</p>
        </div>
      </div>
    </details>
  </div>
</template>

<style scoped>
.web-block {
  border: 1px solid var(--app-border);
  border-radius: 12px;
  background: #f8fafc;
  padding: 12px 14px;
}

.web-block.compact {
  padding: 10px 12px;
  border-radius: 10px;
}

.web-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.web-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  font-weight: 650;
}

.web-mark {
  width: 24px;
  height: 24px;
  border-radius: 7px;
  display: grid;
  place-items: center;
  font-size: 8.5px;
  font-weight: 700;
  letter-spacing: 0.3px;
  color: #fff;
  background: linear-gradient(135deg, #1d4ed8, #2563eb);
}

.web-count {
  min-width: 20px;
  height: 18px;
  border-radius: 9px;
  padding: 0 7px;
  display: inline-grid;
  place-items: center;
  font-size: 10.5px;
  font-weight: 650;
  color: #1d4ed8;
  background: rgba(37, 99, 235, 0.12);
}

.web-sub {
  color: var(--app-muted);
  font-size: 10.5px;
}

.web-group {
  border: 1px solid var(--app-border);
  border-radius: 9px;
  background: #fff;
  padding: 8px 10px;
}

.web-group + .web-group {
  margin-top: 6px;
}

.web-group-head {
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  list-style: none;
}

.web-group-head::-webkit-details-marker {
  display: none;
}

.web-group-icon {
  font-size: 11px;
  color: #2563eb;
}

.web-domain {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11.5px;
  font-weight: 600;
}

.web-group-count {
  font-size: 10px;
  color: var(--app-muted);
}

.web-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
  margin-top: 7px;
}

.web-citation {
  border-top: 1px dashed var(--app-border);
  padding-top: 7px;
}

.web-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 3px;
}

.web-label {
  font-size: 10px;
  font-weight: 650;
  color: #1d4ed8;
  background: rgba(37, 99, 235, 0.1);
  border-radius: 5px;
  padding: 1px 5px;
}

.web-source {
  font-size: 9.5px;
  color: var(--app-muted);
}

.web-host {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 9.5px;
  color: var(--app-muted);
}

.web-link {
  display: block;
  font-size: 12px;
  line-height: 1.5;
  color: #1d4ed8;
  text-decoration: none;
  word-break: break-word;
}

.web-link:hover {
  text-decoration: underline;
}

.web-snippet {
  margin: 3px 0 0;
  font-size: 11px;
  line-height: 1.6;
  color: #475569;
  word-break: break-word;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
</style>
