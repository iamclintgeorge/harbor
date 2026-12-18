import { reactive } from 'vue'
import { useCall } from 'frappe-ui'

type SessionState = { authenticated: boolean }

export const session = reactive({ checked: false, authenticated: false })

const sessionCall = useCall<SessionState>({ url: '/api/v1/session', immediate: false })

export async function checkSession(): Promise<boolean> {
  if (!session.checked) {
    const state = await sessionCall.execute().catch(() => null)
    session.authenticated = Boolean(state?.authenticated)
    session.checked = true
  }
  return session.authenticated
}
