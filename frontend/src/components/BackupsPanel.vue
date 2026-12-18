<script setup lang="ts">
import { computed, ref } from 'vue'
import { Button, Dropdown, ErrorMessage, LoadingText, Switch, dialog, toast, useCall } from 'frappe-ui'
import EmptyState from '@/components/common/EmptyState.vue'
import Table from '@/components/common/Table.vue'
import type { Snapshot } from '@/types'
import { errorMessage, formatBytes, formatDateTime } from '@/utils'

const props = defineProps<{ name: string }>()
const emit = defineEmits<{ restored: [] }>()

const base = computed(() => `/api/v1/deployments/${props.name}/backups`)
const snapshots = useCall<Snapshot[]>({ url: base })
const keepRunning = defineModel<boolean>('keepRunning', { default: false })

const create = useCall<Snapshot, { stop: boolean }>({
  url: base,
  method: 'POST',
  immediate: false,
  onSuccess: () => {
    toast.success('Snapshot saved')
    snapshots.reload()
  },
  onError: (failure) => toast.error(errorMessage(failure)),
})

// The snapshot a restore or delete acts on; the URL is read when submit() runs.
const target = ref('')
const restoreCall = useCall({ url: computed(() => `${base.value}/${target.value}/restore`), method: 'POST', immediate: false })
const deleteCall = useCall({ url: computed(() => `${base.value}/${target.value}`), method: 'DELETE', immediate: false })

async function run(call: { submit: () => Promise<unknown> }, snapshot: Snapshot) {
  target.value = snapshot.snapshot
  try {
    await call.submit()
  } catch (failure) {
    toast.error(errorMessage(failure))
    throw failure
  }
}

function restore(snapshot: Snapshot) {
  dialog.prompt({
    title: `Restore ${props.name}?`,
    message: `The app goes back to ${formatDateTime(snapshot.created_at)}. Files and volumes changed since then are replaced. If the restored app doesn't start, Harbor puts the current version back.`,
    theme: 'red',
    confirmLabel: 'Restore',
    fields: [
      {
        name: 'confirm',
        label: `Type ${props.name} to confirm`,
        required: true,
        validate: (value) => (value === props.name ? null : `Type ${props.name} exactly.`),
      },
    ],
    onConfirm: async () => {
      await run(restoreCall, snapshot)
      toast.success(`${props.name} restored`)
      emit('restored')
    },
  })
}

const columns = [
  { label: 'Date', key: 'date', class: 'w-1/3' },
  { label: 'Size', key: 'size', class: 'tabular-nums' },
  { label: 'Snapshot', key: 'snapshot', class: 'text-ink-gray-6' },
  { label: '', key: 'actions', class: 'w-10' },
]

const rows = computed(() =>
  (snapshots.data ?? []).map((snapshot) => ({
    id: snapshot.snapshot,
    item: snapshot,
    date: formatDateTime(snapshot.created_at),
    size: formatBytes(snapshot.size_bytes),
    snapshot: snapshot.snapshot,
  })),
)

function menuOptions(snapshot: Snapshot) {
  return [
    { label: 'Download', icon: 'lucide-download', onClick: () => window.open(`${base.value}/${snapshot.snapshot}/download`, '_blank') },
    { label: 'Restore', icon: 'lucide-history', onClick: () => restore(snapshot) },
    { label: 'Delete', icon: 'lucide-trash-2', theme: 'red' as const, onClick: () => remove(snapshot) },
  ]
}

function remove(snapshot: Snapshot) {
  dialog.confirm({
    title: 'Delete this snapshot?',
    message: 'The tarball is deleted from this server.',
    theme: 'red',
    confirmLabel: 'Delete',
    onConfirm: async () => {
      await run(deleteCall, snapshot)
      snapshots.reload()
    },
  })
}
</script>

<template>
  <div class="mb-3 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
    <div>
      <p class="text-base-medium text-ink-gray-8">Snapshots</p>
      <p class="mt-1.5 text-sm text-ink-gray-5">The app's settings, data folder and Docker volumes. Storage folders from Settings and files changed inside containers are not included.</p>
    </div>
    <div class="flex shrink-0 items-center gap-3">
      <Switch v-model="keepRunning" label="Keep running" />
      <Button icon-left="lucide-archive" label="Snapshot now" :loading="create.loading" @click="create.submit({ stop: !keepRunning })" />
    </div>
  </div>
  <LoadingText v-if="snapshots.loading && !snapshots.data" />
  <ErrorMessage v-else-if="snapshots.error" :message="errorMessage(snapshots.error)" />
  <Table v-else-if="rows.length" :columns="columns" :rows="rows">
    <template #actions="{ row }">
      <Dropdown :options="menuOptions(row.item)">
        <template #default="{ open }">
          <Button variant="ghost" :active="open" icon="lucide-ellipsis" :aria-label="`${row.snapshot} actions`" />
        </template>
      </Dropdown>
    </template>
  </Table>
  <EmptyState v-else compact icon="lucide-archive" title="No snapshots yet" description="Snapshot now saves the app as it is. Keep running is faster, but databases may be caught mid-write." />
</template>
