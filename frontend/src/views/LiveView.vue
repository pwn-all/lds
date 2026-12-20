<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api/client'
import type { FlowStep, RuntimeStatus } from '../api/types'
import ContextMenu from '../components/ContextMenu.vue'
import EmptyState from '../components/EmptyState.vue'
import Icon from '../components/Icon.vue'
import InfoTip from '../components/InfoTip.vue'
import type { MenuItem } from '../components/menu'
import PageHeader from '../components/PageHeader.vue'
import Section from '../components/Section.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { humanise } from '../components/status'
import TruncText from '../components/TruncText.vue'
import { isActive, useProfiles } from '../stores/profiles'
import { useUi } from '../stores/ui'
import { fmtBytes, fmtTime } from '../util'
import AgentBadge from './live/AgentBadge.vue'
import HandoffBanner from './live/HandoffBanner.vue'
import Screencast from './live/Screencast.vue'
import ShareLinks from './live/ShareLinks.vue'
import SyncWindows from './live/SyncWindows.vue'

const props = defineProps<{ id: string }>()
const store = useProfiles()
const router = useRouter()
const ui = useUi()
const profile = computed(() => store.byId.get(props.id))
const running = computed(() => profile.value?.status === 'RUNNING')
const runtime = ref<RuntimeStatus | null>(null)
// `wanted`: the page the user picked (reconnects the stream); `shown`: the page the stream reports.
const wanted = ref<string | null>(null)
const shown = ref<string | null>(null)
const url = ref('')
const sharing = ref(false)
const syncing = ref(false)
const screen = ref<InstanceType<typeof Screencast>>()

const recording = ref(false)
const recorded = ref<FlowStep[]>([])
const saving = ref(false)

function setRecording(active: boolean): void {
  if (active) recorded.value = []
  screen.value?.send({ type: 'record', on: active })
}

function addRecordedStep(step: FlowStep): void {
  if (recorded.value.length < 1000) recorded.value.push(step)
  if (recorded.value.length === 1000 && recording.value) setRecording(false)
}

async function saveRecording(): Promise<void> {
  const name = (profile.value?.name ?? 'Profile').slice(0, 100) + ' ' + new Date().toISOString().slice(0, 16)
  saving.value = true
  try {
    const flow = await api<{ id: string }>('automation/flows', { method: 'POST', body: { name, steps: recorded.value } })
    await router.push({ name: 'automation', query: { flow: flow.id, profile: props.id } })
  } catch (error) {
    ui.error(error, 'Recording could not be saved')
  } finally {
    saving.value = false
  }
}

watch([running, wanted], () => { recording.value = false })
const page = computed(() => runtime.value?.pages.find((p) => p.id === shown.value))
const mode = computed(() => {
  const r = runtime.value
  if (!r) return ''
  if (r.headless) return 'headless'
  if (r.xvfb) return `headed on LDS Xvfb ${r.xvfb.display} (${r.xvfb.size})`
  if (r.display_mode === 'desktop') return 'window on your desktop session'
  if (r.display_mode === 'private') return 'headed on a private window station (no desktop)'
  return 'headed window'
})
// Follow the shown page's address, unless the user is typing one.
watch(
  () => page.value?.url,
  (u) => {
    if (u && document.activeElement?.id !== 'live-url') url.value = u
  },
)

async function loadRuntime(): Promise<void> {
  if (!running.value) return
  const asked = props.id
  try {
    const row = await api<RuntimeStatus>(store.path(asked, '/runtime'))
    if (asked !== props.id) return
    runtime.value = row
  } catch {
    if (asked !== props.id) return
    runtime.value = null
  }
}

function normalized(u: string): string {
  const t = u.trim()
  return /^(https?:\/\/|about:)/i.test(t) ? t : `https://${t}`
}

function navigate(): void {
  if (url.value.trim()) screen.value?.send({ type: 'navigate', url: normalized(url.value) })
}

async function openTab(): Promise<void> {
  try {
    const r = await api<{ target_id: string }>(store.path(props.id, '/open'), {
      method: 'POST',
      body: { url: url.value.trim() ? normalized(url.value) : 'about:blank' },
    })
    wanted.value = r.target_id
    await loadRuntime()
  } catch (e) {
    ui.error(e, 'Could not open a tab')
  }
}

