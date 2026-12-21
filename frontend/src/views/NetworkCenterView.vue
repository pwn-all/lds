<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api/client'
import type { Network, NetworkStatus } from '../api/types'
import EmptyState from '../components/EmptyState.vue'
import Icon from '../components/Icon.vue'
import PageHeader from '../components/PageHeader.vue'
import Section from '../components/Section.vue'
import SplitButton from '../components/SplitButton.vue'
import StatusBadge from '../components/StatusBadge.vue'
import TruncText from '../components/TruncText.vue'
import type { MenuItem } from '../components/menu'
import { useCatalog } from '../stores/catalog'
import { useProfiles } from '../stores/profiles'
import { useUi } from '../stores/ui'
import { fmtAgo } from '../util'
import NetworkForm from './networks/NetworkForm.vue'
import NetworkImportDialog from './networks/NetworkImportDialog.vue'
import NetworkTunnels from './networks/NetworkTunnels.vue'
import NetworkTestPanel from './networks/NetworkTestPanel.vue'
import ProxyImportDialog from './networks/ProxyImportDialog.vue'

const catalog = useCatalog()
const profiles = useProfiles()
const ui = useUi()
const selectedId = ref<string | null>(null)
const editing = ref<Network | 'new' | null>(null)
const status = ref<NetworkStatus | null>(null)
const importing = ref(false)
const importingProxies = ref(false)
const hostExit = ref(false) // this machine's own exit (profiles without a network) in the side panel
// the other ways to add networks, behind the caret of "New network" (design/SPEC.md §6.9)
const addItems: MenuItem[] = [
  { label: 'Import proxies…', icon: 'upload', action: () => (importingProxies.value = true) },
  { label: 'Import .conf / .ovpn / ssh config…', icon: 'file-up', action: () => (importing.value = true) },
]
const selected = computed(() => (selectedId.value ? catalog.networkById.get(selectedId.value) : undefined))
watch(selectedId, (id) => {
  if (id) hostExit.value = false
})

function exitLabel(n: Network): string {
  const s = n.last_test?.summary
  if (!s?.valid) return ''
  const where = [s.country_code, s.city].filter(Boolean).join(' ')
  const as = s.asn ? `AS${s.asn}${s.hosting ? ' (hosting)' : ''}` : ''
  return [where, s.timezone, as, s.ping_ms !== null ? `${Math.round(s.ping_ms)} ms` : ''].filter(Boolean).join(' · ')
}
const udpLabel = (n: Network): string =>
  n.compatibility.udp === true ? 'TCP + UDP' : n.compatibility.udp === false ? 'TCP only' : 'TCP, UDP if supported'

async function loadStatus(): Promise<void> {
  const id = selectedId.value
  status.value = null
  if (!id) return
  try {
    const row = await api<NetworkStatus>(`networks/${encodeURIComponent(id)}/status`)
    if (id !== selectedId.value) return
    status.value = row
  } catch (e) {
    if (id !== selectedId.value) return
    ui.error(e, 'Network status')
  }
}
watch(selectedId, loadStatus)

async function remove(n: Network): Promise<void> {
  if (!(await ui.confirm({ title: `Delete network ${n.name}?`, message: 'Its stored secrets are deleted too.', confirmLabel: 'Delete', danger: true }))) return
  try {
    await api(`networks/${encodeURIComponent(n.id)}`, { method: 'DELETE' })
    if (selectedId.value === n.id) selectedId.value = null
    await catalog.loadNetworks()
  } catch (e) {
    ui.error(e, 'Network not deleted')
  }
}

function saved(n: Network): void {
  editing.value = null
  selectedId.value = n.id
}

onMounted(() => {
  catalog.loadNetworks().catch((e: unknown) => ui.error(e, 'Could not load networks'))
  if (!profiles.items.length) profiles.load().catch(() => undefined)
})
</script>

