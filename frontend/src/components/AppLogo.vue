<script setup lang="ts">
import { ref, watch } from 'vue'

const props = defineProps<{ name: string; catalogApp?: string }>()

const failed = ref(false)
watch(() => props.catalogApp, () => (failed.value = false))
</script>

<template>
  <img
    v-if="catalogApp && !failed"
    :src="`/api/v1/catalog/apps/${catalogApp}/logo`"
    alt=""
    class="shrink-0 rounded-4 object-cover"
    loading="lazy"
    @error="failed = true"
  />
  <span
    v-else
    class="grid shrink-0 place-items-center rounded-4 bg-surface-gray-2 text-xs-medium text-ink-gray-6"
    aria-hidden="true"
  >
    {{ name.charAt(0).toUpperCase() }}
  </span>
</template>
