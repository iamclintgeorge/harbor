<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { Badge, Button, Dropdown, ErrorMessage, LoadingText, Select, TextInput, dialog, toast, useCall } from 'frappe-ui'
import AppLogo from '@/components/AppLogo.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import Notice from '@/components/common/Notice.vue'
import StickyToolbar from '@/components/common/StickyToolbar.vue'
import Table from '@/components/common/Table.vue'
import NewAppDialog from '@/components/NewAppDialog.vue'
import MemoryBar from '@/components/MemoryBar.vue'
import ServerSummary from '@/components/ServerSummary.vue'
import StatusDot from '@/components/StatusDot.vue'
import { APP_STATUS } from '@/status'
import type { AgentInfo, AppStats, Budget, Deployment, HardwareInfo } from '@/types'
import { appUrl, errorMessage, formatMemory } from '@/utils'

const showNewApp = ref(false)
const search = ref('')
const statusFilter = ref('all')

const apps = useCall<Deployment[]>({ url: '/api/v1/deployments' })
const budget = useCall<Budget>({ url: '/api/v1/budget' })
const stats = useCall<AppStats[]>({ url: '/api/v1/stats' })
const agent = useCall<AgentInfo>({ url: '/api/v1/agent' })
const hardware = useCall<HardwareInfo>({ url: '/api/v1/hardware' })

const statsByName = computed(() => Object.fromEntries((stats.data ?? []).map((row) => [row.name, row])))

const agentProblem = computed(() => {
  if (agent.error) return errorMessage(agent.error)
  if (!agent.data) return ''
  if (!agent.data.docker_version) return 'Docker is not running on this server. Install Docker to deploy apps.'
  if (agent.data.cgroup_version !== 2) return 'This server uses cgroup v1. Harbor needs cgroup v2 to cap app resources.'
  return ''
})

const statusOptions = [
  { label: 'Status', value: 'all' },
  ...Object.entries(APP_STATUS).map(([value, info]) => ({ label: info.label, value })),
]

const filteredApps = computed(() => {
  const query = search.value.trim().toLowerCase()
  return (apps.data ?? []).filter(
    (app) => (!query || app.name.includes(query)) && (statusFilter.value === 'all' || app.status === statusFilter.value),
  )
})
const isFiltered = computed(() => Boolean(search.value.trim()) || statusFilter.value !== 'all')

const columns = [
  { label: 'App', key: 'name', class: 'w-1/3' },
  { label: 'Status', key: 'status' },
  { label: 'Address', key: 'address', class: 'text-ink-gray-6' },
  { label: 'Memory', key: 'memory', class: 'text-ink-gray-6 tabular-nums' },
  { label: 'CPU', key: 'cpu', class: 'text-ink-gray-6 tabular-nums' },
  { label: '', key: 'actions', class: 'w-10' },
]

