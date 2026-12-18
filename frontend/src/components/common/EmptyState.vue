<script setup lang="ts">
withDefaults(defineProps<{ icon?: string; title: string; description?: string; compact?: boolean }>(), {
  icon: '',
  description: '',
  compact: false,
})
</script>

<template>
  <div
    class="flex flex-col items-center rounded-7 border border-dashed border-outline-gray-2 px-6 text-center"
    :class="compact ? 'gap-3 py-6' : 'gap-4 py-12'"
  >
    <span
      v-if="icon"
      class="grid shrink-0 place-items-center bg-surface-gray-2 text-ink-gray-5"
      :class="compact ? 'size-8 rounded-5' : 'size-10 rounded-6'"
    >
      <span :class="[compact ? 'size-4' : 'size-5', icon]" aria-hidden="true" />
    </span>
    <div>
      <p class="text-base-medium text-ink-gray-7">{{ title }}</p>
      <p v-if="description" class="mt-1 max-w-xs text-balance text-p-sm text-ink-gray-5">{{ description }}</p>
    </div>
    <slot />
  </div>
</template>
