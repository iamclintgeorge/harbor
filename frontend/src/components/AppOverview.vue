<script setup lang="ts">
import { computed, onBeforeUnmount } from 'vue'
import { useCall } from 'frappe-ui'
import Notice from '@/components/common/Notice.vue'
import StatCard from '@/components/common/StatCard.vue'
import type { AppStats, Deployment } from '@/types'
import { appUrl, formatDateTime, formatMemory } from '@/utils'

const props = defineProps<{ app: Deployment }>()

const stats = useCall<AppStats[]>({ url: '/api/v1/stats' })
const usage = computed(() => stats.data?.find((row) => row.name === props.app.name))
const timer = window.setInterval(() => stats.reload(), 5000)
onBeforeUnmount(() => window.clearInterval(timer))

const addresses = computed(() => [
  ...(props.app.url ? [{ label: props.app.url.replace(/^https?:\/\//, ''), href: props.app.url }] : []),
  ...props.app.ports.map((port) => ({ label: `:${port}`, href: appUrl(port) })),
])
const runningCount = computed(() => props.app.containers.filter((row) => row.state === 'running').length)
const memoryPercent = computed(() => `${Math.min(100, ((usage.value?.memory_mb ?? 0) / props.app.memory_mb) * 100)}%`)

const details = computed(() => [
  {
    label: 'Source',
    value: props.app.source === 'catalog' ? `App store · ${props.app.catalog_app} @ ${props.app.catalog_commit.slice(0, 7)}` : 'Compose file',
  },
  { label: 'Hostname', value: props.app.subdomain ? props.app.url?.replace(/^https?:\/\//, '') ?? props.app.subdomain : 'None' },
  { label: 'GPU', value: props.app.gpu ? 'Passed through' : 'Off' },
  { label: 'Logs kept', value: '10 MB × 3 per container' },
  { label: 'Created', value: formatDateTime(props.app.created_at) },
  { label: 'Updated', value: formatDateTime(props.app.updated_at) },
])
</script>

<template>
  <div class="flex flex-col gap-4">
    <Notice v-if="app.error" theme="red" title="Something went wrong" :description="app.error" />

    <Notice
      v-if="app.status === 'out_of_memory' || usage?.out_of_memory"
      :theme="app.status === 'out_of_memory' ? 'red' : 'amber'"
      :title="app.status === 'out_of_memory' ? 'Stopped: ran out of memory' : 'This app ran out of memory and was restarted'"
      :description="`It needed more than its ${formatMemory(app.memory_mb)} limit, or all apps together were out of memory. Stop another app, or install it again with a higher limit.`"
    />

    <section class="grid gap-3 sm:grid-cols-2 md:gap-4 lg:grid-cols-4">
      <StatCard label="Address" :value="addresses[0]?.label ?? 'No published ports'" :note="addresses.length > 1 ? `${addresses.length - 1} more` : 'Opens in a new tab'">
        <template #value>
          <a v-if="addresses[0]" :href="addresses[0].href" target="_blank" rel="noopener" class="flex items-center gap-1.5 hover:underline">
            <span class="truncate">{{ addresses[0].label }}</span>
            <span class="lucide-external-link size-3.5 shrink-0 text-ink-gray-5" aria-hidden="true" />
          </a>
          <span v-else class="text-ink-gray-5">No published ports</span>
        </template>
      </StatCard>
      <StatCard
        label="Memory"
        :hint="`limit ${formatMemory(app.memory_mb)}`"
        :value="usage?.memory_mb != null ? formatMemory(Math.round(usage.memory_mb)) : '-'"
        note="In use right now"
      >
        <span class="flex h-7 items-center">
          <span class="flex h-1.5 w-full overflow-hidden rounded-full bg-surface-gray-2">
            <span class="bg-surface-gray-7" :style="{ width: memoryPercent }" />
          </span>
        </span>
      </StatCard>
      <StatCard
        label="CPU"
        :hint="`limit ${app.cpus} ${app.cpus === 1 ? 'core' : 'cores'}`"
        :value="usage?.cpu_percent != null ? `${usage.cpu_percent}%` : '-'"
        note="Percent of one core"
      />
      <StatCard label="Containers" :value="`${runningCount} of ${app.containers.length} running`" :note="app.containers.map((row) => row.service).join(', ')" />
    </section>

    <section class="grid overflow-hidden rounded-6 border border-outline-gray-1.5 lg:grid-cols-2">
      <div class="flex min-w-0 flex-col px-5 py-4.5 lg:border-r lg:border-outline-gray-1.5">
        <span class="mb-3 flex h-5 items-center text-base-medium text-ink-gray-8">App information</span>
        <span v-for="row in details" :key="row.label" class="grid h-9 grid-cols-[auto_minmax(0,1fr)] items-center gap-3 text-base">
          <span class="text-ink-gray-6">{{ row.label }}</span>
          <span class="truncate text-right text-ink-gray-8">{{ row.value }}</span>
        </span>
      </div>
      <div class="flex min-w-0 flex-col border-t border-outline-gray-1.5 px-5 py-4.5 lg:border-t-0">
        <span class="mb-3 flex h-5 items-center text-base-medium text-ink-gray-8">Containers</span>
        <span v-for="row in app.containers" :key="row.service" class="grid h-9 grid-cols-[minmax(0,1fr)_auto] items-center gap-3 text-base">
          <span class="flex items-center gap-2 text-ink-gray-8">
            <span class="size-1.5 shrink-0 rounded-full" :class="row.state === 'running' ? 'bg-surface-green-8' : 'bg-surface-gray-5'" />
            <span class="truncate">{{ row.service }}</span>
          </span>
          <span class="text-sm text-ink-gray-5">{{ row.status || row.state }}</span>
        </span>
        <span v-if="!app.containers.length" class="text-sm text-ink-gray-5">No containers yet</span>
      </div>
    </section>

    <section class="flex flex-col gap-3 rounded-6 border border-outline-gray-1.5 px-5 py-4.5">
      <span class="flex h-5 items-center text-base-medium text-ink-gray-8">Deploy log</span>
      <pre class="max-h-80 overflow-auto rounded-4 bg-surface-gray-1 p-3 font-mono text-xs leading-5 text-ink-gray-7">{{ app.log || 'No output yet.' }}</pre>
    </section>
  </div>
</template>
