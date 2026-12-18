<script setup lang="ts">
import { computed, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Breadcrumbs, DesktopShell } from 'frappe-ui'
import Sidebar from '@/components/layout/Sidebar.vue'
import { useBreadcrumbs } from '@/composables/useBreadcrumbs'

const route = useRoute()
const { items, resetBreadcrumbs } = useBreadcrumbs()

watch(() => route.name, resetBreadcrumbs)

const breadcrumbs = computed(() => items.value ?? (route.meta.title ? [{ label: String(route.meta.title) }] : []))
</script>

<template>
  <DesktopShell class="h-screen">
    <template #sidebar>
      <Sidebar />
    </template>

    <header
      class="sticky top-0 z-20 flex min-h-12 flex-col justify-center border-b border-outline-gray-1.5 bg-surface-base px-3 md:px-4"
    >
      <div class="flex flex-1 items-center gap-1">
        <Breadcrumbs :items="breadcrumbs" />
        <div id="header-badge" class="flex items-center" />
        <div id="header-actions" class="ml-auto flex items-center gap-2" />
      </div>
    </header>

    <slot />
  </DesktopShell>
</template>
