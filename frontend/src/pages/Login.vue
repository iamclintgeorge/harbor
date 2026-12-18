<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Button, ErrorMessage, TextInput, useCall } from 'frappe-ui'
import HarborLogo from '@/components/layout/HarborLogo.vue'
import { session } from '@/session'
import { errorMessage } from '@/utils'

type LoginReply = { authenticated: boolean; two_factor_required: boolean }

const router = useRouter()
const route = useRoute()
const password = ref('')
const otp = ref('')
const needsCode = ref(false)
const showPassword = ref(false)
const error = ref('')

const login = useCall<LoginReply, { password: string; otp: string }>({
  url: '/api/v1/session',
  method: 'POST',
  immediate: false,
  onSuccess: (reply) => {
    error.value = ''
    if (reply.authenticated) {
      session.authenticated = true
      router.replace(String(route.query.next || '/'))
      return
    }
    needsCode.value = reply.two_factor_required
  },
  onError: (failure) => (error.value = errorMessage(failure)),
})

function submit() {
  login.submit({ password: password.value, otp: otp.value })
}
</script>

<template>
  <div class="flex h-screen flex-col items-center bg-surface-base p-4 sm:justify-center sm:p-15">
    <form class="flex w-full max-w-[371px] flex-col items-start gap-5 p-6" @submit.prevent="submit">
      <div class="flex flex-col gap-4">
        <HarborLogo class="size-8" />
        <div class="flex flex-col gap-1">
          <h1 class="text-lg-semibold text-ink-gray-9">Sign In</h1>
          <p class="text-p-base text-ink-gray-5">Use your Pilot admin password.</p>
        </div>
      </div>

      <div class="flex w-full flex-col gap-3">
        <TextInput
          v-if="!needsCode"
          v-model="password"
          label="Password"
          :type="showPassword ? 'text' : 'password'"
          placeholder="Enter password"
          autocomplete="current-password"
          autofocus
        >
          <template #prefix><span class="lucide-lock size-4 text-ink-gray-5" aria-hidden="true" /></template>
          <template #suffix>
            <button
              type="button"
              tabindex="-1"
              class="text-ink-gray-5 hover:text-ink-gray-7"
              :aria-label="showPassword ? 'Hide password' : 'Show password'"
              @click="showPassword = !showPassword"
            >
              <span class="size-4" :class="showPassword ? 'lucide-eye-off' : 'lucide-eye'" aria-hidden="true" />
            </button>
          </template>
        </TextInput>
        <template v-else>
          <TextInput v-model="otp" label="Authentication code" placeholder="123456" autocomplete="one-time-code" autofocus>
            <template #prefix><span class="lucide-shield size-4 text-ink-gray-5" aria-hidden="true" /></template>
          </TextInput>
          <p class="text-p-sm text-ink-gray-5">Enter the code from an enrolled device, or one of your recovery codes.</p>
        </template>

        <ErrorMessage :message="error" />
        <Button type="submit" variant="solid" class="w-full" :label="needsCode ? 'Verify' : 'Continue'" :loading="login.loading" />
        <button
          v-if="needsCode"
          type="button"
          class="text-p-sm text-ink-gray-6 hover:text-ink-gray-8 hover:underline"
          @click="needsCode = false; otp = ''"
        >
          Back
        </button>
      </div>
    </form>

    <p class="absolute bottom-6 text-xs text-ink-gray-3">Harbor · Self-hosted apps beside Pilot</p>
  </div>
</template>
