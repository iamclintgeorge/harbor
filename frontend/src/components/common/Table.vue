<script setup lang="ts" generic="Row extends Record<string, any>">
export interface Column {
  key: string
  label: string
  class?: string
}

withDefaults(defineProps<{ columns: Column[]; rows: Row[]; rowHeight?: number }>(), { rowHeight: 40 })

defineSlots<{
  [key: string]: (props: { row: Row; column: Column; index: number }) => any
}>()
</script>

<template>
  <div class="min-h-0 overflow-auto">
    <table class="min-w-full border-separate border-spacing-0 text-left">
      <thead>
        <tr>
          <th
            v-for="column in columns"
            :key="column.key"
            class="sticky top-0 z-10 whitespace-nowrap bg-surface-gray-2 p-2 text-sm font-normal text-ink-gray-5 first:rounded-l-4 last:rounded-r-4 dark:bg-surface-gray-1"
            :class="column.class"
          >
            {{ column.label }}
          </th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(row, index) in rows" :key="row.id ?? index">
          <td
            v-for="column in columns"
            :key="column.key"
            class="whitespace-nowrap px-2"
            :class="column.class"
            :style="{ height: `${rowHeight}px` }"
          >
            <slot :name="column.key" :row="row" :column="column" :index="index">{{ row[column.key] }}</slot>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
tbody tr:not(:last-child) td {
  @apply border-b border-outline-gray-1;
}

tbody tr:hover td {
  @apply bg-surface-gray-1;
}

tbody tr:hover td:first-child {
  @apply rounded-l-4;
}

tbody tr:hover td:last-child {
  @apply rounded-r-4;
}
</style>
