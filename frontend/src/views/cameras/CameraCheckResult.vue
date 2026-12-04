<script setup lang="ts">
import { computed } from 'vue'
import type { Camera, CameraCheck } from '../../api/types'
import StatusBadge from '../../components/StatusBadge.vue'

const props = defineProps<{ camera: Camera; check: CameraCheck }>()
const want = computed(() => props.camera.settings)
const ok = (v: boolean | null) => (v === null ? 'skipped' : v ? 'ok' : 'failed')
const videoLabels = (list: CameraCheck['devices_before_permission']) =>
  (list ?? []).filter((d) => d.kind === 'videoinput').map((d) => d.label || '(empty label)')
</script>

<template>
  <div class="space-y-4">
    <section aria-labelledby="h-names">
      <h4 id="h-names" class="mb-1 text-sm font-semibold">Three names</h4>
      <table class="tbl tbl-dense">
        <tbody>
          <tr>
            <th scope="row" class="!static w-32">Browser label</th>
            <td class="font-mono text-xs break-all">{{ check.browser_label ?? '—' }}</td>
            <td class="text-xs text-muted">MediaDeviceInfo.label — what web pages see, after camera permission</td>
          </tr>
          <tr>
            <th scope="row" class="!static">OS device name</th>
            <td class="font-mono text-xs">{{ check.os_label ?? 'none' }}</td>
            <td class="text-xs text-muted">Registered in the OS (v4l2loopback card label); other programs see it too</td>
          </tr>
          <tr>
            <th scope="row" class="!static">Internal name</th>
            <td class="font-mono text-xs">{{ check.internal_name }}</td>
            <td class="text-xs text-muted">Only inside LDS; never visible to pages or the OS</td>
          </tr>
        </tbody>
      </table>
    </section>

    <section aria-labelledby="h-match">
      <h4 id="h-match" class="mb-1 text-sm font-semibold">Requested vs observed</h4>
      <table class="tbl tbl-dense">
        <thead><tr><th>Check</th><th>Requested</th><th>Observed in Chromium</th><th>Result</th></tr></thead>
        <tbody>
          <tr>
            <td>Resolution</td>
            <td class="tabular-nums">{{ want.width }}×{{ want.height }}</td>
            <td class="tabular-nums">{{ check.video_size ? `${check.video_size.width}×${check.video_size.height}` : '—' }}</td>
            <td><StatusBadge :status="ok(check.matches.resolution)" /></td>
          </tr>
          <tr>
            <td>Frame rate (±20 %)</td>
            <td class="tabular-nums">{{ want.fps }} fps</td>
            <td class="tabular-nums">{{ check.measured_fps ?? '—' }} fps measured</td>
            <td><StatusBadge :status="ok(check.matches.fps_within_20pct)" /></td>
          </tr>
          <tr>
            <td>Label = OS name</td>
            <td>{{ check.os_label ?? 'n/a' }}</td>
            <td>{{ check.browser_label ?? '—' }}</td>
            <td><StatusBadge :status="ok(check.matches.label)" /></td>
          </tr>
          <tr>
            <td>Released after stop</td>
            <td>track ends</td>
            <td>{{ check.track_state_after_stop ?? '—' }}</td>
            <td><StatusBadge :status="ok(check.matches.released)" /></td>
          </tr>
        </tbody>
      </table>
    </section>

    <section aria-labelledby="h-devs">
      <h4 id="h-devs" class="mb-1 text-sm font-semibold">Enumeration</h4>
      <p class="text-xs">Before permission: {{ videoLabels(check.devices_before_permission).join(', ') || 'no video inputs' }}</p>
      <p class="text-xs">After permission: {{ videoLabels(check.devices_after_permission).join(', ') || 'no video inputs' }}</p>
    </section>

    <details>
      <summary class="cursor-pointer font-medium text-muted hover:text-fg">Track capabilities and settings</summary>
      <pre class="mt-1 max-h-64 overflow-auto rounded-lg bg-low p-3 font-mono text-xs">{{ JSON.stringify({ capabilities: check.capabilities, settings: check.settings }, null, 2) }}</pre>
    </details>
    <p v-if="check.errors && Object.keys(check.errors).length" class="text-xs text-danger" role="alert">
      Errors: {{ JSON.stringify(check.errors) }}
    </p>
  </div>
</template>
