<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Button, Dialog, ErrorMessage, FormControl, LoadingText, Select, Switch, useCall } from 'frappe-ui'
import Notice from '@/components/common/Notice.vue'
import type { Budget, CatalogAppDetail, CatalogField, Deployment, HarborSettings } from '@/types'
import { getInstallNotice } from '@/memory'
import { errorMessage, formatMemory } from '@/utils'

const props = defineProps<{ appId: string; budget: Budget | null }>()
const open = defineModel<boolean>('open', { required: true })
const router = useRouter()

const NO_STORAGE = ''
const form = reactive({
  name: '',
  hostname: true,
  subdomain: '',
  host_port: 0,
  storage_root: NO_STORAGE,
  memory: 512,
  cpus: 1,
})
const memoryNotice = computed(() => getInstallNotice(props.budget, Number(form.memory)))
const values = ref<Record<string, string | number | boolean>>({})
const error = ref('')

const app = useCall<CatalogAppDetail>({
  url: computed(() => `/api/v1/catalog/apps/${props.appId}`),
  immediate: false,
  onSuccess: (detail) => reset(detail),
})
const settings = useCall<HarborSettings>({ url: '/api/v1/settings', immediate: false })

watch(
  [open, () => props.appId],
  ([isOpen]) => {
    if (!isOpen) return
    error.value = ''
    app.reload()
    settings.reload()
  },
  { immediate: true },
)

function slug(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^[^a-z]+|-+$/g, '').slice(0, 31).replace(/-+$/, '')
}

function reset(detail: CatalogAppDetail) {
  form.name = slug(detail.name) || slug(detail.id)
  form.subdomain = ''
  form.host_port = detail.port
  form.storage_root = NO_STORAGE
  if (props.budget) {
    form.memory = props.budget.default_app_mb
    form.cpus = props.budget.default_app_cpus
  }
  values.value = Object.fromEntries(
    detail.fields.map((field) => [field.env_variable, field.default ?? (field.type === 'boolean' ? false : '')]),
  )
}

const canUseHostname = computed(() => Boolean(settings.data?.nginx && settings.data.hostname_pattern))
const hostname = computed(() =>
  settings.data?.hostname_pattern?.replace('{label}', form.subdomain || form.name || props.appId),
)
const storageOptions = computed(() => [
  { label: 'Inside the app’s data folder', value: NO_STORAGE },
  ...(settings.data?.storage_roots ?? []).map((root) => ({ label: root, value: root })),
])

function inputType(field: CatalogField): 'password' | 'number' | 'email' | 'text' {
  if (field.type === 'random' || field.type === 'password') return 'password'
  if (field.type === 'number') return 'number'
  if (field.type === 'email') return 'email'
  return 'text'
}

function fieldDescription(field: CatalogField): string {
  if (field.type === 'random') return 'Generated for you. Keep it or type your own.'
  return field.warning || field.hint
}

const install = useCall<Deployment, Record<string, unknown>>({
  url: computed(() => `/api/v1/catalog/apps/${props.appId}/install`),
  method: 'POST',
  immediate: false,
  onSuccess: (deployment) => {
    open.value = false
    router.push({ name: 'App', params: { name: deployment.name } })
  },
  onError: (failure) => (error.value = errorMessage(failure)),
})

function submit() {
  const fields = app.data?.fields ?? []
  const cleaned = Object.fromEntries(
    fields.map((field) => {
      const value = values.value[field.env_variable]
      return [field.env_variable, field.type === 'number' && value !== '' ? Number(value) : value]
    }),
  )
  install.submit({
    name: form.name.trim(),
    values: cleaned,
    hostname: canUseHostname.value && form.hostname,
    subdomain: form.subdomain.trim() || undefined,
    host_port: Number(form.host_port),
    storage_root: form.storage_root || undefined,
    memory_mb: Number(form.memory),
    cpus: Number(form.cpus),
  })
}
</script>

<template>
  <Dialog v-model:open="open" :title="app.data ? `Install ${app.data.name}` : 'Install app'" size="2xl">
    <LoadingText v-if="app.loading && !app.data" />
    <ErrorMessage v-else-if="app.error" :message="errorMessage(app.error)" />
    <form v-else-if="app.data" id="install-app" class="space-y-4" @submit.prevent="submit">
      <p class="text-p-base text-ink-gray-7">{{ app.data.description }}</p>
      <p class="text-p-sm text-ink-gray-5">
        Version {{ app.data.version }} ·
        <a v-if="app.data.website" :href="app.data.website" target="_blank" rel="noopener" class="text-ink-blue-link">Website</a>
        <span v-if="app.data.website"> · </span>
        From {{ app.data.repo.replace('https://github.com/', '') }} @ {{ app.data.commit.slice(0, 7) }}
      </p>
      <Notice v-if="app.data.problems.length" theme="amber" title="Harbor can't install this app yet" :description="app.data.problems.join(' ')" />

      <template v-else>
        <FormControl v-model="form.name" label="Name" description="Lowercase letters, digits and hyphens." required />

        <div v-if="app.data.fields.length" class="space-y-3">
          <template v-for="field in app.data.fields" :key="field.env_variable">
            <Switch v-if="field.type === 'boolean'" v-model="values[field.env_variable] as boolean" :label="field.label" :description="field.hint" />
            <Select
              v-else-if="field.options.length"
              v-model="values[field.env_variable] as string"
              :options="field.options"
              :label="field.label"
              :description="field.hint"
              :required="field.required"
            />
            <FormControl
              v-else
              v-model="values[field.env_variable]"
              :type="inputType(field)"
              :label="field.label"
              :placeholder="field.placeholder"
              :description="fieldDescription(field)"
              :required="field.required"
            />
          </template>
        </div>

        <div class="space-y-3" :class="canUseHostname && 'rounded-6 border border-outline-gray-1.5 p-4'">
          <Switch v-if="canUseHostname" v-model="form.hostname" label="Open by name" description="Through nginx, instead of a port on the server's IP." />
          <template v-if="canUseHostname && form.hostname">
            <FormControl v-model="form.subdomain" label="Subdomain" :placeholder="form.name" />
            <p class="text-p-sm text-ink-gray-6">Opens at <span class="font-mono text-ink-gray-8">http://{{ hostname }}</span></p>
          </template>
          <FormControl v-else v-model="form.host_port" type="number" label="Port" description="The app opens on this port of the server's IP." required />
        </div>

        <Select
          v-if="app.data.uses_storage && storageOptions.length > 1"
          v-model="form.storage_root"
          :options="storageOptions"
          label="Media and files"
          description="Approved folders come from Settings. Harbor's backups don't include them."
        />

        <div class="grid grid-cols-2 gap-4">
          <FormControl
            v-model="form.memory"
            type="number"
            label="Memory (MB)"
            :description="budget ? `At most. All apps share ${formatMemory(budget.harbor_mb)}.` : ''"
            required
          />
          <FormControl v-model="form.cpus" type="number" label="CPU cores" required />
        </div>
        <Notice v-if="memoryNotice" v-bind="memoryNotice" />
        <ErrorMessage :message="error" />
      </template>
    </form>
    <template #actions>
      <div class="flex justify-end gap-2">
        <Button variant="ghost" label="Cancel" @click="open = false" />
        <Button
          type="submit"
          form="install-app"
          variant="solid"
          label="Install"
          :loading="install.loading"
          :disabled="!app.data || app.data.problems.length > 0 || budget?.full"
        />
      </div>
    </template>
  </Dialog>
</template>