async function toggleRun(): Promise<void> {
  const p = profile.value
  if (!p) return
  try {
    await (isActive(p) ? store.stop(p.id) : store.start(p.id))
  } catch (e) {
    ui.error(e, 'Start/stop failed')
  }
}

// Runtime statistics (traffic, pages, memory) have no event stream: refresh while this page is open.
let timer: ReturnType<typeof setInterval> | undefined
watch(running, (r) => {
  runtime.value = null
  syncing.value = sharing.value = false // the panels do not reopen by themselves on the next start
  if (r) void loadRuntime()
})
// an opened panel takes the focus (its heading), so a keyboard user lands in it
function focusPanel(on: boolean, id: string): void {
  if (!on) return
  void nextTick(() => {
    const h = document.getElementById(id)
    h?.setAttribute('tabindex', '-1')
    h?.focus()
  })
}
watch(syncing, (on) => focusPanel(on, 'h-live-sync'))
watch(sharing, (on) => focusPanel(on, 'h-live-share'))
watch(() => props.id, () => {
  runtime.value = null
  wanted.value = shown.value = null
  url.value = ''
  recording.value = false
  recorded.value = []
  sharing.value = syncing.value = false
  void loadRuntime()
})
onMounted(async () => {
  if (!profile.value) await store.load().catch((e: unknown) => ui.error(e, 'Could not load profiles'))
  void loadRuntime()
  timer = setInterval(() => void loadRuntime(), 3000)
})
onBeforeUnmount(() => clearInterval(timer))

// Technical details (display mode, renderer, gateway, relay, launch values): for diagnosing, off unless asked for
const TECH_KEY = 'lds.live.tech'
const tech = ref(localStorage.getItem(TECH_KEY) === '1')
watch(tech, (on) => localStorage.setItem(TECH_KEY, on ? '1' : '0'))

const gatewayRows = computed(() => {
  const g = runtime.value?.gateway
  if (!g) return []
  return [
    ['Upstream', g.upstream],
    ['Traffic up / down', `${fmtBytes(g.bytes_up)} / ${fmtBytes(g.bytes_down)}`],
    ['Connections (active)', `${g.connections} (${g.active})`],
    ['Failed connections', String(g.failed ?? 0)],
    ['Blocked (tracker lists)', g.blocklist_domains ? `${g.blocked ?? 0} (${g.blocklist_domains} domains)` : 'off'],
  ]
})
// "Local destinations refused": the count, or '' when refusing is off (the template shows "off" and its caveat)
const localRefused = computed(() => {
  const g = runtime.value?.gateway
  return g && g.block_local !== false ? String(g.blocked_local ?? 0) : ''
})
// without a gateway: a direct network or none (process isolation), a WireGuard/OpenVPN or offline namespace (OS)
const noGateway = computed(() => {
  const p = profile.value
  if (p?.isolation !== 'os') return 'host network'
  return p.network_id ? 'the tunnel of the profile network namespace' : 'offline network namespace'
})
const RELAY_MODE = {
  relay: 'through the SOCKS5 proxy (UDP ASSOCIATE)',
  web_ports: 'through the SOCKS5 proxy to ports 80/443 only (the proxy relays no other)',
  resolve_only: 'resolve only: names through the proxy, no UDP (the proxy carries none)',
}
const relayRows = computed(() => {
  const u = runtime.value?.udp_relay
  if (!u) return []
  const rows: [string, string][] = [
    ['Mode', RELAY_MODE[u.mode] ?? u.mode],
    ['Datagrams up / down', `${u.datagrams_up} / ${u.datagrams_down}`],
    ['Associations open (opened, failed)', `${u.flows} (${u.opened}, ${u.failed})`],
    ['Dropped / blocked', `${u.dropped} / ${u.blocked}`],
    ['Local destinations dropped', u.block_local ? String(u.blocked_local) : 'off (Settings → Network)'],
  ]
  if (u.ports) rows.push(['Other ports dropped', String(u.blocked_port)])
  const webrtc = profile.value?.isolation_effective?.webrtc_udp  // the relay runs, but the policy may send no WebRTC UDP
  if (webrtc) rows.push(['WebRTC', String(webrtc)])
  if (u.resolved !== undefined) rows.push(['Names resolved through the proxy', String(u.resolved)])
  if (u.last_error) rows.push(['Last error', u.last_error])
  return rows
})

