<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

defineOptions({ inheritAttrs: false })

const props = withDefaults(
  defineProps<{
    text: string
    muted?: boolean
    mono?: boolean
    strong?: boolean
    small?: boolean
  }>(),
  { muted: false, mono: false, strong: false, small: false },
)

const root = ref<HTMLElement | null>(null)
const overflow = ref(false)
let observer: ResizeObserver | undefined

function measure() {
  const node = root.value
  if (!node) return
  overflow.value = node.scrollWidth > node.clientWidth + 1
}

async function remeasure() {
  await nextTick()
  measure()
}

onMounted(() => {
  measure()
  if (typeof ResizeObserver !== 'undefined' && root.value) {
    observer = new ResizeObserver(measure)
    observer.observe(root.value)
  }
})

watch(() => props.text, remeasure)

onBeforeUnmount(() => observer?.disconnect())
</script>

<template>
  <el-popover
    :disabled="!overflow"
    trigger="click"
    placement="bottom-start"
    :width="360"
    popper-class="overflow-text-popper"
  >
    <template #reference>
      <span
        ref="root"
        v-bind="$attrs"
        class="overflow-text"
        :class="{
          'is-muted': muted,
          'is-mono': mono,
          'is-strong': strong,
          'is-small': small,
          'is-truncated': overflow,
        }"
      >
        {{ text }}
      </span>
    </template>
    <div class="overflow-text-content">{{ text }}</div>
  </el-popover>
</template>

<style scoped>
.overflow-text {
  display: block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.is-muted {
  color: var(--app-muted);
}

.is-mono {
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
}

.is-strong {
  font-weight: 560;
}

.is-small {
  font-size: 12px;
}

.is-truncated {
  cursor: pointer;
}

.is-truncated:hover {
  color: var(--el-color-primary);
}

:global(.overflow-text-popper) {
  max-width: min(420px, calc(100vw - 32px));
}

.overflow-text-content {
  max-height: 320px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.6;
}
</style>
