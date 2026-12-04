import { readFileSync } from 'node:fs'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import type { Plugin } from 'vite'

// The collectors' service worker (core/capture-sw.js, browser.worker_scopes) beside index.html: its scope is the page's
// directory, with the licenses. public/realm-probe.js (the tampering checks' realms) is copied as it is.
function serviceWorker(): Plugin {
  return {
    name: 'lds-capture-sw',
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: 'capture-sw.js', source: readFileSync(new URL('./src/core/capture-sw.js', import.meta.url), 'utf8') })
      // the built page carries Vue's runtime: its license and ours travel with it
      for (const f of ['LICENSE', 'THIRD_PARTY_NOTICES.md']) this.emitFile({ type: 'asset', fileName: `${f}.txt`, source: readFileSync(new URL(`./${f}`, import.meta.url), 'utf8') })
    },
  }
}

// Relative base: the same build works at a domain's root, under any sub-path (GitHub Pages: /<repo>/) and on the
// server. No inline script (modulePreload polyfill off), so the server's CSP needs only 'self'.
export default defineConfig({
  base: './',
  plugins: [vue(), serviceWorker()],
  build: { outDir: 'dist', emptyOutDir: true, modulePreload: { polyfill: false }, target: 'es2020' },
  server: { fs: { allow: ['.'] } },
})
