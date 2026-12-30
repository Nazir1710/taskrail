import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

// The browser only ever talks to the origin that served the page. In development Vite
// forwards API requests; in Compose nginx does (nginx.conf.template). The API sends no CORS headers.
const api = process.env.TASKRAIL_API_URL ?? 'http://127.0.0.1:8000'
// The API compares the browser's Origin to Host, including the port.
const forward = { target: api, changeOrigin: false }
const proxy = { '/api': forward, '/health': forward }

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { host: '127.0.0.1', port: 5173, strictPort: true, cors: false, proxy },
  preview: { host: '127.0.0.1', port: 4173, strictPort: true, cors: false, proxy },
  build: {
    // Writes the licenses of the bundled packages to dist/.vite/license.md.
    license: true,
  },
  test: {
    environment: 'jsdom',
    setupFiles: './src/test/setup.ts',
    include: ['src/**/*.test.{ts,tsx}'],
  },
})
