<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { api, ApiError } from '../../api/client'
import type { LabSession } from '../../api/types'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import PageHeader from '../../components/PageHeader.vue'
import Section from '../../components/Section.vue'
import TruncText from '../../components/TruncText.vue'
import { vRoving } from '../../components/roving'
import ProgressBar from '../../components/ProgressBar.vue'
import AccuracyBadge from '../../components/AccuracyBadge.vue'
import AccuracyHelp from '../../components/AccuracyHelp.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import type { Json, ReportRow } from '../../../../capture/src/core/types'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'
import { fmtTime } from '../../util'
import CalibrateDialog from './CalibrateDialog.vue'
import LabPrivacyNote from './LabPrivacyNote.vue'
import { full, onLabChange, show } from './lab'
import { sessionPost, useSessionJobs } from './sessionJobs'
import Screencast from '../live/Screencast.vue'

const props = defineProps<{ id: string }>()
const lab = useDeviceLab()
const ui = useUi()
const s = shallowRef<LabSession | null>(null)
const result = ref('')
const adapter = ref('')
const calibrating = ref(false)
const missing = ref(false) // 404: deleted, or a stale link

async function load(): Promise<void> {
  const asked = props.id
  try {
    const row = await api<LabSession>(`device-lab/sessions/${encodeURIComponent(asked)}`)
    if (asked !== props.id) return
    s.value = row
    missing.value = false
  } catch (e) {
    if (asked !== props.id) return
    if (!(e instanceof ApiError && e.status === 404)) return ui.error(e, 'Could not load the session')
    s.value = null
    missing.value = true
  }
}
watch(() => props.id, () => {
  s.value = null
  missing.value = false
  void load()
}, { immediate: true })
onLabChange(['session'], () => void load())
const { active, track } = useSessionJobs(() => void load())
// The requested value only where LDS asked the browser for it; UNSUPPORTED/NOT_REQUESTED rows and INFO rows without a
// mechanism were not applied. An INFO row with one (profile noise) was applied, but a page cannot verify it.
const REQUESTED = new Set(['APPLIED', 'MISMATCH', 'WITHIN_TOLERANCE', 'OUT_OF_TOLERANCE'])
const unverifiable = (r: ReportRow) => r.result === 'INFO' && !!r.mechanism
const requested = (r: ReportRow) => REQUESTED.has(r.result) || unverifiable(r)
const mine = computed(() => active.value.filter((a) => a.session === props.id))

const allRows = computed(() => s.value?.validation_report.rows ?? [])
const rows = computed(() => allRows.value.filter((r) => (!result.value || r.result === result.value) && (!adapter.value || r.adapter === adapter.value)))
const adapters = computed(() => [...new Set(allRows.value.map((r) => r.adapter))])
const counts = computed(() => {
  const given = s.value?.validation_report.summary
  if (given) return Object.entries(given).filter(([, n]) => n)
  const m = new Map<string, number>()
  for (const r of allRows.value) m.set(r.result, (m.get(r.result) ?? 0) + 1)
  return [...m]
})
const cal = computed(() => s.value?.benchmark_results.calibration ?? null)
const webkit = computed(() => s.value?.runtime_version.engine === 'webkit')
// a running WebKit session's page, for a person (live view; a touch device's mouse is a finger) and an agent (the API)
const liveWebkit = computed(() => webkit.value && s.value?.status === 'running')
const touchDevice = computed(() => s.value?.profile_doc.resolved?.env?.touch === true)
const slowdown = computed(() => {
  const o = allRows.value.find((r) => r.parameter === 'cpu_throttling_rate')?.observed
  return o && typeof o === 'object' && !Array.isArray(o) ? o.slowdown : undefined
})
const env = computed(() => s.value?.profile_doc.resolved?.env ?? null) // what the session was started with
const profileName = computed(() => s.value?.profile_doc.profile?.name ?? 'configuration profile')
const pct = (n: number) => `${Math.round(n * 100)} %`
const num = (v: Json | undefined, digits = 2) => (typeof v === 'number' ? v.toFixed(digits) : '—')
/** "name: measured / target ms (error)" per benchmark of a calibration iteration. */
function perBench(it: Record<string, Json>): string[] {
  const b = it.benchmarks
  if (!b || typeof b !== 'object' || Array.isArray(b)) return []
  return Object.entries(b).map(([n, v]) => {
    const o = (v && typeof v === 'object' && !Array.isArray(v) ? v : {}) as Record<string, Json>
    return `${n}: ${num(o.measured)} / ${num(o.target)} ms (${typeof o.error === 'number' ? pct(o.error) : '—'})`
  })
}

