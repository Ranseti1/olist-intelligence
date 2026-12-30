import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const devPort = Number(process.env.VITE_DEV_PORT || 5174)
const apiBase = process.env.VITE_API_TARGET || process.env.VITE_API_BASE || 'http://127.0.0.1:8000'
const apiProxy = {
  '/api/v1/olist': { target: apiBase, changeOrigin: true },
  '/api/v1/platform': { target: apiBase, changeOrigin: true },
  '/api': { target: apiBase, changeOrigin: true },
}

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: devPort,
    strictPort: true,
    proxy: apiProxy,
  },
  preview: {
    host: '127.0.0.1',
    port: 4173,
    strictPort: true,
    proxy: apiProxy,
  },
})
