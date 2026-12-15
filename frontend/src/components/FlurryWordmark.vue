<script setup lang="ts">
import { computed, useId } from 'vue'

const props = withDefaults(
  defineProps<{
    height?: number
    text?: string
  }>(),
  { height: 28, text: 'Flurry' },
)

const pathId = `flurry-word-${useId()}`
const width = computed(() => Math.round((props.height * 108) / 40))
</script>

<template>
  <svg
    class="flurry-wordmark"
    :width="width"
    :height="props.height"
    viewBox="0 0 108 40"
    role="img"
    :aria-label="props.text"
  >
    <defs>
      <path :id="pathId" d="M 4 31 Q 54 8 104 31" fill="none" />
    </defs>
    <text class="wordmark-text">
      <textPath
        :href="`#${pathId}`"
        startOffset="50%"
        text-anchor="middle"
      >{{ props.text }}</textPath>
    </text>
  </svg>
</template>

<style scoped>
.flurry-wordmark {
  display: block;
  flex: 0 0 auto;
  overflow: visible;
}

.wordmark-text {
  fill: currentColor;
  font-family: var(
    --font-sans,
    'Inter',
    'PingFang SC',
    'Noto Sans SC',
    -apple-system,
    'Segoe UI',
    sans-serif
  );
  font-size: 25px;
  font-weight: 700;
  letter-spacing: 0.6px;
}
</style>
