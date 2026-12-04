<script setup lang="ts">
import { computed } from 'vue'
import type { NetworkTestCheck, NetworkTestResult } from '../../api/types'
import Icon from '../../components/Icon.vue'
import StatusBadge from '../../components/StatusBadge.vue'

const props = defineProps<{ result: NetworkTestResult }>()

const UDP: Record<string, string> = {
  full: 'relayed both ways, to any port (the STUN server answered)',
  web_ports: 'relayed only to web ports (80/443): QUIC/HTTP-3 goes through the proxy, WebRTC gets no UDP',
  none: 'no datagram came back (UDP ASSOCIATE refused, or nothing relayed)',
  unsupported: 'not carried by this kind of network',
  untested: 'not tested to STUN/TURN ports — set a STUN server in Settings → Diagnostics',
}
const QUIC: Record<string, string> = { ok: 'relayed', failed: 'no reply', untested: 'not tested' }
const s = computed(() => props.result.summary)
const location = computed(() => {
  const v = s.value
  if (!v) return ''
  const country = v.country && v.country_code ? `${v.country} (${v.country_code})` : (v.country ?? v.country_code)
  return [v.city, v.region, country].filter(Boolean).join(', ')
})
const ms = (v: number | null | undefined): string => (v === null || v === undefined ? '—' : `${v < 10 ? v.toFixed(1) : Math.round(v)} ms`)

const KNOWN = new Set(['name', 'status', 'ms', 'message', 'code', 'hint', 'udp_associate_set', 'asn', 'as_org', 'hosting'])
function extra(c: NetworkTestCheck): string {
  return Object.entries(c)
    .filter(([k, v]) => !KNOWN.has(k) && v !== null && v !== undefined)
    .map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`)
    .join(' · ')
}
</script>

<template>
  <div class="space-y-3">
    <div v-if="s" role="status">
      <p class="flex flex-wrap items-center gap-2">
        <span class="chip-status" :data-tone="s.valid ? 'ok' : 'danger'">{{ s.valid ? 'The network works' : 'The network does not work' }}</span>
        <span v-if="!s.valid && s.failed.length" class="text-xs text-muted">— failed: {{ s.failed.join(', ') }}</span>
      </p>
      <dl class="mt-3 grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1">
        <dt class="text-muted">Exit IP</dt>
        <dd class="font-mono">{{ s.ip ?? '—' }}</dd>
        <dt class="text-muted">Location</dt>
        <dd>{{ location || '—' }}<span v-if="s.geo_source" class="text-xs text-muted"> · {{ s.geo_source }}</span></dd>
        <dt class="text-muted">Timezone</dt>
        <dd class="font-mono">{{ s.timezone ?? '—' }}</dd>
        <template v-if="s.asn || s.as_org || s.org">
          <dt class="text-muted">Network (AS)</dt>
          <dd>
            {{ s.asn || s.as_org ? [s.asn ? `AS${s.asn}` : '', s.as_org ?? ''].filter(Boolean).join(' ') : s.org }}
            <span v-if="s.hosting" class="chip">hosting / data centre</span>
          </dd>
        </template>
        <dt class="text-muted">UDP</dt>
        <dd>{{ s.udp ? UDP[s.udp] : '—' }}<span v-if="s.udp_ip" class="font-mono text-xs"> · seen as {{ s.udp_ip }}</span><span v-if="s.quic"> · QUIC to 443: {{ QUIC[s.quic] }}</span></dd>
        <dt class="text-muted">Ping to the proxy</dt>
        <dd class="tabular-nums">{{ ms(s.ping_ms) }}</dd>
        <template v-if="s.ping_target">
          <dt class="text-muted">Ping {{ s.ping_target }}</dt>
          <dd class="tabular-nums">
            direct {{ ms(s.ping_direct_ms) }} · through the network {{ ms(s.ping_via_proxy_ms) }}
            <span v-if="s.exit_to_target_ms !== null && s.exit_to_target_ms !== undefined"> · exit → server ≈ {{ ms(s.exit_to_target_ms) }}</span>
          </dd>
        </template>
      </dl>
      <ul v-if="s.warnings.length" class="note note-warn mt-3 space-y-1">
        <li v-for="w in s.warnings" :key="w" class="flex gap-1.5"><Icon name="alert-triangle" :size="14" class="mt-0.5 text-warn-icon" />{{ w }}</li>
      </ul>
      <ul v-if="s.info?.length" class="mt-2 list-disc pl-5 text-muted" aria-label="Information">
        <li v-for="w in s.info" :key="w">{{ w }}</li>
      </ul>
    </div>
    <details :open="!s">
      <summary class="cursor-pointer font-medium text-muted hover:text-fg">Checks <StatusBadge :status="result.status" /></summary>
      <table class="tbl tbl-dense mt-1">
        <thead><tr><th>Check</th><th>Status</th><th>Time</th><th>Message</th></tr></thead>
        <tbody>
          <tr v-for="(c, i) in result.checks" :key="i">
            <td class="font-mono text-xs">{{ c.name }}</td>
            <td><StatusBadge :status="c.status" /></td>
            <td class="tabular-nums">{{ c.ms !== undefined ? `${c.ms} ms` : '' }}</td>
            <td>
              {{ c.message }}
              <span v-if="c.code" class="font-mono text-xs text-muted"> [{{ c.code }}]</span>
              <span v-if="c.hint" class="block text-xs text-muted">Hint: {{ c.hint }}</span>
              <span v-if="extra(c)" class="block font-mono text-xs text-muted">{{ extra(c) }}</span>
            </td>
          </tr>
        </tbody>
      </table>
    </details>
  </div>
</template>
