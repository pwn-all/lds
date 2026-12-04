<script setup lang="ts">
import { onMounted, ref, shallowRef } from 'vue'
import { api } from '../../api/client'
import type { LabInboxItem, LabList, LabSnapshot, LanCaptureStatus } from '../../api/types'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import Section from '../../components/Section.vue'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'
import { fmtBytes, fmtTime } from '../../util'
import { onLabChange } from './lab'

const lab = useDeviceLab()
const ui = useUi()
const status = shallowRef<LanCaptureStatus | null>(null)
const inbox = shallowRef<LabInboxItem[]>([])
const form = ref({ bind: '', ttl_minutes: 15, max_submissions: 5 })
const target = ref<Record<string, string>>({}) // inbox id -> device id ('' = new device)
const busy = ref(false)

async function load(): Promise<void> {
  try {
    const [s, i] = await Promise.all([api<LanCaptureStatus>('device-lab/lan-capture'), api<LabList<LabInboxItem>>('device-lab/inbox')])
    status.value = s
    inbox.value = i.items
    if (!s.addresses.includes(form.value.bind)) form.value.bind = s.addresses[0] ?? ''
  } catch (e) {
    ui.error(e, 'Could not load the LAN capture state')
  }
}
onMounted(load)
onLabChange(['lan_capture', 'inbox', 'snapshot'], () => void load())

async function call(title: string, job: () => Promise<unknown>): Promise<void> {
  busy.value = true
  try {
    await job()
  } catch (e) {
    ui.error(e, title)
  } finally {
    busy.value = false
    await load()
  }
}

const start = () => call('LAN capture not started', () => api('device-lab/lan-capture', { method: 'POST', body: form.value }))
const stop = () => call('LAN capture not stopped', () => api('device-lab/lan-capture', { method: 'DELETE' }))

function save(item: LabInboxItem): Promise<void> {
  const deviceId = target.value[item.id]
  return call('Snapshot not saved', async () => {
    const s = await api<LabSnapshot>('device-lab/snapshots', { method: 'POST', body: deviceId ? { inbox_id: item.id, device_id: deviceId } : { inbox_id: item.id } })
    ui.toast({ kind: 'success', title: 'Snapshot saved', message: `Validation: ${s.validation_status}` })
    await lab.loadAll()
  })
}

async function remove(item: LabInboxItem): Promise<void> {
  if (!(await ui.confirm({ title: 'Delete this submission?', message: 'It is not saved as a snapshot.', confirmLabel: 'Delete', danger: true }))) return
  await call('Submission not deleted', () => api(`device-lab/inbox/${encodeURIComponent(item.id)}`, { method: 'DELETE' }))
}

async function copy(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    ui.toast({ kind: 'success', title: 'Copied' })
  } catch {
    ui.toast({ kind: 'error', title: 'The browser refused to copy; select the text instead' })
  }
}
</script>

