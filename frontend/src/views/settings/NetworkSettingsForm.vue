<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, ApiError } from '../../api/client'
import type { BlockList, NetworkSettings } from '../../api/types'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import ListInput from '../../components/ListInput.vue'
import Section from '../../components/Section.vue'
import TruncText from '../../components/TruncText.vue'
import { provideFieldErrors } from '../../components/fieldErrors'
import { useUi } from '../../stores/ui'
import { fmtTime } from '../../util'

const ui = useUi()
const form = ref<NetworkSettings>({ stun_fallback_resolvers: [], stun_redirect_servers: [], block_local_destinations: true })
const lists = ref<BlockList[]>([])
const listName = ref('')
const busy = ref(false)
const loaded = ref(false) // fields stay disabled until the stored values arrive, so nothing typed is overwritten
const errors = ref<Record<string, string>>({})
provideFieldErrors(errors)

async function save(): Promise<void> {
  busy.value = true
  errors.value = {}
  try {
    form.value = await api<NetworkSettings>('networks/settings', { method: 'PUT', body: form.value })
    ui.toast({ kind: 'success', title: 'Network settings saved', message: 'Profiles use them from their next start.' })
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) errors.value = e.fieldErrors
    ui.error(e, 'Settings not saved')
  } finally {
    busy.value = false
  }
}

async function upload(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  busy.value = true
  try {
    const fd = new FormData()
    fd.append('file', file)
    if (listName.value.trim()) fd.append('name', listName.value.trim())
    const b = await api<BlockList>('networks/blocklists', { method: 'POST', body: fd })
    lists.value = await api<BlockList[]>('networks/blocklists')
    listName.value = ''
    ui.toast({ kind: 'success', title: `Block list ${b.name} imported`, message: `${b.domains} domains, ${b.skipped_lines} lines skipped` })
  } catch (e) {
    ui.error(e, 'Block list not imported')
  } finally {
    busy.value = false
    input.value = ''
  }
}

async function remove(b: BlockList): Promise<void> {
  if (!(await ui.confirm({ title: `Delete block list ${b.name}?`, message: 'Profiles stop blocking its domains at their next start.', confirmLabel: 'Delete', danger: true }))) return
  try {
    await api(`networks/blocklists/${encodeURIComponent(b.id)}`, { method: 'DELETE' })
    lists.value = await api<BlockList[]>('networks/blocklists')
  } catch (e) {
    ui.error(e, 'Block list not deleted')
  }
}

onMounted(async () => {
  try {
    ;[form.value, lists.value] = await Promise.all([api<NetworkSettings>('networks/settings'), api<BlockList[]>('networks/blocklists')])
    loaded.value = true
  } catch (e) {
    ui.error(e, 'Network settings')
  }
})
</script>

<template>
  <Section hid="h-network" title="Network — tracker blocking and WebRTC resolvers" card>
    <Section hid="h-blocklists" title="Tracker block lists" :level="3">
      <template #help>
        <InfoTip label="Block lists">
          Profiles with “Block trackers” on (Profile → Network) refuse connections to these domains and their subdomains in their LDS
          gateway: proxy and SSH networks only. Import a hosts file (0.0.0.0 domain) or a plain list with one domain per line, e.g. one you
          downloaded yourself; LDS downloads nothing. Changes apply when a profile starts.
        </InfoTip>
        <InfoTip kind="warn" label="Block lists">
          Up to 500,000 domains in all: every running profile's gateway keeps them in memory (about 50 MB at the limit).
        </InfoTip>
      </template>
      <div class="flex max-w-xl items-end gap-2">
        <label class="flex-1">
          <span class="label">Name (optional)</span>
          <input v-model="listName" class="input" maxlength="128" placeholder="file name" :disabled="!loaded || busy" />
        </label>
        <label class="btn shrink-0 cursor-pointer has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-accent">
          <Icon name="file-up" />Import file…
          <input type="file" accept=".txt,.hosts,.list,text/plain" class="sr-only" :disabled="!loaded || busy" @change="upload" />
        </label>
      </div>
      <div class="-mx-4 mt-3 overflow-x-auto">
        <table class="tbl tbl-dense">
          <thead><tr><th>Name</th><th>File</th><th>Domains</th><th>Imported</th><th /></tr></thead>
          <tbody>
            <tr v-for="b in lists" :key="b.id">
              <td>{{ b.name }}</td>
              <td><div class="max-w-56"><TruncText :text="b.filename" mono /></div></td>
              <td class="tabular-nums">{{ b.domains }}</td>
              <td>{{ fmtTime(b.imported_at) }}</td>
              <td class="text-right"><button class="btn btn-text btn-sm danger" :aria-label="`Delete block list ${b.name}`" @click="remove(b)">Delete</button></td>
            </tr>
            <tr v-if="!lists.length"><td colspan="5" class="text-muted">No block list: tracker blocking blocks nothing</td></tr>
          </tbody>
        </table>
      </div>
    </Section>

    <form class="mt-6" @submit.prevent="save">
      <!-- the controls are disabled until the values load, not the fieldset: its (?)/(!) stay open-able (a failed load too) -->
      <fieldset class="space-y-4">
        <legend class="sec-sub mb-3 w-full border-b border-line pb-2">Fallback resolvers for WebRTC (STUN/TURN) names</legend>
        <Field
          label="Resolvers"
          path="stun_fallback_resolvers"
          help="Third-party resolvers for STUN/TURN names, reached through the profile's proxy after the network's own DNS servers (LDS Chromium build with a proxy or SSH network). An IP or ip:port (DNS over TCP) or an https:// DoH URL, comma separated. Empty: only the network's DNS servers; STUN names may then not resolve."
        >
          <ListInput v-model="form.stun_fallback_resolvers" class="font-mono" placeholder="https://1.1.1.1/dns-query, 1.1.1.1" :disabled="!loaded" />
        </Field>
        <Field
          label="STUN servers on web ports"
          path="stun_redirect_servers"
          help="For proxies that carry UDP only to some ports (often 443): a page's STUN request to another port goes through the proxy to one of these servers, and the page gets the real address the server sees, as if the server it asked had answered (profiles that show the exit IP when the proxy carries no UDP). host:port, comma separated. Empty: such requests get the exit IP from the exit check."
        >
          <ListInput v-model="form.stun_redirect_servers" class="font-mono" placeholder="stun.nextcloud.com:443, stun.cloudflare.com:443" :disabled="!loaded" />
        </Field>
        <div class="flex flex-wrap items-center gap-2">
        <div class="opt mr-auto" data-tip-host>
          <label class="opt-label">
            <input v-model="form.block_local_destinations" type="checkbox" class="switch" :disabled="!loaded" />
            Refuse local destinations
          </label>
          <InfoTip label="Refuse local destinations">
            Profile gateways and the TLS route of WebKit sessions refuse loopback, link-local and private addresses (and localhost
            names), except LDS's own pages, on a direct network or through a proxy or SSH server on this machine or its LAN, so a page
            cannot reach this machine or its local network.
          </InfoTip>
          <InfoTip kind="warn" label="Refuse local destinations">
            Through a remote server these addresses are its network (an intranet behind
            an SSH bastion) and pass. A proxy resolves other names itself: only a direct network is checked by name. The WebRTC UDP
            relays drop them through any proxy, except the network's own DNS servers. Off: such destinations go to the network like
            any other (e.g. a test server on the LAN).
          </InfoTip>
        </div>
        <button class="btn btn-primary" :disabled="busy || !loaded">Save</button>
        </div>
      </fieldset>
    </form>
  </Section>
</template>
