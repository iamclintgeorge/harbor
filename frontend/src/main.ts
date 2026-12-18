import { createApp } from 'vue'
import { FrappeUI } from 'frappe-ui'

import '@/style.css'
import App from '@/App.vue'
import { router } from '@/router'

const app = createApp(App)
app.use(router)
app.use(FrappeUI)
router.isReady().then(() => app.mount('#app'))
