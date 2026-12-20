<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../../api/client'
import type { Network, NetworkCheckEntry, NetworkTestResult } from '../../api/types'
import EmptyState from '../../components/EmptyState.vue'
import Field from '../../components/Field.vue'
import InfoTip from '../../components/InfoTip.vue'
import Section from '../../components/Section.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import { useCatalog } from '../../stores/catalog'
import { useUi } from '../../stores/ui'
import { fmtAgo } from '../../util'
import NetworkCheckResult from './NetworkCheckResult.vue'

// A saved network, or none: this machine's own exit (what profiles without a network use, checked directly).
const props = defineProps<{ network?: Network }>()
const ui = useUi()
const catalog = useCatalog()
const base = computed(() => (props.network ? `networks/${encodeURIComponent(props.network.id)}` : 'networks/host-exit'))
const form = ref({ tcp_target: '', udp_dns_server: '', dns_name: '', ip_echo_url: '' })
const result = ref<NetworkTestResult | null>(props.network?.last_test ?? null)
const history = ref<NetworkCheckEntry[]>([])
const shown = ref<string | null>(null) // a history entry on screen; null: the last check
const busy = ref(false)
const TRIGGER: Record<NetworkCheckEntry['trigger'], string> = { manual: 'test', save: 'on save', start: 'on start (reduced)' }

// what the closed History section shows of itself
const lastCheck = computed(() => {
  const e = history.value[0]
  return e ? `last: ${TRIGGER[e.trigger]} · ${fmtAgo(e.created_at)}` : ''
})
const view = computed(() => (shown.value ? history.value.find((e) => e.id === shown.value)?.report : null) ?? result.value)

async function loadHistory(): Promise<void> {
  const asked = props.network?.id ?? null
  try {
    const rows = await api<NetworkCheckEntry[]>(`${base.value}/checks`)
    if ((props.network?.id ?? null) !== asked) return
    history.value = rows
    if (!props.network) result.value = history.value[0]?.report ?? null
  } catch (e) {
    if ((props.network?.id ?? null) !== asked) return
    ui.error(e, 'Check history')
  }
}
watch(
  () => props.network?.id,
  () => {
    result.value = props.network?.last_test ?? null
    history.value = []
    shown.value = null
    void loadHistory()
  },
)
onMounted(loadHistory)

async function run(trustHostKey?: string): Promise<void> {
  const asked = props.network?.id ?? null
  busy.value = true
  try {
    const body = Object.fromEntries(Object.entries(form.value).filter(([, v]) => v.trim()).map(([k, v]) => [k, v.trim()]))
    const report = await api<NetworkTestResult>(`${base.value}/test`, {
      method: 'POST',
      body: trustHostKey ? { ...body, trust_host_key: trustHostKey } : body,
    })
    if ((props.network?.id ?? null) !== asked) return
    result.value = report
    shown.value = null
    if (props.network) await catalog.loadNetworks()
    await loadHistory()
  } catch (e) {
    if ((props.network?.id ?? null) !== asked) return
    ui.error(e, 'Network test failed to run')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Section hid="h-test" title="Test" :level="3">
    <template #help>
      <InfoTip label="Network test">
        <p>
          IP check, location (GeoIP database), AS, ping and STUN come from <RouterLink to="/settings" class="link underline">Settings → Diagnostics</RouterLink>.
          Independent checks run side by side.
          <template v-if="!network">
            This machine's exit is checked directly: profiles without a network take its timezone (timezone source "network").
          </template>
        </p>
      </InfoTip>
    </template>
    <form class="space-y-3" @submit.prevent="run()">
      <details>
        <summary class="cursor-pointer font-medium text-muted hover:text-fg">Advanced</summary>
        <div class="mt-2 grid gap-3 sm:grid-cols-2">
          <Field label="TCP target (host:port)" hint="CONNECT through the network"><input v-model="form.tcp_target" class="input font-mono" placeholder="example.com:443" /></Field>
          <Field v-if="network" label="UDP DNS server (ip:port)" hint="SOCKS5 UDP check with DNS instead of STUN"><input v-model="form.udp_dns_server" class="input font-mono" placeholder="1.1.1.1:53" /></Field>
          <Field v-if="network" label="DNS name"><input v-model="form.dns_name" class="input font-mono" placeholder="example.com" /></Field>
          <Field label="IP check URL" hint="Overrides the one from Settings for this test"><input v-model="form.ip_echo_url" class="input font-mono" placeholder="https://…" /></Field>
        </div>
      </details>
      <button class="btn btn-tonal" :disabled="busy">{{ busy ? 'Testing…' : 'Run test' }}</button>
    </form>

    <div v-if="result?.ssh_host_key" class="note note-warn mt-3" role="alert">
      <p class="font-medium">Unknown SSH host key</p>
      <p class="mt-1">Fingerprint: <code class="font-mono">{{ result.ssh_host_key.fingerprint }}</code></p>
      <p class="mt-1 text-xs">Compare it with the server's real fingerprint (ssh-keygen -lf on the server) before trusting it.</p>
      <button class="btn mt-2" :disabled="busy" @click="run(result.ssh_host_key.known_hosts_line)">Trust this key and re-test</button>
    </div>

    <p v-if="shown" class="mt-3 text-xs" role="status">
      Showing an earlier check. <button class="link underline" @click="shown = null">Back to the last check</button>
    </p>
    <NetworkCheckResult v-if="view" :result="view" class="mt-3" />
    <EmptyState v-else title="Not tested yet." class="mt-3 py-4 text-muted" />
  </Section>

  <Section v-if="history.length" hid="h-net-history" :title="`History (${history.length})`" :level="3" collapsible :default-open="false" :summary="lastCheck">
    <template #help>
      <InfoTip label="Checks on start">Checks on start are reduced (IP check and local databases only) and never replace the stored full check.</InfoTip>
    </template>
    <ul class="space-y-0.5" aria-label="Check history">
      <li v-for="e in history" :key="e.id">
        <button
          class="flex w-full flex-wrap items-center gap-x-2 rounded-lg px-2 py-1 text-left hover:bg-raised"
          :class="{ 'bg-accent-soft': shown === e.id }"
          :aria-pressed="shown === e.id"
          @click="shown = shown === e.id ? null : e.id"
        >
          <StatusBadge :status="e.status" />
          <span>{{ TRIGGER[e.trigger] }} · {{ fmtAgo(e.created_at) }}</span>
          <span class="font-mono text-xs text-muted">{{ [e.report.summary?.ip, e.report.summary?.timezone].filter(Boolean).join(' · ') }}</span>
        </button>
      </li>
    </ul>
  </Section>
</template>
