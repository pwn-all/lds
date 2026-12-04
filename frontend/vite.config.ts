import tailwindcss from '@tailwindcss/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

const lds = process.env.LDS_URL ?? 'http://127.0.0.1:8765'

// Relative base: the UI is served at "/" or behind a reverse proxy under a sub-path.
export default defineConfig({
  base: './',
  plugins: [vue(), tailwindcss()],
  build: {
    outDir: '../backend/lds/web/dist',
    emptyOutDir: true,
    // The Dashboard chunk carries ECharts (~170 kB gzip); it is lazy-loaded with that route only.
    chunkSizeWarningLimit: 600,
  },
  server: {
    fs: { allow: ['..'] }, // the collectors live in ../capture/src/core
    // `npm run dev`: forward the API and WebSockets to a running `lds serve`; Host and Origin are
    // rewritten because the server rejects foreign ones (DNS-rebinding and CSRF guards).
    proxy: {
      '/api': { target: lds, ws: true, changeOrigin: true, headers: { origin: lds } },
    },
  },
})