const rows = computed(() =>
  filteredApps.value.map((app) => {
    const usage = statsByName.value[app.name]
    return {
      id: app.name,
      app,
      address: app.url ? app.url.replace(/^https?:\/\//, '') : app.ports.map((port) => `:${port}`).join('  '),
      memory: usage?.memory_mb != null ? `${formatMemory(Math.round(usage.memory_mb))} of ${formatMemory(app.memory_mb)}` : `${formatMemory(app.memory_mb)} cap`,
      cpu: usage?.cpu_percent != null ? `${usage.cpu_percent}%` : '',
    }
  }),
)

function openUrl(app: Deployment) {
  return app.url ?? (app.ports.length ? appUrl(app.ports[0]) : null)
}

function menuOptions(app: Deployment) {
  const url = openUrl(app)
  return [
    ...(url ? [{ label: 'Open app', icon: 'lucide-external-link', onClick: () => window.open(url, '_blank', 'noopener') }] : []),
    { label: 'View logs', icon: 'lucide-scroll-text', route: { name: 'App', params: { name: app.name }, query: { tab: 'logs' } } },
    { label: 'Backups', icon: 'lucide-archive', route: { name: 'App', params: { name: app.name }, query: { tab: 'backups' } } },
  ]
}

const enableZram = useCall<HardwareInfo, { size_percent: number; algorithm: string }>({
  url: '/api/v1/hardware/zram',
  method: 'POST',
  immediate: false,
  onSuccess: (info) => {
    hardware.data = info
    toast.success('zram is on')
  },
  onError: (failure) => toast.error(errorMessage(failure)),
})

function confirmZram() {
  dialog.confirm({
    title: 'Turn on zram?',
    message:
      'zram keeps a compressed swap area in memory, so a short memory spike slows the server down instead of stopping an app. It uses up to half of RAM, only while needed.',
    confirmLabel: 'Turn on',
    onConfirm: async () => {
      await enableZram.submit({ size_percent: 50, algorithm: 'zstd' })
    },
  })
}

function reload() {
  apps.reload()
  budget.reload()
}

const timer = window.setInterval(() => {
  apps.reload()
  stats.reload()
  budget.reload()
}, 5000)
onBeforeUnmount(() => window.clearInterval(timer))
</script>

<template>
  <div class="space-y-4 px-3 pb-10 pt-4 md:px-4">
    <Notice v-if="agentProblem" theme="red" title="Harbor can't deploy apps yet" :description="agentProblem" />
    <Notice
      v-if="budget.data?.over_budget"
      theme="amber"
      title="Apps have more memory than this server can give them"
      :description="`Apps were given ${formatMemory(budget.data.allocated_mb)} but Harbor's budget here is ${formatMemory(budget.data.harbor_mb)}. Apps keep running, but new ones can't be added until you stop or shrink some.`"
    />
    <Notice
      v-if="hardware.data?.zram.suggested"
      theme="blue"
      title="Small servers run better with zram"
      :description="hardware.data.zram.available ? 'A short memory spike then slows the server down instead of stopping an app.' : 'Install systemd-zram-generator on the server to turn it on.'"
      :primary-action="hardware.data.zram.available ? { label: 'Turn on zram', onClick: confirmZram } : undefined"
    />

    <ServerSummary v-if="budget.data" :budget="budget.data" :hardware="hardware.data ?? null" />
    <MemoryBar v-if="budget.data" :budget="budget.data" />
  </div>

  <div class="px-3 pb-10 md:px-4">
    <StickyToolbar class="flex items-center gap-2 !pt-0">
      <TextInput v-model="search" placeholder="Search" class="flex-1">
        <template #prefix><span class="lucide-search size-4 text-ink-gray-5" aria-hidden="true" /></template>
      </TextInput>
      <Select v-model="statusFilter" :options="statusOptions" class="max-w-40">
        <template #item-prefix="{ item }">
          <span v-if="item.value !== 'all'" class="size-1.5 shrink-0 rounded-full" :class="APP_STATUS[item.value as keyof typeof APP_STATUS].dot" />
        </template>
      </Select>
    </StickyToolbar>

    <LoadingText v-if="apps.loading && !apps.data" />
    <ErrorMessage v-else-if="apps.error" :message="errorMessage(apps.error)" />
    <Table v-else-if="rows.length" :columns="columns" :rows="rows">
      <template #name="{ row }">
        <router-link :to="{ name: 'App', params: { name: row.app.name } }" class="flex w-fit items-center gap-2.5 font-medium text-ink-gray-8">
          <AppLogo :name="row.app.name" :catalog-app="row.app.catalog_app" class="size-4" />
          {{ row.app.name }}
        </router-link>
      </template>
      <template #status="{ row }">
        <StatusDot :status="row.app.status" />
      </template>
      <template #actions="{ row }">
        <Dropdown :options="menuOptions(row.app)">
          <template #default="{ open }">
            <Button variant="ghost" :active="open" icon="lucide-ellipsis" :aria-label="`${row.app.name} actions`" />
          </template>
        </Dropdown>
      </template>
    </Table>
    <EmptyState
      v-else
      icon="lucide-package"
      :title="isFiltered ? 'No matching apps' : 'No apps yet'"
      :description="isFiltered ? 'No apps match your search or status filter.' : 'Paste a docker-compose.yml, or install one from the app store.'"
    />
  </div>

  <Teleport defer to="#header-badge">
    <Badge v-if="apps.data" :label="String(filteredApps.length)" />
  </Teleport>
  <Teleport defer to="#header-actions">
    <Button variant="solid" icon-left="lucide-plus" label="New app" @click="showNewApp = true" />
  </Teleport>

  <NewAppDialog v-model:open="showNewApp" :budget="budget.data" @deployed="reload" />
</template>
