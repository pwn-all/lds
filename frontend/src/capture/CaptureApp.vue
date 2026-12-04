<script setup lang="ts">
// Modes by location: verify (LDS session, automatic, POST /result), LAN (https /c/<token>/, "Send to LDS"),
// otherwise download (file:// or any origin; nothing can be posted without CORS).
import { onMounted, ref } from 'vue'
import { downloadJson } from '../util'
import CapturePanel from '../devicelab/CapturePanel.vue'
import { buildDoc, exportName, runBenchmarks, scanDevice, trackConditions } from '../../../capture/src/core/capture'
import type { Progress } from '../../../capture/src/core/capture'
import { mediaModes } from '../../../capture/src/core/collect/media'
import { requestLocalFonts } from '../../../capture/src/core/fontCandidates'
import type { DeviceSnapshotDoc } from '../../../capture/src/core/types'

const q = new URLSearchParams(location.search)
// Verify mode skips consent, so only the LDS session origin (diagnostics/browser.py) may ask for it.
const sessionOrigin = location.protocol === 'http:' && location.hostname === '127.0.0.1' && location.pathname === '/lab.html'
const mode =
  q.get('mode') === 'verify' && sessionOrigin
    ? 'verify'
    : location.protocol === 'https:' && /^\/c\/[A-Za-z0-9_-]{16,}\/$/.test(location.pathname)
      ? 'lan'
      : 'download'

const state = ref<'running' | 'done' | 'error'>('running')
const message = ref('')
const progress = ref<Progress | null>(null)
const sent = ref('')
const sending = ref(false)

async function verify(): Promise<void> {
  const names = (q.get('bench') ?? '').split(',').map((s) => s.trim()).filter(Boolean)
  const localFonts = q.get('fonts') === '1' ? requestLocalFonts() : null // LDS granted the permission
  const acceptedAt = new Date().toISOString()
  const snapshot = trackConditions()
  try {
    const scan = await scanDevice({ localFonts, cpuModel: '' }, (p) => (progress.value = p))
    scan.observations.push(...(await mediaModes(scan.observations))) // the cameras and microphone LDS granted, closed before the benchmarks
    const bench = await runBenchmarks(names, true, (p) => (progress.value = p))
    const doc = buildDoc({
      device: { name: 'LDS session', device_type: 'other', platform: 'other', description: '' },
      acceptedAt,
      conditions: await snapshot('Automatic LDS session capture (consent given by the LDS operator)'),
      observations: scan.observations,
      benchmarks: bench.benchmarks,
      errors: [...scan.errors, ...bench.errors],
    })
    const r = await post(doc)
    if (!r.ok) throw new Error(`LDS answered HTTP ${r.status}`)
    state.value = 'done'
    message.value = 'done'
  } catch (e) {
    state.value = 'error'
    message.value = e instanceof Error ? e.message : String(e)
    await post({ error: message.value.slice(0, 500) }).catch(() => {}) // LDS fails the session now, not at its timeout
  }
}

function post(body: unknown): Promise<Response> {
  return fetch(`/result?nonce=${encodeURIComponent(q.get('nonce') ?? '')}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

async function send(doc: DeviceSnapshotDoc): Promise<void> {
  sending.value = true
  sent.value = ''
  try {
    const r = await fetch('./submit', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(doc) })
    sent.value = r.status === 201 ? 'Sent to LDS. You can close this page.' : `LDS refused the snapshot (HTTP ${r.status}): ${(await r.text()).slice(0, 300)}`
  } catch (e) {
    sent.value = `Could not reach LDS: ${e instanceof Error ? e.message : String(e)}`
  } finally {
    sending.value = false
  }
}

onMounted(() => {
  if (mode === 'verify') void verify()
})
</script>

<template>
  <main class="mx-auto max-w-6xl space-y-3 p-4">
    <header>
      <h1 class="text-lg font-semibold">LDS Device Capture</h1>
      <p class="text-xs text-muted">
        <template v-if="mode === 'verify'">Automatic capture inside an LDS session.</template>
        <template v-else-if="mode === 'lan'">Connected to LDS on your network: review the result, then send it.</template>
        <template v-else>Offline page: export the result as a JSON file and import it in LDS (Device Lab → Import / Export).</template>
      </p>
    </header>

    <section v-if="mode === 'verify'" class="card p-3" role="status" aria-live="polite" :data-state="state">
      <p v-if="state === 'running'">
        Capturing{{ progress ? `: ${progress.phase} ${progress.label} (${progress.done}/${progress.total})` : '…' }}
      </p>
      <p v-else-if="state === 'done'" id="lds-done">done</p>
      <p v-else class="text-red-700 dark:text-red-300">Error: {{ message }}</p>
    </section>

    <CapturePanel v-else>
      <template #actions="{ doc, busy }">
        <button class="btn" type="button" :disabled="!doc || busy" @click="doc && downloadJson(exportName(doc), doc)">Export JSON</button>
        <button v-if="mode === 'lan'" class="btn btn-primary" type="button" :disabled="!doc || busy || sending" @click="doc && send(doc)">
          Send to LDS
        </button>
      </template>
    </CapturePanel>
    <p v-if="sent" role="status" class="font-medium">{{ sent }}</p>
  </main>
</template>
