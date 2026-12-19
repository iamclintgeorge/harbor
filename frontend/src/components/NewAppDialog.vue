<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Button, Dialog, ErrorMessage, FormControl, Select, TextInput, useCall } from 'frappe-ui'
import type { Budget, Deployment, HarborSettings, ValidationResult } from '@/types'
import Notice from '@/components/common/Notice.vue'
import { getInstallNotice } from '@/memory'
import { errorMessage, formatMemory, lanHostname } from '@/utils'

const props = defineProps<{ budget: Budget | null }>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ deployed: [] }>()
const router = useRouter()

const EXAMPLE = `services:
  whoami:
    image: traefik/whoami
    ports:
      - "8081:80"
`
const NO_PROXY = ''

const form = reactive({ name: '', compose: EXAMPLE, memory: 512, cpus: 1, target: NO_PROXY, subdomain: '' })
const envRows = ref<{ key: string; value: string }[]>([])
const error = ref('')
const services = ref<Record<string, number[]> | null>(null)
const settings = useCall<HarborSettings>({ url: '/api/v1/settings', immediate: false })

watch(open, (isOpen) => {
  if (!isOpen) return
  settings.reload()
  error.value = ''
  if (!props.budget) return
  form.memory = props.budget.default_app_mb
  form.cpus = props.budget.default_app_cpus
})
// The service list belongs to the compose file it came from.
watch(() => form.compose, () => {
  services.value = null
  form.target = NO_PROXY
})

const memoryHelp = computed(() =>
  props.budget ? `At most. All apps share ${formatMemory(props.budget.harbor_mb)}.` : '',
)
const memoryNotice = computed(() => getInstallNotice(props.budget, Number(form.memory)))
const canRoute = computed(() => Boolean(settings.data?.nginx && settings.data.lan_enabled))
const targets = computed(() => [
  { label: 'No hostname, use published ports', value: NO_PROXY },
  ...Object.entries(services.value ?? {}).flatMap(([service, ports]) =>
    ports.map((port) => ({ label: `${service} · port ${port}`, value: `${service}:${port}` })),
  ),
])
const hostname = computed(() =>
  settings.data && form.target ? lanHostname(form.subdomain || form.name || 'app', settings.data) : '',
)

function buildParams() {
  const env = Object.fromEntries(envRows.value.filter((row) => row.key).map((row) => [row.key.trim(), row.value]))
  const params: Record<string, unknown> = {
    name: form.name.trim(),
    compose: form.compose,
    env,
    memory_mb: Number(form.memory),
    cpus: Number(form.cpus),
  }
  if (form.target) {
    const [service, port] = form.target.split(':')
    params.subdomain = (form.subdomain || form.name).trim()
    params.proxy = { service, port: Number(port) }
  }
  return params
}

const check = useCall<ValidationResult, Record<string, unknown>>({
  url: '/api/v1/deployments',
  method: 'POST',
  immediate: false,
  onSuccess: (result) => {
    error.value = ''
    services.value = result.services
    const first = Object.entries(result.services).find(([, ports]) => ports.length)
    if (first && canRoute.value) form.target = `${first[0]}:${first[1][0]}`
  },
  onError: (failure) => (error.value = errorMessage(failure)),
})

const deploy = useCall<Deployment, Record<string, unknown>>({
  url: '/api/v1/deployments',
  method: 'POST',
  immediate: false,
  onSuccess: (deployment) => {
    open.value = false
    emit('deployed')
    router.push({ name: 'App', params: { name: deployment.name } })
  },
  onError: (failure) => (error.value = errorMessage(failure)),
})

function findPorts() {
  const { subdomain, proxy, ...params } = buildParams()
  check.submit({ ...params, validate_only: true })
}
</script>

<template>
  <Dialog v-model:open="open" title="New app from a compose file" size="2xl">
    <form id="new-app" class="space-y-4" @submit.prevent="deploy.submit(buildParams())">
      <FormControl
        v-model="form.name"
        label="Name"
        description="Lowercase letters, digits and hyphens. Used for the app's folder and its address."
        placeholder="whoami"
        required
      />
      <FormControl
        v-model="form.compose"
        type="textarea"
        label="docker-compose.yml"
        description="Store data under ./data/. Ports you publish as host:container stay open on the server's IP."
        :rows="12"
        class="[&_textarea]:font-mono"
        required
      />

      <div v-if="canRoute" class="space-y-3 rounded-6 border border-outline-gray-1.5 p-4">
        <div class="flex items-center justify-between gap-4">
          <div>
            <div class="text-base-medium text-ink-gray-8">Hostname</div>
            <p class="text-p-sm text-ink-gray-6">Open the app by name through nginx instead of a port.</p>
          </div>
          <Button label="Find web ports" icon-left="lucide-search" :loading="check.loading" :disabled="!form.name" @click="findPorts" />
        </div>
        <template v-if="services">
          <Select v-model="form.target" :options="targets" label="Forward to" />
          <template v-if="form.target">
            <FormControl v-model="form.subdomain" label="Subdomain" :placeholder="form.name" />
            <p class="text-p-sm text-ink-gray-6">
              Opens at <span class="font-mono text-ink-gray-8">http://{{ hostname }}</span>. The forwarded port is no longer published on the server's IP.
            </p>
          </template>
        </template>
      </div>

      <div class="space-y-2">
        <div class="text-sm font-medium text-ink-gray-7">Environment variables</div>
        <div v-for="(row, index) in envRows" :key="index" class="flex gap-2">
          <TextInput v-model="row.key" placeholder="KEY" class="w-1/3 font-mono" />
          <TextInput v-model="row.value" placeholder="value" class="flex-1" />
          <Button icon="lucide-x" variant="ghost" aria-label="Remove variable" @click="envRows.splice(index, 1)" />
        </div>
        <Button label="Add variable" icon-left="lucide-plus" @click="envRows.push({ key: '', value: '' })" />
      </div>
      <div class="grid grid-cols-2 gap-4">
        <FormControl v-model="form.memory" type="number" label="Memory (MB)" :description="memoryHelp" required />
        <FormControl v-model="form.cpus" type="number" label="CPU cores" description="Can be a fraction, like 0.5." required />
      </div>
      <Notice v-if="memoryNotice" v-bind="memoryNotice" />
      <ErrorMessage :message="error" />
    </form>
    <template #actions>
      <div class="flex justify-end gap-2">
        <Button variant="ghost" label="Cancel" @click="open = false" />
        <Button type="submit" form="new-app" variant="solid" label="Deploy" :loading="deploy.loading" />
      </div>
    </template>
  </Dialog>
</template>
