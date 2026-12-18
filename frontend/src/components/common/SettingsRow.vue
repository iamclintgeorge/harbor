<script setup lang="ts">
withDefaults(defineProps<{ label: string; description?: string }>(), { description: '' })
</script>

<template>
  <div class="flex items-center justify-between gap-x-2.5 py-3.5">
    <div class="flex min-w-0 flex-col gap-1">
      <p class="text-base-medium text-ink-gray-8">{{ label }}</p>
      <p v-if="description || $slots.description" class="text-p-sm text-ink-gray-6">
        <slot name="description">{{ description }}</slot>
      </p>
    </div>
    <div class="ml-4 shrink-0">
      <slot />
    </div>
  </div>
</template>