// one-line summaries of the side sections (shown next to the title, also while a section is closed)
const summary = computed(() => {
  const r = runtime.value
  if (!r) return { runtime: undefined, pages: '', gateway: '', relay: '', emulation: '' }
  const g = r.gateway
  const errors = Object.keys(r.emulation.errors).length
  return {
    runtime: `RSS ${fmtBytes(r.rss_bytes)}`,
    pages: `${r.pages.length} open`,
    gateway: g ? `↑ ${fmtBytes(g.bytes_up)} · ↓ ${fmtBytes(g.bytes_down)}` : 'none',
    relay: r.udp_relay ? r.udp_relay.mode.replace('_', ' ') : 'none',
    emulation: `${Object.keys(r.emulation.applied).length} applied${errors ? `, ${errors} failed` : ''}`,
  }
})

// below 1280 px, Sync windows, Share tab and Diagnostics move into this menu (the buttons are hidden by CSS)
const moreBtn = ref<HTMLButtonElement>()
const moreAt = ref<{ x: number; y: number } | null>(null)
const moreItems = computed<MenuItem[]>(() => [
  ...(running.value && shown.value
    ? [
        { label: 'Sync windows', action: () => (syncing.value = true) },
        { label: 'Share tab', action: () => (sharing.value = true) },
      ]
    : []),
  { label: 'Diagnostics', icon: 'stethoscope', action: () => void router.push({ name: 'profile-diagnostics', params: { id: props.id } }) },
])
function toggleMore(): void {
  const r = moreBtn.value?.getBoundingClientRect()
  moreAt.value = moreAt.value || !r ? null : { x: r.right - 176, y: r.bottom + 4 }
}
function closeMore(): void {
  moreAt.value = null
  moreBtn.value?.focus()
}
</script>

