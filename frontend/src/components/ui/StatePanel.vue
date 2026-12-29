<script setup lang="ts">
import { CircleAlert, Inbox, LoaderCircle, ShieldAlert } from '@lucide/vue'
withDefaults(defineProps<{ title: string; detail?: string; kind?: 'loading' | 'empty' | 'error' | 'permission' }>(), { kind: 'empty' })
const icons = { loading: LoaderCircle, empty: Inbox, error: CircleAlert, permission: ShieldAlert }
</script>

<template>
  <div class="state-panel" :data-kind="kind" :role="kind === 'error' ? 'alert' : 'status'">
    <component :is="icons[kind]" class="state-icon" :class="{ 'motion-spin': kind === 'loading' }" :size="21" aria-hidden="true" />
    <div><strong>{{ title }}</strong><p v-if="detail">{{ detail }}</p></div>
    <div v-if="$slots.default" class="state-action"><slot /></div>
  </div>
</template>
