<script setup lang="ts">
import { computed } from 'vue'
import type { BrowserDiagnostics } from '../../api/types'
import AccuracyBadge from '../../components/AccuracyBadge.vue'
import AccuracyHelp from '../../components/AccuracyHelp.vue'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import Section from '../../components/Section.vue'
import StatusBadge from '../../components/StatusBadge.vue'

const props = defineProps<{ report: BrowserDiagnostics }>()
const a = computed(() => props.report.analysis)
const show = (v: unknown): string => (v === null || v === undefined ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v))
const CONSISTENCY: Record<string, string> = {
  ua_header_matches_navigator: 'User-Agent header = navigator.userAgent',
  accept_language_primary: 'Accept-Language primary = navigator.languages[0]',
  uach_mobile_matches_ua: 'userAgentData.mobile agrees with the UA string',
}
const NETWORK: Record<string, string> = {
  egress_ip: 'IP sites see (vs the network exit)',
  egress_ipv6: 'IPv6 sites see',
  dns: 'DNS resolvers (beacon)',
  timezone_vs_egress: 'Timezone vs the exit location',
  webrtc_srflx: 'WebRTC srflx (STUN) vs the exit',
  tcp_syn: 'TCP SYN LDS sets (p0f)',
}
const SOURCE: Record<string, string> = {
  candidate: 'candidate',
  raddr: 'related address (raddr)',
  ice_error: 'ICE error (server)',
  ice_error_local: 'ICE error (local address)',
}
</script>

