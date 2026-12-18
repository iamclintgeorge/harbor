<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { FrappeUIProvider } from 'frappe-ui'
import Shell from '@/components/Shell.vue'

const route = useRoute()
const isPublic = computed(() => route.meta.public === true)
</script>

<template>
  <FrappeUIProvider>
    <RouterView v-if="isPublic" />
    <Shell v-else>
      <RouterView />
    </Shell>
  </FrappeUIProvider>
</template>
