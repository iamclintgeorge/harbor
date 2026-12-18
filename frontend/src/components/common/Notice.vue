<script setup lang="ts">
import { Alert } from 'frappe-ui'

defineOptions({ inheritAttrs: false })
defineProps<{ title: string; description?: string; theme?: 'gray' | 'blue' | 'green' | 'amber' | 'red' }>()
</script>

<template>
  <Alert v-bind="$attrs" :title="title" :theme="theme ?? 'gray'" :dismissible="false" class="border border-outline-gray-2">
    <template v-if="description || $slots.default" #description>
      <div class="text-p-sm text-ink-gray-6"><slot>{{ description }}</slot></div>
    </template>
  </Alert>
</template>
