import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import path from 'path'
import frappeuiPlugin from 'frappe-ui/vite'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  return {
    plugins: [
      frappeuiPlugin({
        lucideIcons: { componentGlobs: [] },
        frappeProxy: false,
        jinjaBootData: false,
        buildConfig: false,
      }),
      vue(),
    ],
    base: '/',
    build: {
      outDir: '../harbor/web/static',
      emptyOutDir: true,
    },
    resolve: {
      alias: { '@': path.resolve(__dirname, 'src') },
    },
    server: {
      port: 5174,
      proxy: { '/api': { target: env.HARBOR_WEB_URL || 'http://127.0.0.1:7100', changeOrigin: true } },
    },
    optimizeDeps: {
      include: ['feather-icons', 'debug'],
      exclude: ['frappe-ui'],
    },
  }
})
