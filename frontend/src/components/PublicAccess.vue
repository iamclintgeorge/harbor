<script setup lang="ts">
import { computed, onBeforeUnmount, watch } from 'vue'
import { Badge, Switch, toast, useCall } from 'frappe-ui'
import Notice from '@/components/common/Notice.vue'
import SettingsRow from '@/components/common/SettingsRow.vue'
import type { PublicStatus } from '@/types'
import { errorMessage } from '@/utils'

const props = defineProps<{ name: string }>()
const emit = defineEmits<{ changed: [] }>()

const status = useCall<PublicStatus>({ url: computed(() => `/api/v1/deployments/${props.name}/public`) })
const update = useCall<PublicStatus, { public: boolean }>({
  url: computed(() => `/api/v1/deployments/${props.name}/public`),
  method: 'PUT',
  immediate: false,
  onSuccess: (data) => {
    status.data = data
    emit('changed')
  },
  onError: (failure) => toast.error(errorMessage(failure)),
})

const isPublic = computed({
  get: () => status.data?.public ?? false,
  set: (value: boolean) => update.submit({ public: value }),
})
const badge = computed(() => {
  const state = status.data?.state
  if (state === 'valid') return { label: 'HTTPS', theme: 'green' as const }
  if (state === 'issuing') return { label: 'Getting certificate', theme: 'blue' as const }
  if (state === 'error') return { label: 'Certificate failed', theme: 'red' as const }
  return null
})
const description = computed(() => {
  const data = status.data
  if (!data?.public || !data.hostnames.length) return "Reach the app from anywhere over HTTPS, with a free Let's Encrypt certificate."
  const expiry = data.expires_at ? ` · Renews automatically, valid until ${new Date(data.expires_at).toLocaleDateString()}` : ''
  return `${data.hostnames[0]}${expiry}`
})

let timer: number | undefined
watch(
  () => status.data?.state,
  (state) => {
    window.clearInterval(timer)
    timer = state === 'issuing' ? window.setInterval(() => status.reload(), 3000) : undefined
    if (state === 'valid') emit('changed')
  },
)
onBeforeUnmount(() => window.clearInterval(timer))
</script>

<template>
  <div v-if="status.data">
    <SettingsRow label="On your domain" :description="description">
      <span class="flex items-center gap-3">
        <Badge v-if="status.data.public && badge" :label="badge.label" :theme="badge.theme" />
        <Switch v-model="isPublic" :disabled="update.loading || status.data.state === 'issuing'" />
      </span>
    </SettingsRow>
    <Notice v-if="status.data.public && status.data.state === 'error'" theme="red" title="Let's Encrypt refused the certificate" class="mb-3.5">
      <pre class="whitespace-pre-wrap font-mono text-xs">{{ status.data.error }}</pre>
    </Notice>
  </div>
</template>
