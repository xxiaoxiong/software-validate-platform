<script setup lang="ts">
withDefaults(defineProps<{ lines?: number; label?: string }>(), { lines: 3, label: '正在加载' })
</script>

<template>
  <div class="v4-skeleton" role="status" aria-busy="true" :aria-label="label">
    <span class="sr-only">{{ label }}</span>
    <div v-for="n in lines" :key="n" class="v4-skeleton-line" :style="{ width: n === lines ? '62%' : '100%' }" />
  </div>
</template>
