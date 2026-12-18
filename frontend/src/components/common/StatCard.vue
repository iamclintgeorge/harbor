<script setup lang="ts">
withDefaults(defineProps<{ label: string; value: string; hint?: string; note?: string }>(), { hint: '', note: '' })
</script>

<template>
  <section class="flex min-w-0 flex-col gap-3 rounded-6 border border-outline-gray-1.5 px-5 py-4.5">
    <span class="flex justify-between gap-2 text-sm text-ink-gray-5">
      <span class="truncate">{{ label }}</span>
      <span v-if="hint" class="shrink-0">{{ hint }}</span>
    </span>
    <span class="truncate tabular-nums text-base-medium text-ink-gray-9"><slot name="value">{{ value }}</slot></span>
    <slot>
      <span class="mb-3.5 h-3.5 border-b border-dashed border-outline-gray-3" />
    </slot>
    <span class="truncate text-xs text-ink-gray-5"><slot name="note">{{ note }}</slot></span>
  </section>
</template>