function calibrate(body: { target_snapshot_id: string | null; save_to_profile: boolean }): void {
  calibrating.value = false
  void track('Calibration', props.id, () => sessionPost(props.id, 'calibrate', body))
}
</script>

<template>
  <div v-if="s" class="space-y-4">
    <PageHeader
      sticky
      :back="{ label: 'All sessions', to: { name: 'lab-sessions' } }"
      :title="`Session report — ${profileName}`"
      :subtitle="`Started ${fmtTime(s.start_time ?? s.created_at)}${s.end_time ? `, ended ${fmtTime(s.end_time)}` : ''}`"
    >
      <template #meta><StatusBadge :status="s.status" :reason="s.status_reason" /></template>
      <RouterLink v-if="s.status === 'running' && s.browser_profile_id" class="btn btn-text" :to="{ name: 'live', params: { id: s.browser_profile_id } }"><Icon name="eye" />Open the browser profile</RouterLink>
      <!-- state-driven: a running session's actions only; a stopped one has none (no row of dead buttons) -->
      <template v-if="s.status === 'running'">
        <span v-if="webkit" class="hint mt-0">A WebKit session is verified at its start</span>
        <button class="btn btn-tonal" :disabled="webkit" @click="track('Verification', s.id, () => sessionPost(s!.id, 'verify'))">Verify</button>
        <button class="btn" :disabled="webkit" @click="calibrating = true">Calibrate…</button>
      </template>
      <button v-if="s.status === 'running' || s.status === 'starting'" class="btn btn-danger" @click="track('Stop', s.id, () => sessionPost(s!.id, 'stop'))"><Icon name="square" />Stop</button>
    </PageHeader>
    <p v-if="s.status_reason" class="note text-xs" :class="s.status === 'failed' ? 'note-danger' : 'note-warn'">{{ s.status_reason }}</p>

    <section v-if="mine.length" class="card space-y-2 p-4" aria-label="Running jobs">
      <div v-for="a in mine" :key="a.id" class="space-y-1">
        <p class="text-xs">{{ a.label }}: {{ a.job?.message ?? a.job?.status ?? 'waiting for the server…' }}</p>
        <ProgressBar :value="a.job?.progress ?? 0" :label="`${a.label} progress`" />
      </div>
    </section>

    <Section v-if="liveWebkit" hid="h-live" title="Live view (WebKit engine)" card>
      <template #help>
        <InfoTip label="Live view">
          <p>
            The session's page in its window on the WebKit engine, with the device's viewport.
            {{ touchDevice ? 'A touch device: the mouse button is a finger (tap, drag).' : 'Mouse and keyboard as on the device.' }}
            Click the page to type; Ctrl+] releases the keyboard. An agent drives it with
            <code>POST /api/v1/device-lab/sessions/{{ s.id }}/input</code>, <code>/evaluate</code> and
            <code>GET …/screenshot</code>.
          </p>
        </InfoTip>
      </template>
      <div class="flex h-[70vh]">
        <Screencast :key="s.id" :path="`device-lab/sessions/${encodeURIComponent(s.id)}/screencast`" :target-id="null" :touch="touchDevice" />
      </div>
    </Section>

    <Section hid="h-run" title="Session" card>
      <dl class="grid grid-cols-1 gap-x-4 gap-y-1 break-words sm:grid-cols-[max-content_minmax(0,1fr)]">
        <dt class="text-xs text-muted">Configuration profile</dt>
        <dd>
          <RouterLink v-if="s.profile_id && lab.profiles.some((p) => p.id === s!.profile_id)" class="link" :to="{ name: 'lab-profile', params: { id: s.profile_id } }">{{ profileName }}</RouterLink>
          <template v-else>{{ profileName }} (deleted)</template>
          — version {{ s.profile_version }} as frozen at start
        </dd>
        <dt class="text-xs text-muted">Browser profile</dt>
        <dd>{{ s.browser_profile_id ?? '—' }} ({{ s.keep_browser_profile ? 'kept after stop' : 'deleted after stop' }})</dd>
        <dt class="text-xs text-muted">Base browser profile</dt><dd>{{ s.base_profile_id ?? 'none' }}</dd>
        <template v-for="(v, k) in s.runtime_version" :key="k">
          <dt class="text-xs text-muted">Runtime {{ k }}</dt>
          <dd class="min-w-0"><TruncText :text="show(v, 300)" :full="full(v)" mono copy class="text-xs" /></dd>
        </template>
      </dl>
    </Section>

    <Section hid="h-report" title="Expected vs requested vs observed" card>
      <template #help>
        <InfoTip label="Expected vs requested vs observed">
          <dl>
            <dt>Device value:</dt> <dd>what the snapshot recorded.</dd>
            <dt>Requested:</dt> <dd>what LDS asked the browser to apply.</dd>
            <dt>Observed:</dt> <dd>what the page in this session reported.</dd>
            <dt>Applied</dt>
            <dd>
              only when the observed value equals the requested one, or, on the WebKit engine, when the
              engine's own value equals the device's (mechanism "Native (engine's own value)": LDS changed nothing; also the
              canvas, text, encoder, audio, Math and NaN rows, which LDS does not change yet: Unsupported when they differ).
            </dd>
            <dt>Accuracy</dt>
            <dd>
              of an applied row: bit-exact (the device's own value), class (as devices of its platform, architecture and
              GPU family), plausible (realistic, not the device's own).
            </dd>
            <dt>A value the device's own browser noised</dt>
            <dd>(Safari's fingerprinting protection, Brave's farbling) is Info and not compared.</dd>
            <dt>network.tls_fingerprint (WebKit):</dt>
            <dd>
              requested is what the TLS fingerprint echo saw from curl_cffi's model of the claimed
              Safari, observed what it saw from this session through the LDS TLS proxy; the device's own handshake is not captured.
            </dd>
            <dt>network.http3 (WebKit):</dt> <dd>the UDP path HTTP/3 takes to an origin that offers it, or why the network carries none.</dd>
            <dt>network.webrtc_ice (WebKit):</dt>
            <dd>
              the ICE candidates the engine gave a page (types, transports, the kind of host
              address, whether related addresses are hidden, the server-reflexive addresses) against the device's capture and,
              with a STUN server set (Settings → Diagnostics), against what that server sees through the session's network.
            </dd>
          </dl>
        </InfoTip>
        <AccuracyHelp />
      </template>
      <div class="mb-3 flex flex-wrap items-center gap-2">
        <button
          v-for="[k, n] in counts"
          :key="k"
          type="button"
          class="chip-filter"
          :class="{ on: result === k }"
          :aria-pressed="result === k"
          @click="result = result === k ? '' : k"
        >
          <Icon v-if="result === k" name="check" :size="14" /><StatusBadge :status="k" /> {{ n }}
        </button>
        <select v-model="adapter" class="input ml-auto w-40" aria-label="Filter by adapter">
          <option value="">All adapters</option>
          <option v-for="a in adapters" :key="a" :value="a">{{ a }}</option>
        </select>
      </div>
      <LabPrivacyNote :env="env" class="mb-3" />
      <!-- Result next to Parameter and the value columns capped, so a row's outcome needs no sideways scroll -->
      <div v-if="allRows.length" v-roving class="tbl-scroll -mx-4 -mb-4 rounded-b-xl">
        <table class="tbl tbl-dense">
          <thead>
            <tr><th>Adapter</th><th>Parameter</th><th>Result</th><th>Device value</th><th>Requested</th><th>Observed</th><th>Mechanism</th><th>Accuracy</th><th>Reason</th><th>Alternative</th></tr>
          </thead>
          <tbody>
            <!-- the value cells keep their title (devicelab_mock_smoke.py reads cells[4].title) next to TruncText -->
            <tr v-for="(r, n) in rows" :key="n">
              <td>{{ r.adapter }}</td>
              <td class="font-mono text-xs"><div class="max-w-52 min-w-32 [overflow-wrap:anywhere]">{{ r.parameter }}</div></td>
              <td><StatusBadge :status="r.result" /></td>
              <td :title="full(r.source).slice(0, 4000)">
                <div class="max-w-40"><TruncText :text="show(r.source, 120)" :full="full(r.source).slice(0, 4000)" mono class="text-xs" /></div>
              </td>
              <td :title="requested(r) ? full(r.requested).slice(0, 4000) : undefined">
                <div class="max-w-40">
                  <TruncText v-if="requested(r)" :text="show(r.requested, 120)" :full="full(r.requested).slice(0, 4000)" mono class="text-xs" />
                  <span v-else class="font-mono text-xs">— (not applied)</span>
                  <span v-if="unverifiable(r)" class="block text-xs text-muted">applied, not verifiable by a page</span>
                </div>
              </td>
              <td :title="full(r.observed).slice(0, 4000)">
                <div class="max-w-40"><TruncText :text="show(r.observed, 120)" :full="full(r.observed).slice(0, 4000)" mono class="text-xs" /></div>
              </td>
              <td><StatusBadge v-if="r.mechanism" :status="r.mechanism" /></td>
              <td><AccuracyBadge :accuracy="r.accuracy" /></td>
              <td><div class="max-w-60 text-xs"><TruncText v-if="r.reason" :text="r.reason" /></div></td>
              <td><div class="max-w-48 text-xs text-muted"><TruncText v-if="r.alternative" :text="r.alternative" /></div></td>
            </tr>
            <tr v-if="!rows.length"><td colspan="10" class="py-4 text-center text-muted">No rows match the filters.</td></tr>
          </tbody>
        </table>
      </div>
      <p v-else class="empty text-muted">Not verified yet{{ s.status === 'running' ? ': press Verify.' : '.' }}</p>
    </Section>

    <Section v-if="cal" hid="h-cal" title="CPU throttling calibration" card>
      <template #badges><StatusBadge :status="cal.status.toUpperCase()" /></template>
      <p>
        <template v-if="webkit">
          Rate {{ cal.rate.toFixed(2) }} <InfoTip label="WebKit throttling rate">The rate is a cgroup cpu.max quota of 1/rate of one CPU for the whole WebKit process tree (not
          DevTools' main-thread rate).</InfoTip><template v-if="typeof slowdown === 'number'">, measured slowdown ×{{ slowdown.toFixed(2) }}</template>;
        </template>
        <template v-else>Rate ×{{ cal.rate.toFixed(2) }},</template>
        median error {{ pct(cal.error) }} (tolerance {{ pct(cal.tolerance) }}) against
        {{ webkit && s.profile_doc.profile?.performance_settings.mode === 'manual' ? "this host's control set × cpu_rate" : lab.snapshotLabel(cal.target_snapshot_id) }};
        measured {{ fmtTime(cal.measured_at) }} on {{ cal.host }}.
        <template v-if="cal.status === 'unsupported'"><span class="note note-warn mt-2 block">The target is faster than this host: LDS cannot accelerate.</span></template>
      </p>
      <div class="-mx-4 -mb-4 mt-3 overflow-x-auto rounded-b-xl">
        <table class="tbl tbl-dense">
          <thead><tr><th class="text-right">#</th><th class="text-right">Rate</th><th class="text-right">Median error</th><th>Per benchmark (measured / target)</th></tr></thead>
          <tbody>
            <tr v-for="(it, n) in cal.iterations" :key="n">
              <td class="text-right">{{ n + 1 }}</td>
              <td class="text-right">×{{ num(it.rate) }}</td>
              <td class="text-right">{{ typeof it.error === 'number' ? pct(it.error) : '—' }}</td>
              <td class="text-xs">
                <span v-for="line in perBench(it)" :key="line" class="mr-3 inline-block font-mono">{{ line }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </Section>

    <details class="card">
      <summary class="cursor-pointer px-4 py-2 font-medium">Raw results (JSON)</summary>
      <pre class="max-h-96 overflow-auto border-t border-line p-4 font-mono text-xs">{{ JSON.stringify({ application_results: s.application_results, benchmark_results: s.benchmark_results, validation_report: s.validation_report }, null, 2) }}</pre>
    </details>
    <CalibrateDialog v-if="calibrating" @close="calibrating = false" @calibrate="calibrate" />
  </div>
  <p v-else-if="missing" class="text-muted">
    This session does not exist (deleted?). <RouterLink class="link" :to="{ name: 'lab-sessions' }">All sessions</RouterLink>
  </p>
  <p v-else class="text-muted">Loading…</p>
</template>
