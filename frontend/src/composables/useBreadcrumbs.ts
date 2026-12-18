import { ref } from 'vue'
import type { RouteLocationRaw } from 'vue-router'

export interface Breadcrumb {
  label: string
  route?: RouteLocationRaw
}

const items = ref<Breadcrumb[] | null>(null)

/** Pages with a deeper trail set it; the shell falls back to the route's title and resets on navigation. */
export function useBreadcrumbs() {
  return {
    items,
    setBreadcrumbs: (value: Breadcrumb[]) => (items.value = value),
    resetBreadcrumbs: () => (items.value = null),
  }
}
