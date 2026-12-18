<script setup lang="ts">
import { computed, ref } from 'vue'
import { Badge, Button, ErrorMessage, LoadingText, Select, TextInput, Tooltip, toast, useCall } from 'frappe-ui'
import EmptyState from '@/components/common/EmptyState.vue'
import StickyToolbar from '@/components/common/StickyToolbar.vue'
import InstallAppDialog from '@/components/InstallAppDialog.vue'
import type { Budget, CatalogApp, CatalogRepo } from '@/types'
import { errorMessage, formatDateTime } from '@/utils'

const catalog = useCall<{ repos: CatalogRepo[]; apps: CatalogApp[] }>({ url: '/api/v1/catalog' })
const budget = useCall<Budget>({ url: '/api/v1/budget' })
const search = ref('')
const category = ref('')
const selected = ref<string | null>(null)
const showInstall = ref(false)
const support = ref('supported')
const failedLogos = ref(new Set<string>())

const sync = useCall({
  url: '/api/v1/catalog/sync',
  method: 'POST',
  immediate: false,
  onSuccess: () => {
    toast.success('App store synced')
    catalog.reload()
  },
  onError: (failure) => toast.error(errorMessage(failure)),
})

const isSynced = computed(() => Boolean(catalog.data?.repos.some((repo) => repo.commit)))
const lastSynced = computed(() => {
  const times = (catalog.data?.repos ?? []).map((repo) => repo.synced_at).filter(Boolean) as string[]
  return times.length ? formatDateTime(times.sort().at(-1)!) : ''
})
const supportOptions = computed(() => [
  { label: 'Installable apps', value: 'supported' },
  { label: `All apps (${unsupportedCount.value} not installable)`, value: 'all' },
])
const categories = computed(() => [...new Set((catalog.data?.apps ?? []).flatMap((app) => app.categories))].sort())
const unsupportedCount = computed(() => (catalog.data?.apps ?? []).filter((app) => app.problems.length).length)
const apps = computed(() => {
  const query = search.value.trim().toLowerCase()
  return (catalog.data?.apps ?? []).filter(
    (app) =>
      (support.value === 'all' || !app.problems.length) &&
      (!category.value || app.categories.includes(category.value)) &&
      (!query || `${app.name} ${app.short_desc} ${app.id}`.toLowerCase().includes(query)),
  )
})

function open(app: CatalogApp) {
  selected.value = app.id
  showInstall.value = true
}
</script>

<template>
  <div class="px-3 pb-10 md:px-4">
    <LoadingText v-if="catalog.loading && !catalog.data" class="pt-4" />
    <ErrorMessage v-else-if="catalog.error" class="pt-4" :message="errorMessage(catalog.error)" />
    <EmptyState
      v-else-if="!isSynced"
      class="mt-4"
      icon="lucide-store"
      title="The app store is empty"
      description="Sync to download the list of apps from the Runtipi app store."
    >
      <Button variant="solid" label="Sync now" :loading="sync.loading" @click="sync.submit()" />
    </EmptyState>
    <template v-else>
      <StickyToolbar class="flex flex-col gap-3">
        <div class="flex items-center gap-2">
          <TextInput v-model="search" placeholder="Search apps" class="flex-1">
            <template #prefix><span class="lucide-search size-4 text-ink-gray-5" aria-hidden="true" /></template>
          </TextInput>
          <Select v-model="support" :options="supportOptions" class="max-w-64" />
        </div>
        <div class="flex gap-1 overflow-x-auto [scrollbar-width:none]">
          <Button :variant="category ? 'ghost' : 'subtle'" icon-left="lucide-layout-grid" label="All" @click="category = ''" />
          <Button
            v-for="name in categories"
            :key="name"
            :variant="category === name ? 'subtle' : 'ghost'"
            :label="name"
            class="shrink-0 capitalize"
            @click="category = category === name ? '' : name"
          />
        </div>
      </StickyToolbar>

      <p class="mb-3 flex items-center gap-2 text-base-medium text-ink-gray-8">
        {{ category ? category.charAt(0).toUpperCase() + category.slice(1) : 'All apps' }}
        <span class="text-sm font-normal text-ink-gray-5">{{ apps.length }}</span>
      </p>
      <div v-if="apps.length" class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
        <article
          v-for="app in apps"
          :key="app.id"
          role="button"
          tabindex="0"
          class="flex cursor-pointer flex-col rounded-6 border border-outline-gray-1.5 p-4 transition-colors hover:border-outline-gray-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-outline-gray-4 dark:bg-surface-gray-0"
          @click="open(app)"
          @keydown.enter="open(app)"
        >
          <div class="flex items-center gap-3">
            <img
              v-if="!failedLogos.has(app.id)"
              :src="`/api/v1/catalog/apps/${app.id}/logo`"
              alt=""
              class="size-6 shrink-0 rounded-4 object-cover"
              loading="lazy"
              @error="failedLogos.add(app.id)"
            />
            <span v-else class="grid size-6 shrink-0 place-items-center rounded-4 bg-surface-gray-2 text-xs-medium text-ink-gray-6">
              {{ app.name.charAt(0).toUpperCase() }}
            </span>
            <h3 class="min-w-0 flex-1 truncate text-base-medium text-ink-gray-8">{{ app.name }}</h3>
            <Tooltip v-if="app.problems.length" :text="app.problems[0]">
              <span class="lucide-triangle-alert size-4 text-ink-amber-6" role="img" aria-label="Harbor can't install this app yet" />
            </Tooltip>
            <Button
              v-else
              size="xs"
              variant="ghost"
              icon="lucide-download"
              class="-mr-1"
              :tooltip="`Install ${app.name}`"
              :aria-label="`Install ${app.name}`"
              @click.stop="open(app)"
            />
          </div>
          <p class="mt-3 truncate text-sm text-ink-gray-6">{{ app.short_desc || 'No description yet.' }}</p>
          <div class="mt-auto flex h-7 items-center gap-3 pt-2 text-xs text-ink-gray-5">
            <span v-if="app.version" class="shrink-0">v{{ app.version.replace(/^v/, '') }}</span>
            <Badge v-for="name in app.categories.slice(0, 2)" :key="name" :label="name" size="sm" class="capitalize" />
          </div>
        </article>
      </div>
      <EmptyState v-else icon="lucide-search" title="No matching apps" description="Try another search or category." />
    </template>
  </div>

  <Teleport defer to="#header-actions">
    <span v-if="lastSynced" class="hidden text-sm text-ink-gray-5 sm:inline">Synced {{ lastSynced }}</span>
    <Button icon-left="lucide-refresh-cw" label="Sync" :loading="sync.loading" @click="sync.submit()" />
  </Teleport>

  <InstallAppDialog v-if="selected" v-model:open="showInstall" :app-id="selected" :budget="budget.data" />
</template>
