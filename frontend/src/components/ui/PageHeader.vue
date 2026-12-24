<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps<{ title: string; description?: string }>()
const heading = ref<HTMLElement | null>(null)
const expanded = ref(false)
const clipped = ref(false)
let observer: ResizeObserver | undefined

function measure() {
  if (!expanded.value && heading.value) clipped.value = heading.value.scrollHeight > heading.value.clientHeight + 1
}

onMounted(() => {
  if (!heading.value) return
  observer = new ResizeObserver(measure)
  observer.observe(heading.value)
  measure()
})
onBeforeUnmount(() => observer?.disconnect())
watch(() => props.title, async () => {
  expanded.value = false
  await nextTick()
  measure()
})
</script>

<template>
  <header class="page-header">
    <div class="page-header-copy">
      <h1 ref="heading" :class="{ 'header-title-clipped': !expanded }">{{ title }}</h1>
      <button v-if="clipped || expanded" type="button" class="text-button header-title-toggle" :aria-expanded="expanded" @click="expanded = !expanded">
        {{ expanded ? '收起完整标题' : '展开完整标题' }}
      </button>
      <p v-if="description">{{ description }}</p>
    </div>
    <div v-if="$slots.actions" class="page-actions"><slot name="actions" /></div>
  </header>
</template>

<style scoped>
.page-header-copy { min-width: 0; min-inline-size: min(220px, 100%); flex: 1 1 400px; }
h1 { overflow-wrap: break-word; }
.header-title-clipped { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
.header-title-toggle { padding: 0; min-height: 30px; }
</style>
