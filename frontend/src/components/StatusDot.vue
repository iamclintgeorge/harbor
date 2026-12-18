<script setup lang="ts">
import { computed } from 'vue'
import type { AppStatus } from '@/types'
import { getStatusInfo } from '@/status'

const props = defineProps<{ status: AppStatus }>()
const info = computed(() => getStatusInfo(props.status))
</script>

<template>
  <span class="flex items-center gap-1.5 text-p-sm text-ink-gray-6">
    <span class="size-1.5 shrink-0 rounded-full" :class="info.dot" />
    {{ info.label }}
  </span>
</template>
