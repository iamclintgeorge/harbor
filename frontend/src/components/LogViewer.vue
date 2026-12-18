<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Button, ErrorMessage, Select, Switch, useCall } from 'frappe-ui'
import { errorMessage } from '@/utils'

const props = defineProps<{ name: string; services: string[] }>()

const MAX_LINES = 5000
const TAIL = 200
const ALL = ''

const service = ref(ALL)
const follow = ref(true)
const lines = ref<string[]>([])
const error = ref('')
const viewer = ref<HTMLElement | null>(null)
let source: EventSource | null = null

const serviceOptions = computed(() => [
  { label: 'All services', value: ALL },
  ...props.services.map((name) => ({ label: name, value: name })),
])
const query = computed(() => {
  const params = new URLSearchParams({ tail: String(TAIL) })
  if (service.value) params.set('service', service.value)
  return params.toString()
})

const snapshot = useCall<{ lines: string[] }>({
  url: computed(() => `/api/v1/deployments/${props.name}/logs?${query.value}`),
  immediate: false,
  onSuccess: (data) => show(data.lines),
  onError: (failure) => (error.value = errorMessage(failure)),
})

function show(next: string[]) {
  lines.value = next.slice(-MAX_LINES)
  scrollToEnd()
}

function append(line: string) {
  lines.value.push(line)
  if (lines.value.length > MAX_LINES) lines.value.splice(0, lines.value.length - MAX_LINES)
  scrollToEnd()
}

function scrollToEnd() {
  const element = viewer.value
  if (!element) return
  const isAtEnd = element.scrollHeight - element.scrollTop - element.clientHeight < 40
  if (isAtEnd) nextTick(() => (element.scrollTop = element.scrollHeight))
}

function close() {
  source?.close()
  source = null
}

function open() {
  close()
  error.value = ''
  if (!follow.value) {
    snapshot.reload()
    return
  }
  lines.value = []
  source = new EventSource(`/api/v1/deployments/${props.name}/logs/stream?${query.value}`)
  source.onmessage = (event) => append(JSON.parse(event.data).line)
  source.addEventListener('done', close)
  source.addEventListener('error', (event) => {
    const data = (event as MessageEvent).data
    // The browser fires a plain error when the connection drops; a data payload is the agent's own error.
    error.value = data ? JSON.parse(data).message : 'The live view stopped. Turn Live off and on to reconnect.'
    close()
  })
}

watch([service, follow], open, { immediate: true })
onBeforeUnmount(close)
</script>

<template>
  <div class="flex flex-col gap-3">
    <div class="flex flex-wrap items-center gap-2">
      <Select v-model="service" :options="serviceOptions" class="w-48" />
      <Switch v-model="follow" label="Live" />
      <Button v-if="!follow" icon-left="lucide-refresh-cw" label="Refresh" :loading="snapshot.loading" @click="open" />
      <span class="ml-auto text-sm text-ink-gray-5">Last {{ MAX_LINES.toLocaleString() }} lines at most</span>
    </div>
    <ErrorMessage :message="error" />
    <pre
      ref="viewer"
      class="h-[calc(100dvh-14rem)] min-h-80 overflow-auto whitespace-pre-wrap break-all rounded-6 border border-outline-gray-1.5 bg-surface-gray-1 p-4 font-mono text-xs leading-5 text-ink-gray-8"
    >{{ lines.length ? lines.join('\n') : 'No output yet.' }}</pre>
  </div>
</template>
