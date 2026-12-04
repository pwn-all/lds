<script setup lang="ts">
import { computed, onMounted, ref, shallowRef } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '../../api/client'
import type { LabJobStart, LabList, LabSession } from '../../api/types'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import PageHeader from '../../components/PageHeader.vue'
import ProgressBar from '../../components/ProgressBar.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import { useDeviceLab } from '../../stores/deviceLab'
import { useProfiles } from '../../stores/profiles'
import { useUi } from '../../stores/ui'
import { fmtTime } from '../../util'
import CalibrateDialog from './CalibrateDialog.vue'
import { onLabChange } from './lab'
import { sessionPost, useSessionJobs } from './sessionJobs'

const lab = useDeviceLab()
const browserProfiles = useProfiles()
const ui = useUi()
const route = useRoute()
const sessions = shallowRef<LabSession[]>([])
const form = ref({
  profile_id: typeof route.query.profile === 'string' ? route.query.profile : '',
  base_profile_id: '',
  keep_browser_profile: false,
  start_url: '',
})
const calibrating = ref<LabSession | null>(null)

const labProfiles = computed(() => lab.profiles.filter((p) => !p.archived_at))
// Base profiles lend network, camera, media, permissions and start URLs (never their browser data).
const baseProfiles = computed(() => browserProfiles.items.filter((p) => !p.tags.includes('device-lab')))
const profileName = (s: LabSession) => s.profile_doc.profile?.name ?? lab.profiles.find((p) => p.id === s.profile_id)?.name ?? 'deleted profile'
const summary = (s: LabSession) => Object.entries(s.validation_report.summary ?? {}).filter(([, n]) => n)

async function load(): Promise<void> {
  try {
    sessions.value = (await api<LabList<LabSession>>('device-lab/sessions')).items
  } catch (e) {
    ui.error(e, 'Could not load the sessions')
  }
}
const { active, track } = useSessionJobs(() => void load())
onLabChange(['session'], () => void load())
onMounted(() => {
  void load()
  if (!browserProfiles.items.length) browserProfiles.load().catch((e: unknown) => ui.error(e, 'Could not load browser profiles'))
})

function start(): Promise<void> {
  const f = form.value
  const body = {
    profile_id: f.profile_id,
    base_profile_id: f.base_profile_id || null,
    keep_browser_profile: f.keep_browser_profile,
    start_url: f.start_url.trim() || null,
  }
  return track('Start session', null, () => api<LabJobStart>('device-lab/sessions', { method: 'POST', body }))
}

async function remove(s: LabSession): Promise<void> {
  const ok = await ui.confirm({
    title: `Delete the session of ${fmtTime(s.created_at)}?`,
    message: 'Its report is deleted. A kept browser profile stays in Profiles.',
    confirmLabel: 'Delete',
    danger: true,
  })
  if (!ok) return
  try {
    await api(`device-lab/sessions/${encodeURIComponent(s.id)}`, { method: 'DELETE' })
    await load()
  } catch (e) {
    ui.error(e, 'Session not deleted')
  }
}

function calibrate(body: { target_snapshot_id: string | null; save_to_profile: boolean }): void {
  const s = calibrating.value
  calibrating.value = null
  if (s) void track('Calibration', s.id, () => sessionPost(s.id, 'calibrate', body))
}
</script>

