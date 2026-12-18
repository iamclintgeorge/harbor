<script setup lang="ts">
import { computed } from 'vue'
import type { Budget } from '@/types'
import { formatMemory } from '@/utils'

const props = defineProps<{ budget: Budget }>()

const segments = computed(() => {
  const total = props.budget.total_mb || 1
  const width = (megabytes: number) => `${Math.max(0, (megabytes / total) * 100)}%`
  return [
    { label: 'Kept for Frappe', value: props.budget.reserve_mb, width: width(props.budget.reserve_mb), class: 'bg-surface-gray-5' },
    { label: 'Given to apps', value: props.budget.allocated_mb, width: width(props.budget.allocated_mb), class: 'bg-surface-blue-3' },
    { label: 'Free for apps', value: props.budget.free_mb, width: width(props.budget.free_mb), class: 'bg-surface-gray-2', dot: 'ring-1 ring-inset ring-outline-gray-3' },
  ]
})
</script>

<template>
  <section class="flex flex-col gap-3 rounded-6 border border-outline-gray-1.5 px-5 py-4.5">
    <span class="flex items-center justify-between text-sm text-ink-gray-5">
      <span class="text-base-medium text-ink-gray-8">Memory</span>
      <span class="tabular-nums">{{ formatMemory(budget.total_mb) }} on this server</span>
    </span>
    <div class="flex h-2 overflow-hidden rounded-full bg-surface-gray-2">
      <div v-for="segment in segments" :key="segment.label" :class="segment.class" :style="{ width: segment.width }" />
    </div>
    <div class="flex flex-wrap gap-x-5 gap-y-1 text-xs text-ink-gray-5">
      <span v-for="segment in segments" :key="segment.label" class="flex items-center gap-1.5">
        <span class="size-2 rounded-full" :class="[segment.class, segment.dot]" />
        {{ segment.label }}
        <span class="tabular-nums text-ink-gray-7">{{ formatMemory(segment.value) }}</span>
      </span>
      <span v-if="budget.used_mb !== null" class="flex items-center gap-1.5 sm:ml-auto">
        Apps are using
        <span class="tabular-nums text-ink-gray-7">{{ formatMemory(budget.used_mb) }}</span>
        right now
      </span>
    </div>
  </section>
</template>
