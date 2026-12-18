<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Button, Dropdown, LoadingText, TabList, TabTrigger, Tabs, dialog, toast, useCall } from 'frappe-ui'
import AppOverview from '@/components/AppOverview.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import AppSettings from '@/components/AppSettings.vue'
import BackupsPanel from '@/components/BackupsPanel.vue'
import LogViewer from '@/components/LogViewer.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import { useBreadcrumbs } from '@/composables/useBreadcrumbs'
import type { Deployment } from '@/types'
import { appUrl, errorMessage } from '@/utils'

const props = defineProps<{ name: string }>()
const route = useRoute()
const router = useRouter()
const { setBreadcrumbs } = useBreadcrumbs()

watch(
  () => props.name,
  (name) => setBreadcrumbs([{ label: 'Apps', route: { name: 'Apps' } }, { label: name }]),
  { immediate: true },
)

const app = useCall<Deployment>({ url: computed(() => `/api/v1/deployments/${props.name}`), refetch: true })

const tabs = [
  { label: 'Overview', value: 'overview', icon: 'lucide-layout-grid' },
  { label: 'Logs', value: 'logs', icon: 'lucide-scroll-text' },
  { label: 'Backups', value: 'backups', icon: 'lucide-archive' },
  { label: 'Compose', value: 'compose', icon: 'lucide-braces' },
  { label: 'Settings', value: 'settings', icon: 'lucide-settings' },
]
const activeTab = ref(tabs.some((tab) => tab.value === route.query.tab) ? String(route.query.tab) : 'overview')
watch(activeTab, (tab) => router.replace({ query: tab === 'overview' ? {} : { tab } }))

function action(path: string, done: string) {
  return useCall<Deployment>({
    url: computed(() => `/api/v1/deployments/${props.name}/${path}`),
    method: 'POST',
    immediate: false,
    onSuccess: () => {
      toast.success(done)
      app.reload()
    },
    onError: (failure) => toast.error(errorMessage(failure)),
  })
}

const start = action('start', 'App started')
const stop = action('stop', 'App stopped')
const update = action('update', 'Pulling newer images')

const remove = useCall({
  url: computed(() => `/api/v1/deployments/${props.name}`),
  method: 'DELETE',
  immediate: false,
  onSuccess: () => {
    toast.success(`${props.name} removed`)
    router.push({ name: 'Apps' })
  },
  onError: (failure) => toast.error(errorMessage(failure)),
})

const isRunning = computed(() => ['running', 'partial'].includes(app.data?.status ?? ''))
const isBusy = computed(
  () => app.data?.status === 'deploying' || start.loading || stop.loading || remove.loading || update.loading,
)
const services = computed(() => [...new Set((app.data?.containers ?? []).map((row) => row.service))])
const openUrl = computed(() => app.data?.url ?? (app.data?.ports.length ? appUrl(app.data.ports[0]) : null))

const menuOptions = computed(() => [
  { label: 'Update', icon: 'lucide-download', disabled: isBusy.value, onClick: confirmUpdate },
  { label: 'Remove', icon: 'lucide-trash-2', theme: 'red' as const, disabled: isBusy.value, onClick: confirmRemove },
])

function confirmUpdate() {
  dialog.confirm({
    title: `Update ${props.name}?`,
    message: 'Harbor pulls newer images and recreates the containers that changed. The app restarts briefly.',
    confirmLabel: 'Update',
    onConfirm: async () => {
      await update.submit()
    },
  })
}

function confirmRemove() {
  dialog.confirm({
    title: `Remove ${props.name}?`,
    message: 'Containers are removed. Files in its data folder are kept, so deploying the same name again reuses them.',
    theme: 'red',
    confirmLabel: 'Remove',
    onConfirm: async () => {
      await remove.submit()
    },
  })
}

let timer: number | undefined
watch(
  () => app.data?.status,
  (status) => {
    window.clearInterval(timer)
    timer = status === 'deploying' ? window.setInterval(() => app.reload(), 2000) : undefined
  },
)
onBeforeUnmount(() => window.clearInterval(timer))
</script>

<template>
  <div v-if="app.error && !app.data" class="p-3 md:p-4">
    <EmptyState icon="lucide-package-x" title="Couldn't open this app" :description="errorMessage(app.error)">
      <Button label="Back to apps" icon-left="lucide-arrow-left" :route="{ name: 'Apps' }" />
    </EmptyState>
  </div>

  <template v-else>
    <Tabs v-model="activeTab" class="overflow-x-auto [scrollbar-width:none]">
      <TabList variant="underline" size="md" class="w-max min-w-full px-3 md:px-4">
        <TabTrigger v-for="tab in tabs" :key="tab.value" :value="tab.value" :label="tab.label" :icon-left="tab.icon" class="py-1.5" />
      </TabList>
    </Tabs>

    <div class="p-3 pb-10 md:p-4 md:pb-10">
      <LoadingText v-if="!app.data" />
      <template v-else>
        <AppOverview v-if="activeTab === 'overview'" :app="app.data" />
        <LogViewer v-else-if="activeTab === 'logs'" :name="name" :services="services" />
        <BackupsPanel v-else-if="activeTab === 'backups'" :name="name" @restored="app.reload()" />
        <pre
          v-else-if="activeTab === 'compose'"
          class="overflow-auto rounded-6 border border-outline-gray-1.5 bg-surface-gray-1 p-4 font-mono text-xs leading-5 text-ink-gray-8"
        >{{ app.data.compose }}</pre>
        <AppSettings v-else :app="app.data" :busy="isBusy" @changed="app.reload()" />
      </template>
    </div>
  </template>

  <Teleport defer to="#header-badge">
    <StatusBadge v-if="app.data" :status="app.data.status" class="ml-1" />
  </Teleport>

  <Teleport defer to="#header-actions">
    <template v-if="app.data">
      <Button v-if="isRunning" icon-left="lucide-square" label="Stop" :loading="stop.loading" :disabled="isBusy" @click="stop.submit()" />
      <Button v-else icon-left="lucide-play" label="Start" :loading="start.loading" :disabled="isBusy" @click="start.submit()" />
      <Dropdown :options="menuOptions">
        <template #default="{ open }">
          <Button :active="open" icon="lucide-ellipsis" aria-label="App actions" tooltip="App actions" />
        </template>
      </Dropdown>
      <Button v-if="openUrl" icon-left="lucide-external-link" label="Open app" :href="openUrl" />
    </template>
  </Teleport>
</template>