<template>
  <Section hid="h-lan" title="LAN capture (phones and other devices on this network)" card>
    <template #help>
      <InfoTip label="LAN capture">
        A short-lived HTTPS listener on one private address of this host serves the capture page with a one-time link. It stops after
        its time limit or number of submissions; submissions wait in the inbox below until you save them to a device.
      </InfoTip>
    </template>
    <div class="space-y-4">
      <template v-if="status?.active">
        <!-- a_ui.py reads the first code (the URL) and dd.font-mono (the fingerprint): no other code here, nothing else in that dd -->
        <dl class="grid grid-cols-[max-content_minmax(0,1fr)] items-center gap-x-4 gap-y-1">
          <dt class="text-xs text-muted">Open on the device</dt>
          <dd class="flex items-center gap-2">
            <code class="font-mono break-all select-all">{{ status.url }}</code>
            <button class="btn btn-icon btn-sm" data-tip="Copy" @click="copy(status.url ?? '')"><Icon name="copy" /><span class="sr-only">Copy the link</span></button>
          </dd>
          <!-- the fingerprint's copy button sits in its dt: dd.font-mono holds the fingerprint only -->
          <dt class="flex items-center gap-1 text-xs text-muted">
            Certificate SHA-256
            <button class="btn btn-icon btn-sm" data-tip="Copy" @click="copy(status.cert_sha256 ?? '')"><Icon name="copy" /><span class="sr-only">Copy the fingerprint</span></button>
          </dt>
          <dd class="font-mono text-xs break-all">{{ status.cert_sha256 }}</dd>
          <dt class="text-xs text-muted">Expires</dt><dd>{{ fmtTime(status.expires_at) }}</dd>
          <dt class="text-xs text-muted">Submissions</dt><dd>{{ status.submissions }} of {{ status.max_submissions }}</dd>
        </dl>
        <p class="note note-warn text-xs">The device's browser warns about the self-signed certificate: continue only if its SHA-256 fingerprint matches the one above.</p>
        <button class="btn btn-text danger" :disabled="busy" @click="stop"><Icon name="square" />Stop LAN capture</button>
      </template>
      <form v-else class="grid items-end gap-4 md:grid-cols-4" aria-label="Start LAN capture" @submit.prevent="start">
        <label class="block">
          <span class="label">Address</span>
          <select v-model="form.bind" class="input" required>
            <option v-for="a in status?.addresses ?? []" :key="a" :value="a">{{ a }}</option>
          </select>
        </label>
        <label class="block">
          <span class="label">Time limit (minutes)</span>
          <input v-model.number="form.ttl_minutes" class="input" type="number" min="1" max="60" required />
        </label>
        <label class="block">
          <span class="label">Max submissions</span>
          <input v-model.number="form.max_submissions" class="input" type="number" min="1" max="20" required />
        </label>
        <div>
          <button class="btn btn-primary" :disabled="busy || !form.bind"><Icon name="play" />Start LAN capture</button>
        </div>
        <p v-if="status && !status.addresses.length" class="note note-warn text-xs md:col-span-4">
          This host has no private-network (RFC 1918 / IPv6 ULA) address; public addresses are never offered.
        </p>
        <p v-else-if="status?.stopped" class="text-xs text-muted md:col-span-4">The last LAN capture ended: {{ status.stopped.replace('_', ' ') }}.</p>
      </form>

      <div class="overflow-x-auto">
        <h3 class="mb-2 text-sm font-semibold">Inbox ({{ inbox.length }})</h3>
        <table v-if="inbox.length" class="tbl tbl-dense">
          <thead><tr><th>Received</th><th>Device (declared)</th><th>Captured</th><th>From</th><th class="text-right">Size</th><th>Save to</th><th><span class="sr-only">Actions</span></th></tr></thead>
          <tbody>
            <tr v-for="i in inbox" :key="i.id">
              <td class="whitespace-nowrap">{{ fmtTime(i.received_at) }}</td>
              <td>{{ i.device?.name ?? '—' }} <span class="text-xs text-muted">{{ i.device?.device_type }} {{ i.device?.platform }}</span></td>
              <td class="whitespace-nowrap">{{ fmtTime(i.captured_at) }}</td>
              <td class="font-mono text-xs">{{ i.remote ?? '—' }}</td>
              <td class="text-right">{{ fmtBytes(i.size) }}</td>
              <td>
                <select v-model="target[i.id]" class="input w-48" :aria-label="`Device for the submission of ${fmtTime(i.received_at)}`">
                  <option :value="undefined">a new device (as declared)</option>
                  <option v-for="d in lab.devices" :key="d.id" :value="d.id">{{ d.name }}</option>
                </select>
              </td>
              <td>
                <div class="flex flex-wrap justify-end gap-1">
                  <button class="btn btn-sm btn-tonal" :disabled="busy" :aria-label="`Save snapshot from the submission of ${fmtTime(i.received_at)}`" @click="save(i)">Save snapshot</button>
                  <button class="btn btn-sm btn-text danger" :disabled="busy" :aria-label="`Delete the submission of ${fmtTime(i.received_at)}`" @click="remove(i)">Delete</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-else class="text-muted">No submissions.</p>
      </div>
    </div>
  </Section>
</template>
