import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import type { Plugin } from 'vite'

const ENTRY = process.env.LDS_ENTRY ?? 'capture.html'

// The capture page's service worker (collector 1.11.0, browser.worker_scopes): capture-sw.js next to capture.html, which
// every server of the page serves beside it (lan.py, the verify servers); the page also runs it as a blob: worker.
function serviceWorker(): Plugin {
  return {
    name: 'lds-capture-sw',
    generateBundle() {
      if (ENTRY !== 'capture.html') return
      const source = readFileSync(new URL('../capture/src/core/capture-sw.js', import.meta.url), 'utf8')
      this.emitFile({ type: 'asset', fileName: 'capture-sw.js', source })
    },
  }
}

// Inline the single JS chunk and the CSS into the page, so it works from file:// and any origin (capture.html) or
// under a strict CSP that allows only its own inline script and style by hash (share.html).
// order 'post': after vite:build-import-analysis has replaced __VITE_PRELOAD__ in the chunk.
function inlineAll(): Plugin {
  return {
    name: 'lds-inline-all',
    enforce: 'post',
    generateBundle: {
      order: 'post',
      handler(_options, bundle) {
        const html = Object.values(bundle).find((f) => f.fileName.endsWith('.html'))
        if (!html || html.type !== 'asset') throw new Error(`${ENTRY} not in the bundle`)
        let src = String(html.source)
        for (const [name, f] of Object.entries(bundle)) {
          if (f.type === 'chunk') {
            const tag = new RegExp(`<script type="module" crossorigin src="[^"]*${f.fileName}"></script>`)
            if (!tag.test(src)) throw new Error(`script tag not found for ${f.fileName}`)
            const code = f.code.replace(/<\/script/gi, '<\\/script')
            // "<!--" then "<script" (no "-->" between) puts the HTML parser where </script> no longer ends the element.
            if (/<!--(?:(?!-->)[\s\S])*<script[\s/>]/i.test(code)) {
              throw new Error(`${f.fileName}: "<!--" followed by "<script" would break the inline script`)
            }
            src = src.replace(tag, () => `<script type="module">${code}</script>`)
            delete bundle[name]
          } else if (f.fileName.endsWith('.css')) {
            const tag = new RegExp(`<link rel="stylesheet" crossorigin href="[^"]*${f.fileName}">`)
            if (!tag.test(src)) throw new Error(`link tag not found for ${f.fileName}`)
            src = src.replace(tag, () => `<style>${String(f.source)}</style>`)
            delete bundle[name]
          }
        }
        html.source = src
      },
    },
  }
}

// After the SPA (which empties the directory): one self-contained page in backend/lds/web/dist per build, the entry
// from LDS_ENTRY (capture.html by default; share.html for share links' viewer; raster.html, the raster probe;
// gpu-probe.html, the GPU probe).
// The public capture page keeps today's look (src/capture/capture.css, a copy of the old style.css): CapturePanel's
// StatusBadge and ProgressBar resolve to frozen copies there, while the app's follow the redesign.
const FROZEN = fileURLToPath(new URL('./src/devicelab/frozen/', import.meta.url))
const frozen = ENTRY === 'capture.html' ? [{ find: /^\.\.\/components\/(StatusBadge|ProgressBar)\.vue$/, replacement: `${FROZEN}$1.vue` }] : []

export default defineConfig({
  base: './',
  plugins: [vue(), tailwindcss(), inlineAll(), serviceWorker()],
  resolve: { alias: frozen },
  build: {
    outDir: '../backend/lds/web/dist',
    emptyOutDir: false,
    copyPublicDir: false,
    assetsInlineLimit: Number.MAX_SAFE_INTEGER,
    cssCodeSplit: false,
    modulePreload: false,
    rolldownOptions: { input: ENTRY, output: { codeSplitting: false } },
  },
})
