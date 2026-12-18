<script setup lang="ts">
import { computed } from 'vue'
import { Switch, dialog, toast, useCall } from 'frappe-ui'
import EmptyState from '@/components/common/EmptyState.vue'
import SettingsRow from '@/components/common/SettingsRow.vue'
import PublicAccess from '@/components/PublicAccess.vue'
import type { Deployment, HardwareInfo } from '@/types'
import { errorMessage } from '@/utils'

const props = defineProps<{ app: Deployment; busy: boolean }>()
const emit = defineEmits<{ changed: [] }>()

const hardware = useCall<HardwareInfo>({ url: '/api/v1/hardware' })
const updateGpu = useCall<Deployment, { gpu: boolean }>({
  url: computed(() => `/api/v1/deployments/${props.app.name}/gpu`),
  method: 'PUT',
  immediate: false,
  onSuccess: () => emit('changed'),
  onError: (failure) => toast.error(errorMessage(failure)),
})

const gpu = computed({
  get: () => props.app.gpu,
  set: (value: boolean) =>
    dialog.confirm({
      title: value ? 'Give the app the GPU?' : 'Take the GPU away?',
      message: 'The app restarts to apply this. Media servers such as Jellyfin use the GPU for hardware transcoding.',
      confirmLabel: value ? 'Give GPU' : 'Take away',
      onConfirm: async () => {
        await updateGpu.submit({ gpu: value })
      },
    }),
})

const hasSettings = computed(() => Boolean(props.app.subdomain || hardware.data?.gpu))
</script>

<template>
  <div class="max-w-3xl">
    <div v-if="hasSettings" class="divide-y divide-outline-gray-1">
      <PublicAccess v-if="app.subdomain" :name="app.name" @changed="emit('changed')" />
      <SettingsRow
        v-if="hardware.data?.gpu"
        label="Hardware acceleration"
        :description="`Pass this server's GPU (${hardware.data.render_nodes[0]}) to the app's main service.`"
      >
        <Switch v-model="gpu" :disabled="busy || updateGpu.loading" />
      </SettingsRow>
    </div>
    <EmptyState
      v-else-if="hardware.data"
      icon="lucide-settings"
      title="Nothing to change here"
      description="Apps with a hostname can go on your domain, and apps on a server with a GPU can use it."
    />
  </div>
</template>
