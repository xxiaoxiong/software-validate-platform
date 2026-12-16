<script setup lang="ts">
defineProps<{ label: string }>()
</script>

<template>
  <div class="data-table" role="region" :aria-label="label" tabindex="0"><table><slot /></table></div>
</template>
