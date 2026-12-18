<script setup lang="ts">
import { computed } from 'vue'
import { Badge } from 'frappe-ui'
import type { AppStatus } from '@/types'
import { getStatusInfo } from '@/status'

const props = defineProps<{ status: AppStatus }>()
const info = computed(() => getStatusInfo(props.status))
</script>

<template>
  <Badge :label="info.label" :theme="info.theme" />
</template>
