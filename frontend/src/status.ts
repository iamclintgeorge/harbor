import type { AppStatus } from '@/types'

type StatusInfo = { label: string; dot: string; theme: 'green' | 'blue' | 'amber' | 'red' | 'gray' }

export const APP_STATUS: Record<AppStatus, StatusInfo> = {
  running: { label: 'Running', dot: 'bg-surface-green-8', theme: 'green' },
  deploying: { label: 'Deploying', dot: 'bg-surface-blue-8', theme: 'blue' },
  partial: { label: 'Partly running', dot: 'bg-surface-amber-8', theme: 'amber' },
  stopped: { label: 'Stopped', dot: 'bg-surface-gray-5', theme: 'gray' },
  out_of_memory: { label: 'Stopped: ran out of memory', dot: 'bg-surface-red-8', theme: 'red' },
  error: { label: 'Error', dot: 'bg-surface-red-8', theme: 'red' },
}

export function getStatusInfo(status: AppStatus): StatusInfo {
  return APP_STATUS[status] ?? { label: status, dot: 'bg-surface-gray-5', theme: 'gray' }
}
