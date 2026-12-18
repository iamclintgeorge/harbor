<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Sidebar, SidebarCollapseToggle, SidebarHeader, SidebarItem, useCall, useColorScheme } from 'frappe-ui'
import HarborLogo from '@/components/layout/HarborLogo.vue'
import { session } from '@/session'
import type { HarborSettings } from '@/types'

const route = useRoute()
const router = useRouter()
const { setColorScheme } = useColorScheme()
const settings = useCall<HarborSettings>({ url: '/api/v1/settings' })

const items = [
  { label: 'Apps', icon: 'lucide-layout-grid', to: '/', match: ['Apps', 'App'] },
  { label: 'App store', icon: 'lucide-store', to: '/store', match: ['Store'] },
  { label: 'Settings', icon: 'lucide-settings', to: '/settings', match: ['Settings'] },
]

const signOut = useCall({
  url: '/api/v1/session',
  method: 'DELETE',
  immediate: false,
  onSuccess: () => {
    session.authenticated = false
    router.push({ name: 'Login' })
  },
})

const menuItems = computed(() => [
  {
    label: 'Theme',
    icon: 'lucide-sun-moon',
    submenu: [
      { label: 'Light', icon: 'lucide-sun', onClick: () => setColorScheme('light') },
      { label: 'Dark', icon: 'lucide-moon', onClick: () => setColorScheme('dark') },
      { label: 'System', icon: 'lucide-monitor', onClick: () => setColorScheme('system') },
    ],
  },
  { label: 'Sign out', icon: 'lucide-log-out', onClick: () => signOut.submit() },
])
</script>

<template>
  <Sidebar collapsible class="group border-r border-outline-gray-1.5">
    <SidebarHeader title="Harbor" :subtitle="settings.data?.lan_name ?? 'Self-hosted apps'" :menu-items="menuItems" :logo="HarborLogo" />
    <nav class="flex-1 overflow-y-auto px-2 pt-2">
      <SidebarItem
        v-for="item in items"
        :key="item.to"
        :icon="item.icon"
        :route="item.to"
        :active="item.match.includes(String(route.name))"
        class="mb-0.5 text-sm"
      >
        {{ item.label }}
      </SidebarItem>
    </nav>
    <SidebarCollapseToggle class="mx-2 mb-2 mt-auto" />
  </Sidebar>
</template>