<template>
  <div class="space-y-4">
    <PageHeader title="LDS Sessions" subtitle="Apply a configuration profile to a fresh browser profile and verify what was really applied">
      <template #help>
        <InfoTip label="LDS Sessions">
          Every session is a new browser profile (new user data, flags and environment): nothing carries over from another session.
          A base profile lends only its network, camera, media, permissions and start URLs.
        </InfoTip>
      </template>
    </PageHeader>

    <form class="card grid items-end gap-4 p-4 md:grid-cols-2 xl:grid-cols-[repeat(3,minmax(0,1fr))_auto]" aria-label="Start a session" @submit.prevent="start">
      <label class="block min-w-0">
        <span class="label">Configuration profile</span>
        <select v-model="form.profile_id" class="input" required>
          <option value="" disabled>Choose a profile</option>
          <option v-for="p in labProfiles" :key="p.id" :value="p.id">{{ p.name }} (v{{ p.profile_version }}, {{ p.validation_status }})</option>
        </select>
      </label>
      <label class="block min-w-0">
        <span class="label">Base browser profile (optional)</span>
        <select v-model="form.base_profile_id" class="input">
          <option value="">none</option>
          <option v-for="p in baseProfiles" :key="p.id" :value="p.id">{{ p.name }}</option>
        </select>
      </label>
      <label class="block min-w-0">
        <span class="label">Start URL (optional)</span>
        <input v-model="form.start_url" class="input" type="url" maxlength="2048" placeholder="https://…" />
      </label>
      <button class="btn btn-primary" :disabled="!form.profile_id"><Icon name="play" />Start session</button>
      <div class="opt md:col-span-2 xl:col-span-4">
        <label class="opt-label"><input v-model="form.keep_browser_profile" type="checkbox" class="switch" /> Keep the browser profile after stop</label>
      </div>
    </form>

    <section v-if="active.length" class="card space-y-2 p-4" aria-label="Running jobs">
      <div v-for="a in active" :key="a.id" class="space-y-1">
        <p class="text-xs">{{ a.label }}: {{ a.job?.message ?? a.job?.status ?? 'waiting for the server…' }}</p>
        <ProgressBar :value="a.job?.progress ?? 0" :label="`${a.label} progress`" />
      </div>
    </section>

    <div class="card overflow-x-auto">
      <table v-if="sessions.length" class="tbl">
        <thead>
          <tr><th>Started</th><th>Configuration profile</th><th>Status</th><th>Browser profile</th><th>Report</th><th><span class="sr-only">Actions</span></th></tr>
        </thead>
        <tbody>
          <tr v-for="s in sessions" :key="s.id">
            <td class="whitespace-nowrap">
              <RouterLink class="link" :to="{ name: 'lab-session', params: { id: s.id } }">{{ fmtTime(s.start_time ?? s.created_at) }}</RouterLink>
            </td>
            <td>{{ profileName(s) }} <span class="text-muted">v{{ s.profile_version }}</span></td>
            <td>
              <StatusBadge :status="s.status" :reason="s.status_reason" :of="fmtTime(s.start_time ?? s.created_at)" />
              <span v-if="s.status === 'failed' && s.status_reason" class="mt-0.5 block max-w-80 min-w-40 text-xs text-danger">{{ s.status_reason }}</span>
            </td>
            <td>
              <RouterLink v-if="s.status === 'running' && s.browser_profile_id" class="btn btn-sm btn-tonal" :to="{ name: 'live', params: { id: s.browser_profile_id } }"><Icon name="eye" />Live view</RouterLink>
              <span v-else class="text-muted">{{ s.keep_browser_profile ? 'kept' : '—' }}</span>
            </td>
            <td>
              <span class="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span v-for="[k, n] in summary(s)" :key="k" class="inline-flex items-center gap-1"><StatusBadge :status="k" /> {{ n }}</span>
              </span>
              <span v-if="!summary(s).length" class="text-muted">not verified</span>
            </td>
            <td>
              <div class="flex flex-wrap justify-end">
                <button class="btn btn-sm btn-text" :disabled="s.status !== 'running'" :aria-label="`Verify session ${fmtTime(s.created_at)}`" @click="track('Verification', s.id, () => sessionPost(s.id, 'verify'))">Verify</button>
                <button class="btn btn-sm btn-text" :disabled="s.status !== 'running'" :aria-label="`Calibrate session ${fmtTime(s.created_at)}`" @click="calibrating = s">Calibrate…</button>
                <!-- a starting session's stop cancels its start job first -->
                <button class="btn btn-sm btn-text danger" :disabled="s.status !== 'running' && s.status !== 'starting'" :aria-label="`Stop session ${fmtTime(s.created_at)}`" @click="track('Stop', s.id, () => sessionPost(s.id, 'stop'))">Stop</button>
                <button class="btn btn-sm btn-text danger" :disabled="s.status !== 'stopped' && s.status !== 'failed'" :aria-label="`Delete session ${fmtTime(s.created_at)}`" @click="remove(s)">Delete</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else class="empty">
        <span class="empty-icon"><Icon name="play" :size="20" /></span>
        <p class="text-sm font-semibold">No sessions yet.</p>
      </div>
    </div>

    <CalibrateDialog v-if="calibrating" @close="calibrating = null" @calibrate="calibrate" />
  </div>
</template>