<template>
  <div class="page flex h-full flex-col gap-4">
    <div>
      <PageHeader :title="profile?.name ?? id" :back="{ label: 'Profiles', to: { name: 'profiles' } }">
        <template #meta>
          <StatusBadge v-if="profile" :status="profile.status" :reason="profile.status_reason" />
          <AgentBadge v-if="running" :key="id" :profile-id="id" />
        </template>
        <button v-if="running && shown" type="button" class="btn" :aria-pressed="recording" @click="setRecording(!recording)">
          <span v-if="recording" class="size-2 rounded-full bg-danger" aria-hidden="true" />
          {{ recording ? 'Stop recording' : 'Record actions' }}
        </button>
        <button v-if="recorded.length && !recording" type="button" class="btn btn-tonal" :disabled="saving" @click="saveRecording">
          Save {{ recorded.length }} recorded actions
        </button>
        <button v-if="running && shown" type="button" class="btn btn-text max-xl:hidden" aria-controls="live-panels" :aria-expanded="syncing" @click="syncing = !syncing">
          Sync windows
        </button>
        <button v-if="running && shown" type="button" class="btn btn-text max-xl:hidden" aria-controls="live-panels" :aria-expanded="sharing" @click="sharing = !sharing">
          Share tab
        </button>
        <RouterLink :to="{ name: 'profile-diagnostics', params: { id } }" class="btn btn-text max-xl:hidden">Diagnostics</RouterLink>
        <button ref="moreBtn" type="button" class="btn btn-icon xl:hidden" data-tip="More live actions" aria-haspopup="menu" :aria-expanded="!!moreAt" @click="toggleMore">
          <Icon name="more-horizontal" /><span class="sr-only">More live actions</span>
        </button>
        <button v-if="profile" class="btn" :class="isActive(profile) ? 'btn-danger' : 'btn-primary'" :disabled="profile.status === 'STOPPING'" @click="toggleRun">
          {{ isActive(profile) ? 'Stop' : 'Start' }}
        </button>
      </PageHeader>
    </div>

    <p v-if="recording" class="text-xs text-muted" role="status">Recording actions in this tab · {{ recorded.length }} steps</p>
    <HandoffBanner v-if="running" :key="id" :profile-id="id" />

    <div class="flex min-h-0 flex-1 gap-4">
      <div class="flex min-w-0 flex-1 flex-col gap-2">
        <form v-if="running" class="flex items-center gap-1" @submit.prevent="navigate">
          <label class="flex-1">
            <span class="sr-only">Address</span>
            <input id="live-url" v-model="url" class="input rounded-full px-4 font-mono text-xs" placeholder="https://…" />
          </label>
          <button class="btn btn-icon" data-tip="Go"><Icon name="chevron-right" /><span class="sr-only">Go</span></button>
          <button type="button" class="btn btn-icon" data-tip="Reload" @click="screen?.send({ type: 'reload' })">
            <Icon name="refresh-cw" /><span class="sr-only">Reload</span>
          </button>
          <button type="button" class="btn btn-icon" data-tip="Open the address in a new tab of this profile" @click="openTab">
            <Icon name="plus" /><span class="sr-only">Open the address in a new tab of this profile</span>
          </button>
        </form>
        <Screencast v-if="running" ref="screen" :key="`${id}:${wanted ?? 'auto'}`" :profile-id="id" :target-id="wanted" @started="shown = $event" @step="addRecordedStep" @recording="recording = $event" />
        <div v-else class="card grid aspect-[16/10] max-h-full w-full place-items-center">
          <!-- the header's Start is the one start action (one filled button per view) -->
          <EmptyState icon="monitor" :title="`The live view needs a running profile${profile ? ` (now ${humanise(profile.status)})` : ''}.`" />
        </div>
      </div>

      <aside class="card max-h-full w-72 shrink-0 self-start overflow-y-auto p-4 text-xs xl:w-[360px]" aria-label="Runtime information">
        <!-- side panels, not dialogs: the screencast stays usable and the followers' state stays in view while you work -->
        <div id="live-panels" class="mb-6 space-y-6 empty:hidden">
          <Section v-if="running && syncing && shown" hid="h-live-sync" title="Synchronize windows" :level="3">
            <template #actions>
              <button type="button" class="btn btn-icon btn-sm" data-tip="Close" data-tip-end @click="syncing = false"><Icon name="x" /><span class="sr-only">Close Synchronize windows</span></button>
            </template>
            <SyncWindows :key="id" :profile-id="id" :target-id="shown" />
          </Section>
          <Section v-if="running && sharing && shown" hid="h-live-share" title="Share tab" :level="3">
            <template #actions>
              <button type="button" class="btn btn-icon btn-sm" data-tip="Close" data-tip-end @click="sharing = false"><Icon name="x" /><span class="sr-only">Close Share tab</span></button>
            </template>
            <ShareLinks :key="shown" :profile-id="id" :target-id="shown" />
          </Section>
        </div>
        <Section hid="h-live-runtime" title="Runtime" :level="3" :collapsible="!!runtime" :summary="summary.runtime">
          <dl v-if="runtime" class="grid grid-cols-[fit-content(9rem)_minmax(0,1fr)] gap-x-3 gap-y-1">
            <dt class="text-muted">Browser</dt><dd>{{ typeof runtime.browser === 'string' ? runtime.browser : runtime.browser.product }}</dd>
            <template v-if="tech">
              <dt class="text-muted">Mode</dt><dd>{{ mode }}</dd>
              <template v-if="runtime.webgl_rendering"><dt class="text-muted">WebGL</dt><dd>{{ runtime.webgl_rendering }}</dd></template>
            </template>
            <dt class="text-muted">Memory (RSS)</dt><dd>{{ fmtBytes(runtime.rss_bytes) }}</dd>
            <dt class="text-muted">Started</dt><dd>{{ fmtTime(runtime.started_at) }}</dd>
            <dt class="text-muted">Automation</dt><dd>{{ runtime.cdp_relay ? 'on' : 'off' }}</dd>
            <template v-if="runtime.gateway?.blocklist_domains">
              <dt class="text-muted">Trackers blocked</dt><dd>{{ runtime.gateway.blocked ?? 0 }}</dd>
            </template>
          </dl>
          <p v-else class="text-muted">{{ running ? 'Loading…' : 'Not running' }}</p>
        </Section>

        <template v-if="runtime">
          <Section hid="h-live-pages" :title="`Pages (${runtime.pages.length})`" :level="3" collapsible :summary="summary.pages">
            <ul class="-mx-2 space-y-0.5">
              <li v-for="p in runtime.pages" :key="p.id" class="flex items-center">
                <button
                  class="min-w-0 flex-1 truncate rounded-lg px-2 py-1 text-left hover:bg-raised"
                  :class="p.id === shown ? 'bg-accent-soft font-semibold text-on-accent-soft' : ''"
                  :aria-current="p.id === shown"
                  @click="wanted = p.id"
                >
                  {{ p.title || p.url || 'untitled' }}
                </button>
                <InfoTip v-if="p.url" kind="info" label="Page address" lazy :text="p.url" />
              </li>
            </ul>
          </Section>

          <Section v-if="tech" hid="h-live-gateway" title="Network gateway" :level="3" collapsible :summary="summary.gateway">
            <dl v-if="runtime.gateway" class="grid grid-cols-[fit-content(9rem)_minmax(0,1fr)] gap-x-3 gap-y-1">
              <template v-for="[k, v] in gatewayRows" :key="k">
                <dt class="text-muted">{{ k }}</dt><dd class="break-words">{{ v }}</dd>
              </template>
              <dt class="text-muted">Local destinations refused</dt>
              <dd v-if="localRefused">{{ localRefused }}</dd>
              <dd v-else class="flex items-center gap-1">
                off <InfoTip kind="warn" label="Local destinations refused">Off in Settings → Network, or the network is a remote proxy or SSH server, whose network these addresses are.</InfoTip>
              </dd>
            </dl>
            <p v-else class="text-muted">No gateway ({{ noGateway }})</p>
          </Section>

          <Section v-if="tech" hid="h-live-relay" title="WebRTC UDP relay" :level="3" collapsible :summary="summary.relay">
            <dl v-if="relayRows.length" class="grid grid-cols-[fit-content(9rem)_minmax(0,1fr)] gap-x-3 gap-y-1">
              <template v-for="[k, v] in relayRows" :key="k">
                <dt class="text-muted">{{ k }}</dt><dd class="break-words">{{ v }}</dd>
              </template>
            </dl>
            <p v-else class="text-muted">No relay: {{ runtime.gateway ? String(profile?.isolation_effective?.webrtc_udp ?? 'the WebRTC policy pref keeps UDP inside the proxy') : noGateway }}</p>
          </Section>

          <Section v-if="tech" hid="h-live-emulation" :title="`Emulation (${runtime.emulation.mode})`" :level="3" collapsible :summary="summary.emulation">
            <p class="text-muted">Values: launch switches and prefs. DevTools emulation (CPU throttling only):</p>
            <ul class="mt-1 font-mono">
              <li v-for="(v, k) in runtime.emulation.applied" :key="k"><TruncText :text="String(k)" :full="JSON.stringify(v)" mono /></li>
              <li v-if="!Object.keys(runtime.emulation.applied).length" class="text-muted">nothing</li>
            </ul>
            <template v-if="Object.keys(runtime.emulation.errors).length">
              <p class="mt-2 text-danger">Errors:</p>
              <ul class="font-mono text-danger">
                <li v-for="(v, k) in runtime.emulation.errors" :key="k" class="break-all">{{ k }}: {{ v }}</li>
              </ul>
            </template>
          </Section>
          <label class="flex items-center gap-2 text-muted">
            <input v-model="tech" type="checkbox" /> Technical details
          </label>
        </template>
      </aside>
    </div>

    <ContextMenu v-if="moreAt" :x="moreAt.x" :y="moreAt.y" :items="moreItems" label="More live actions" :anchor="moreBtn" @close="closeMore" />
  </div>
</template>