<template>
  <div class="page flex flex-col gap-4">
    <PageHeader title="Network Center" subtitle="Proxies, SSH tunnels and VPNs that profiles route their traffic through">
      <button class="btn" @click="selectedId = null; hostExit = true">This machine's exit…</button>
      <SplitButton label="New network" menu-label="More ways to add networks" :items="addItems" @click="editing = 'new'" />
    </PageHeader>

    <!-- the detail panel is a right column at >= 1280 px and stacks below the table otherwise (never a sheet) -->
    <div class="flex flex-col gap-4 xl:flex-row xl:items-start">
      <div class="card min-w-0 flex-1 overflow-x-auto">
        <table class="tbl" aria-label="Networks">
          <thead>
            <tr><th>Name</th><th>Kind</th><th>Carries</th><th>Exit</th><th>Last test</th><th>Actions</th></tr>
          </thead>
          <tbody>
            <tr v-for="n in catalog.networks" :key="n.id" class="cursor-default" :class="{ 'bg-accent-soft': n.id === selectedId }" @click="selectedId = n.id">
              <td class="font-medium">
                <button class="text-left hover:underline" :aria-pressed="n.id === selectedId" @click.stop="selectedId = n.id">{{ n.name }}</button>
              </td>
              <td><span class="chip font-mono uppercase">{{ n.kind }}</span></td>
              <td>{{ udpLabel(n) }}</td>
              <td>
                <span v-if="exitLabel(n)" class="inline-flex items-center gap-1.5 text-xs"><Icon name="check" :size="14" class="text-ok" />{{ exitLabel(n) }}</span>
                <span v-else class="text-muted">—</span>
              </td>
              <td class="whitespace-nowrap">
                <template v-if="n.last_test"><StatusBadge :status="n.last_test.status" /> <span class="text-xs text-muted">{{ fmtAgo(n.last_test_at) }}</span></template>
                <span v-else class="text-muted">never</span>
              </td>
              <td class="whitespace-nowrap">
                <button class="btn btn-text btn-sm" :aria-label="`Test ${n.name}`" @click.stop="selectedId = n.id">Test</button>
                <button class="btn btn-text btn-sm" :aria-label="`Edit ${n.name}`" @click.stop="editing = n">Edit</button>
                <button class="btn btn-text btn-sm danger" :aria-label="`Delete ${n.name}`" @click.stop="remove(n)">Delete</button>
              </td>
            </tr>
            <tr v-if="!catalog.networks.length">
              <td colspan="6"><EmptyState icon="globe" title="No networks yet." text="Profiles without one use the host network." /></td>
            </tr>
          </tbody>
        </table>
      </div>

      <aside v-if="selected" class="card w-full shrink-0 space-y-6 p-4 xl:w-[420px]" :aria-label="`Network ${selected.name}`">
        <div class="flex items-start gap-1 border-b border-line pb-3">
          <div class="mr-auto min-w-0">
            <h2 class="text-base font-semibold">{{ selected.name }}</h2>
            <p class="flex min-w-0 items-center gap-1 text-xs text-muted">{{ selected.kind }} · <TruncText :text="selected.id" mode="middle" mono copy /></p>
          </div>
          <button class="btn btn-text btn-sm" @click="editing = selected">Edit</button>
          <button class="btn btn-icon" aria-label="Close details" data-tip="Close details" data-tip-end @click="selectedId = null"><Icon name="x" /></button>
        </div>

        <Section hid="h-compat" title="Compatibility" :level="3">
          <ul class="space-y-1.5">
            <li>Browser proxy mode (process isolation): <span class="chip">{{ selected.compatibility.browser_proxy_mode ? 'yes' : 'no' }}</span></li>
            <li>Full-stack mode (OS isolation): <span class="chip">{{ selected.compatibility.full_stack_mode }}</span></li>
            <li>{{ udpLabel(selected) }}{{ typeof selected.compatibility.udp === 'string' ? ` — ${selected.compatibility.udp}` : '' }}</li>
            <li v-if="selected.compatibility.notes" class="font-medium">{{ selected.compatibility.notes }}</li>
            <li v-for="w in selected.compatibility.warnings" :key="w">
              <span class="chip-caveat h-auto min-h-[22px] py-0.5 whitespace-normal"><Icon name="alert-triangle" :size="14" />{{ w }}</span>
            </li>
            <li v-if="selected.compatibility.requires_os_isolation">
              <span class="chip-caveat"><Icon name="alert-triangle" :size="14" />Requires OS isolation (Linux network namespace)</span>
            </li>
          </ul>
          <p v-if="selected.notes" class="mt-2 whitespace-pre-line text-muted">{{ selected.notes }}</p>
        </Section>

        <NetworkTunnels v-if="status" :status="status" @refresh="loadStatus" />
        <NetworkTestPanel :network="selected" />
      </aside>
      <aside v-else-if="hostExit" class="card w-full shrink-0 space-y-6 p-4 xl:w-[420px]" aria-label="This machine's exit">
        <div class="flex items-start gap-1 border-b border-line pb-3">
          <div class="mr-auto">
            <h2 class="text-base font-semibold">This machine's exit</h2>
            <p class="text-xs text-muted">Direct, without a network: what profiles on the host network use</p>
          </div>
          <button class="btn btn-icon" aria-label="Close details" data-tip="Close details" data-tip-end @click="hostExit = false"><Icon name="x" /></button>
        </div>
        <NetworkTestPanel />
      </aside>
    </div>

    <NetworkImportDialog v-if="importing" @close="importing = false" />
    <ProxyImportDialog v-if="importingProxies" @close="importingProxies = false" />
    <NetworkForm v-if="editing" :network="editing === 'new' ? undefined : editing" @close="editing = null" @saved="saved" />
  </div>
</template>
