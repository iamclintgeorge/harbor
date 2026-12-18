<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { Button, ErrorMessage, FormControl, LoadingText, Select, Switch, TextInput, toast, useCall } from 'frappe-ui'
import Notice from '@/components/common/Notice.vue'
import SettingsRow from '@/components/common/SettingsRow.vue'
import type { HarborSettings, HostnameStyle } from '@/types'
import { errorMessage, lanHostname } from '@/utils'

const settings = useCall<HarborSettings>({ url: '/api/v1/settings' })
const form = reactive({
  lan_name: '',
  lan_enabled: true,
  hostname_style: 'flat' as HostnameStyle,
  storage_roots: [] as string[],
  base_domain: '',
  letsencrypt_email: '',
  dashboard_public: false,
  backup_keep: 7,
  backup_nightly: false,
})
const newRoot = ref('')

watch(
  () => settings.data,
  (data) =>
    data &&
    Object.assign(form, {
      lan_name: data.lan_name,
      lan_enabled: data.lan_enabled,
      hostname_style: data.hostname_style,
      storage_roots: [...data.storage_roots],
      base_domain: data.base_domain,
      letsencrypt_email: data.letsencrypt_email,
      dashboard_public: data.dashboard_public,
      backup_keep: data.backup_keep,
      backup_nightly: data.backup_nightly,
    }),
  { immediate: true },
)

function addRoot() {
  const path = newRoot.value.trim()
  if (path && !form.storage_roots.includes(path)) form.storage_roots.push(path)
  newRoot.value = ''
}

const styles = [
  { label: 'whoami-box.local', value: 'flat', description: 'Opens on every device.' },
  { label: 'whoami.box.local', value: 'nested', description: 'Only Apple devices open these without extra setup.' },
]

const example = computed(() => (form.lan_name ? lanHostname('whoami', form) : ''))

const save = useCall<HarborSettings, typeof form>({
  url: '/api/v1/settings',
  method: 'PUT',
  immediate: false,
  onSuccess: (data) => {
    settings.data = data
    newRoot.value = ''
    if (data.errors?.length) toast.error(`Saved, but ${data.errors.length} route(s) failed. ${data.errors[0]}`)
    else toast.success('Settings saved')
  },
  onError: (failure) => toast.error(errorMessage(failure)),
})
</script>

