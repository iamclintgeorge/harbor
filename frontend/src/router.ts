import { createRouter, createWebHistory } from 'vue-router'
import { checkSession } from '@/session'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', name: 'Login', component: () => import('@/pages/Login.vue'), meta: { public: true } },
    { path: '/', name: 'Apps', component: () => import('@/pages/Apps.vue'), meta: { title: 'Apps' } },
    { path: '/apps/:name', name: 'App', component: () => import('@/pages/AppDetail.vue'), props: true, meta: { title: 'Apps' } },
    { path: '/store', name: 'Store', component: () => import('@/pages/Store.vue'), meta: { title: 'App store' } },
    { path: '/settings', name: 'Settings', component: () => import('@/pages/Settings.vue'), meta: { title: 'Settings' } },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

router.beforeEach(async (to) => {
  const authenticated = await checkSession()
  if (!to.meta.public && !authenticated) return { name: 'Login', query: { next: to.fullPath } }
  if (to.name === 'Login' && authenticated) return { name: 'Apps' }
  return true
})