<template>
  <div class="space-y-6">
    <div v-if="a.mismatches.length || a.network_mismatches?.length" class="space-y-2">
      <p v-if="a.mismatches.length" class="note note-warn flex items-start gap-1.5" role="status">
        <Icon name="alert-triangle" :size="16" class="mt-0.5 shrink-0 text-warn-icon" />
        <span>{{ a.mismatches.length }} configured value(s) differ from what the page observed: {{ a.mismatches.join(', ') }}</span>
      </p>
      <p v-if="a.network_mismatches?.length" class="note note-warn flex items-start gap-1.5" role="status">
        <Icon name="alert-triangle" :size="16" class="mt-0.5 shrink-0 text-warn-icon" />
        <span>What sites see of the network differs from the profile's exit: {{ a.network_mismatches.map((k) => NETWORK[k] ?? k).join(', ') }}</span>
      </p>
    </div>

    <Section v-if="a.realism" hid="h-realism" :title="`Like a real ${a.realism.os ?? 'device'}?`" :level="3" class="rounded-xl bg-low p-4">
      <template #help>
        <InfoTip label="Realism">
          Rendering, codecs and audio processing come from this machine and browser build. LDS restricts WebGL capabilities and sets the audio output
          format when the profile configures them; with the LDS Chromium build it can also report other GPU strings (GPU identity) and add the
          profile's static noise.
        </InfoTip>
      </template>
      <template #badges><StatusBadge :status="a.realism.notes.length ? 'warning' : 'ok'" /></template>
      <ul v-if="a.realism.notes.length" class="list-disc space-y-1 pl-5">
        <li v-for="n in a.realism.notes" :key="n.code">{{ n.message }}</li>
      </ul>
      <p v-else>Nothing a real device would not show (WebGL, codecs, audio).</p>
    </Section>

    <Section hid="h-checks" title="Environment checks" :level="3">
      <template #help><AccuracyHelp /></template>
      <div class="overflow-x-auto">
        <table class="tbl tbl-dense">
          <thead>
            <tr><th>Parameter</th><th>Expected (profile)</th><th>Observed (page)</th><th>Result</th><th>Mechanism</th><th>Accuracy</th></tr>
          </thead>
          <tbody>
            <tr v-for="(c, name) in a.checks" :key="name">
              <td class="font-mono text-xs">{{ name }}</td>
              <td class="max-w-80 font-mono text-xs break-all">{{ show(c.expected) }}</td>
              <td class="max-w-80 font-mono text-xs break-all">{{ show(c.observed) }}</td>
              <td>
                <StatusBadge :status="c.result" />
                <span v-if="c.stable_within_page === false" class="chip-caveat mt-1 flex w-fit">changed within the page</span>
                <span v-else-if="c.note" class="block min-w-40 text-xs text-muted">{{ c.note }}</span>
              </td>
              <td><StatusBadge v-if="c.mechanism" :status="c.mechanism" /></td>
              <td><AccuracyBadge :accuracy="c.accuracy" /></td>
            </tr>
          </tbody>
        </table>
      </div>
    </Section>

    <Section v-if="a.network" hid="h-network" title="Network (what sites see)" :level="3">
      <template #help>
        <InfoTip label="Network">The page requests the endpoints of Settings → Diagnostics through the profile's network, as a site's script would.</InfoTip>
      </template>
      <div class="overflow-x-auto">
        <table class="tbl tbl-dense">
          <thead>
            <tr><th>Check</th><th>Expected</th><th>Observed (page)</th><th>Result</th><th>Mechanism</th></tr>
          </thead>
          <tbody>
            <tr v-for="(c, name) in a.network" :key="name">
              <td>{{ NETWORK[name] ?? name }}<span v-if="c.name" class="block font-mono text-xs text-muted">{{ c.name }}</span></td>
              <td class="max-w-80 font-mono text-xs break-all">{{ show(c.expected) }}</td>
              <td class="max-w-80 font-mono text-xs break-all">{{ show(c.observed) }}</td>
              <td>
                <StatusBadge :status="c.result" />
                <span v-if="c.note" class="block min-w-40 text-xs text-muted">{{ c.note }}</span>
              </td>
              <td><StatusBadge v-if="c.mechanism" :status="c.mechanism" /></td>
            </tr>
          </tbody>
        </table>
      </div>
    </Section>

    <div class="grid gap-6 md:grid-cols-2">
      <div>
        <Section hid="h-consistency" title="Consistency" :level="3">
          <ul class="space-y-1.5">
            <li v-for="(ok, k) in a.consistency" :key="k" class="flex items-center gap-2">
              <StatusBadge :status="ok ? 'ok' : 'failed'" />
              {{ CONSISTENCY[k] ?? k }}
            </li>
          </ul>
        </Section>
        <Section hid="h-storage" title="Storage" :level="3">
          <p class="flex items-center gap-2">
            <StatusBadge :status="a.storage_persisted ? 'ok' : 'skipped'" />
            {{ a.storage_persisted ? 'localStorage from a previous run was found (data persists)' : 'No value from a previous run (first run, or storage did not persist)' }}
          </p>
        </Section>
      </div>

      <Section hid="h-webrtc" title="WebRTC" :level="3">
        <p v-if="a.checks.webrtc_off" class="flex items-center gap-2">
          <StatusBadge :status="a.checks.webrtc_off.result" />
          WebRTC off: the page {{ a.checks.webrtc_off.observed === 'undefined' ? 'has no' : 'still has' }} RTCPeerConnection (see webrtc_off above)
        </p>
        <p v-else>{{ a.webrtc.candidates }} ICE candidate(s), {{ a.webrtc.udp_candidates }} over UDP</p>
        <table v-if="a.webrtc.exposed_addresses.length" class="tbl tbl-dense mt-2">
          <thead><tr><th>Exposed address</th><th>Candidate type</th><th>Seen in</th><th>Scope</th></tr></thead>
          <tbody>
            <tr v-for="x in a.webrtc.exposed_addresses" :key="x.address + x.type + (x.source ?? '')">
              <td class="font-mono text-xs">{{ x.address }}<span v-if="x.exit" class="block text-xs text-muted">the exit (sites see it anyway)</span></td>
              <td>{{ x.type }}</td>
              <td>{{ SOURCE[x.source ?? 'candidate'] ?? x.source }}</td>
              <td><StatusBadge :status="x.private ? 'private' : 'public'" /></td>
            </tr>
          </tbody>
        </table>
        <p v-else class="text-muted">No IP addresses exposed (mDNS names or no candidates).</p>
      </Section>
    </div>

    <details class="group rounded-xl border border-line">
      <summary class="flex cursor-pointer list-none items-center gap-2 rounded-xl px-4 py-2.5 font-medium [&::-webkit-details-marker]:hidden">
        <Icon name="chevron-right" class="transition-transform group-open:rotate-90" />Raw report (JSON)
      </summary>
      <pre class="max-h-96 overflow-auto border-t border-line p-4 font-mono text-xs">{{ JSON.stringify(report.raw, null, 2) }}</pre>
    </details>
  </div>
</template>
