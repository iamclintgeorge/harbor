<script setup lang="ts">
import { computed } from 'vue'
import StatCard from '@/components/common/StatCard.vue'
import type { Budget, HardwareInfo } from '@/types'
import { formatMemory } from '@/utils'

const props = defineProps<{ budget: Budget; hardware: HardwareInfo | null }>()

const percent = (megabytes: number, total: number) => `${Math.min(100, Math.max(0, (megabytes / (total || 1)) * 100))}%`

const serverNote = computed(() => {
  const info = props.hardware
  if (!info) return ''
  return [info.cpu_model, info.gpu && 'GPU', info.zram.active && 'zram on'].filter(Boolean).join(' · ')
})
</script>

<template>
  <div class="grid gap-3 sm:grid-cols-2 md:gap-4 lg:grid-cols-4">
    <StatCard
      label="Given to apps"
      :hint="`of ${formatMemory(budget.harbor_mb)}`"
      :value="formatMemory(budget.allocated_mb)"
      :note="budget.overcommitted ? 'More than there is, so apps share' : `${formatMemory(budget.free_mb)} not given out yet`"
    >
      <span class="flex h-7 items-center">
        <span class="flex h-1.5 w-full overflow-hidden rounded-full bg-surface-gray-2">
          <span class="bg-surface-gray-7" :style="{ width: percent(budget.allocated_mb, budget.harbor_mb) }" />
        </span>
      </span>
    </StatCard>

    <StatCard
      label="In use now"
      hint="All apps"
      :value="budget.used_mb === null ? '-' : formatMemory(budget.used_mb)"
      :note="`${formatMemory(budget.available_mb)} free on this server`"
    >
      <span class="flex h-7 items-center">
        <span class="flex h-1.5 w-full overflow-hidden rounded-full bg-surface-gray-2">
          <span class="bg-surface-gray-7" :style="{ width: percent(budget.used_mb ?? 0, budget.harbor_mb) }" />
        </span>
      </span>
    </StatCard>

    <StatCard
      label="Kept for Frappe"
      :hint="`of ${formatMemory(budget.total_mb)}`"
      :value="formatMemory(budget.reserve_mb)"
      note="Frappe, MariaDB and Redis"
    >
      <span class="flex h-7 items-center">
        <span class="flex h-1.5 w-full overflow-hidden rounded-full bg-surface-gray-2">
          <span class="bg-surface-gray-7" :style="{ width: percent(budget.reserve_mb, budget.total_mb) }" />
        </span>
      </span>
    </StatCard>

    <StatCard
      label="Server"
      :hint="budget.tier"
      :value="hardware ? `${hardware.cpus} cores · ${formatMemory(hardware.memory_mb)}` : formatMemory(budget.total_mb)"
      :note="serverNote"
    />
  </div>
</template>
