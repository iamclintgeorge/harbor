import type { Budget } from '@/types'
import { formatMemory } from '@/utils'

export interface MemoryNotice {
  theme: 'amber' | 'red'
  title: string
  description: string
}

// What to tell the owner before an app with this limit is installed, or null when all limits fit.
export function getInstallNotice(budget: Budget | null, memoryMb: number): MemoryNotice | null {
  if (!budget || !memoryMb) return null
  const total = formatMemory(budget.harbor_mb)
  if (budget.full) {
    return {
      theme: 'red',
      title: 'Memory is almost full',
      description: `Apps are using ${formatMemory(budget.used_mb ?? 0)} of the ${total} they share. Stop one before adding more.`,
    }
  }
  const asked = budget.allocated_mb + memoryMb
  if (asked <= budget.harbor_mb) return null
  return {
    theme: 'amber',
    title: 'Apps may be stopped if memory runs out',
    description: `With this one, your apps may ask for ${formatMemory(asked)}, but they share ${total}. That works while they don't all need it at once. If they do, the server stops one of them. Frappe is not affected.`,
  }
}
