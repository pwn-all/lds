// What a worker scope reports of the browser (collector 1.11.0, browser.worker_scopes). The capture page runs this file
// as a dedicated and a shared worker from a blob: URL (capture/src/core/collect/scopes.ts); the capture build
// emits it as capture-sw.js next to capture.html, which every server of the page serves as the page's service worker.
// Plain JavaScript: it runs as is in all three scopes.
const read = () => {
  const n = self.navigator
  const year = new Date().getFullYear()
  const opts = Intl.DateTimeFormat().resolvedOptions()
  const ua = n.userAgentData
  const out = {
    user_agent: n.userAgent,
    platform: n.platform,
    hardware_concurrency: n.hardwareConcurrency ?? null,
    device_memory: n.deviceMemory ?? null,
    languages: n.languages ? [...n.languages] : null,
    timezone: opts.timeZone,
    locale: opts.locale,
    date_offsets: [new Date(year, 0, 1).getTimezoneOffset(), new Date(year, 6, 1).getTimezoneOffset()],
    ua_data: ua ? { brands: ua.brands.map((b) => ({ brand: b.brand, version: b.version })), platform: ua.platform, mobile: ua.mobile } : null,
    webgl: null,
  }
  if (typeof OffscreenCanvas !== 'function') return out
  try {
    const gl = new OffscreenCanvas(1, 1).getContext('webgl')
    if (gl) {
      const dbg = gl.getExtension('WEBGL_debug_renderer_info')
      out.webgl = {
        vendor: gl.getParameter(gl.VENDOR),
        renderer: gl.getParameter(gl.RENDERER),
        unmasked_vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : null,
        unmasked_renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : null,
      }
      gl.getExtension('WEBGL_lose_context')?.loseContext()
    }
  } catch (e) {
    out.webgl = { error: String(e) }
  }
  return out
}

const answer = () => {
  try {
    return read()
  } catch (e) {
    return { error: e instanceof Error ? `${e.name}: ${e.message}` : String(e) }
  }
}

if (typeof ServiceWorkerGlobalScope === 'function' && self instanceof ServiceWorkerGlobalScope) {
  self.addEventListener('install', () => self.skipWaiting())
  self.addEventListener('message', (e) => e.ports[0]?.postMessage(answer()))
} else if (typeof SharedWorkerGlobalScope === 'function' && self instanceof SharedWorkerGlobalScope) {
  self.addEventListener('connect', (e) => e.ports[0].postMessage(answer()))
} else {
  self.postMessage(answer())
}