<template>
  <div class="max-w-3xl px-3 pb-10 pt-4 md:px-4">
    <LoadingText v-if="settings.loading && !settings.data" />
    <ErrorMessage v-else-if="settings.error" :message="errorMessage(settings.error)" />
    <div v-else-if="settings.data" class="flex flex-col gap-10">
      <section>
        <h2 class="text-lg-semibold text-ink-gray-8">Local network</h2>
        <Notice
          v-if="!settings.data.nginx"
          class="mt-3"
          theme="amber"
          title="nginx is not installed"
          description="Apps can only be opened on IP:port until nginx is installed on this server."
        />
        <div class="divide-y divide-outline-gray-1">
          <SettingsRow label="Give apps .local names">
            <template #description>
              Devices on the same Wi-Fi open apps by name, without setting up DNS.
              <template v-if="!settings.data.mdns">Install avahi-daemon to publish the names.</template>
            </template>
            <Switch v-model="form.lan_enabled" />
          </SettingsRow>
          <div v-if="form.lan_enabled" class="flex flex-col gap-3 py-3.5">
            <div class="grid gap-3 sm:grid-cols-2">
              <FormControl v-model="form.lan_name" label="Server name" description="Lowercase letters, digits and hyphens." required />
              <Select v-model="form.hostname_style" :options="styles" label="Name style" />
            </div>
            <p v-if="example" class="text-p-sm text-ink-gray-6">
              An app with subdomain whoami opens at <span class="text-ink-gray-8">http://{{ example }}</span>
            </p>
          </div>
          <SettingsRow label="LAN address" description="Where devices on your network reach this server.">
            <span class="tabular-nums text-base text-ink-gray-8">{{ settings.data.lan_ip ?? 'Not connected' }}</span>
          </SettingsRow>
          <SettingsRow label="Harbor dashboard" description="Harbor's own address on your network.">
            <a v-if="settings.data.dashboard_url" :href="settings.data.dashboard_url" class="text-base text-ink-gray-8 hover:underline">
              {{ settings.data.dashboard_url.replace(/^https?:\/\//, '') }}
            </a>
            <span v-else class="text-sm text-ink-gray-5">Port 7100 only</span>
          </SettingsRow>
        </div>
      </section>

      <section>
        <h2 class="text-lg-semibold text-ink-gray-8">Your domain</h2>
        <p class="mt-1 text-p-sm text-ink-gray-6">Put apps on the internet as app.your-domain over HTTPS. Turn it on per app, in the app's settings.</p>
        <Notice
          v-if="!settings.data.certbot"
          class="mt-3"
          theme="amber"
          title="certbot is not installed"
          description="Install it on the server (apt-get install certbot) to get certificates."
        />
        <div class="mt-3 grid gap-3 sm:grid-cols-2">
          <FormControl v-model="form.base_domain" label="Base domain" placeholder="apps.example.com" />
          <FormControl
            v-model="form.letsencrypt_email"
            type="email"
            label="Email for Let's Encrypt"
            description="Used only if a certificate can't renew."
          />
        </div>
        <div v-if="form.base_domain" class="divide-y divide-outline-gray-1">
          <SettingsRow label="DNS record" description="Create it at your domain provider. Ports 80 and 443 must reach this server.">
            <span class="text-base text-ink-gray-8">*.{{ form.base_domain }} → A record, public IP</span>
          </SettingsRow>
          <SettingsRow :label="`Open Harbor at harbor.${form.base_domain}`" description="Anyone can then reach the sign-in page. Your Pilot password protects it.">
            <Switch v-model="form.dashboard_public" />
          </SettingsRow>
        </div>
      </section>

      <section>
        <h2 class="text-lg-semibold text-ink-gray-8">Storage folders</h2>
        <p class="mt-1 text-p-sm text-ink-gray-6">
          Folders on this server that apps may use, such as a media library. Apps from the store can pick one when you install them. Backups don't include them.
        </p>
        <div v-if="form.storage_roots.length" class="mt-3 divide-y divide-outline-gray-1">
          <div v-for="(root, index) in form.storage_roots" :key="root" class="flex h-10 items-center justify-between">
            <span class="text-base text-ink-gray-8">{{ root }}</span>
            <Button icon="lucide-x" variant="ghost" :aria-label="`Remove ${root}`" @click="form.storage_roots.splice(index, 1)" />
          </div>
        </div>
        <div class="mt-3 flex gap-2">
          <TextInput v-model="newRoot" placeholder="/srv/media" class="flex-1" @keydown.enter.prevent="addRoot" />
          <Button icon-left="lucide-plus" label="Add folder" :disabled="!newRoot.trim()" @click="addRoot" />
        </div>
      </section>

      <section>
        <h2 class="text-lg-semibold text-ink-gray-8">Backups</h2>
        <div class="divide-y divide-outline-gray-1">
          <SettingsRow label="Nightly snapshots" description="Snapshot every app at 2 am. Each app stops for a moment while it's archived.">
            <Switch v-model="form.backup_nightly" />
          </SettingsRow>
          <SettingsRow label="Snapshots to keep" description="Per app. Older ones are deleted after each new snapshot.">
            <TextInput v-model="form.backup_keep" type="number" class="w-20" />
          </SettingsRow>
          <SettingsRow label="Host backup scripts">
            <template #description>
              Copy every snapshot with <span class="font-mono text-xs">harbor backup --all --json</span>.
            </template>
          </SettingsRow>
        </div>
      </section>
    </div>
  </div>

  <Teleport defer to="#header-actions">
    <Button
      variant="solid"
      label="Save"
      :loading="save.loading"
      :disabled="!settings.data"
      @click="save.submit({ ...form, backup_keep: Number(form.backup_keep) })"
    />
  </Teleport>
</template>
