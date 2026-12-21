<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api/client'
import { PROFILE_STATES, type Profile } from '../api/types'
import ContextMenu from '../components/ContextMenu.vue'
import Icon from '../components/Icon.vue'
import InfoTip from '../components/InfoTip.vue'
import type { MenuItem } from '../components/menu'
import PageHeader from '../components/PageHeader.vue'
import SplitButton from '../components/SplitButton.vue'
import { useJobs } from '../stores/jobs'
import { isActive, useProfiles } from '../stores/profiles'
import { useUi } from '../stores/ui'
import { isTyping } from '../util'
import BulkBar, { type BulkAction } from './profiles/BulkBar.vue'
import BulkParamDialog from './profiles/BulkParamDialog.vue'
import CloneDialog from './profiles/CloneDialog.vue'
import ProfileEditor from './profiles/editor/ProfileEditor.vue'
import ExportDialog from './profiles/ExportDialog.vue'
import ImportBrowserDialog from './profiles/ImportBrowserDialog.vue'
import ImportPackageDialog from './profiles/ImportPackageDialog.vue'
import ImportProfilesDialog from './profiles/ImportProfilesDialog.vue'
import ProfileTable from './profiles/ProfileTable.vue'
import SnapshotsDialog from './profiles/SnapshotsDialog.vue'

const store = useProfiles()
const jobs = useJobs()
const ui = useUi()
const route = useRoute()
const router = useRouter()

const group = ref('')
const status = ref('')
const tag = ref('')
const selected = ref(new Set<string>())
const cursor = ref<string | null>(null)
const menu = ref<{ profile: Profile; x: number; y: number; anchor?: HTMLElement } | null>(null)
const cloneOf = ref<Profile | null>(null)
const snapshotsOf = ref<Profile | null>(null)
const exportOf = ref<Profile | null>(null)
const importing = ref<'package' | 'rows' | 'browser' | null>(null)
const bulkParam = ref<'move_group' | 'set_network' | null>(null)
const bulkJob = ref<string | null>(null)

const filtered = computed(() => !!(group.value || status.value || tag.value || store.query))
// the other ways to add profiles, behind the caret of "New profile" (§6.4)
const addItems: MenuItem[] = [
  { label: 'Import from browser…', icon: 'globe', action: () => (importing.value = 'browser') },
  { label: 'Import package…', icon: 'file-up', action: () => (importing.value = 'package') },
  { label: 'Import CSV/JSON/YAML/TOML…', icon: 'upload', action: () => (importing.value = 'rows') },
]
function closeMenu(): void {
  menu.value?.anchor?.focus() // back to the ⋯ button that opened it
  menu.value = null
}
function clearFilters(): void {
  group.value = status.value = tag.value = store.query = ''
}
const allTags = computed(() => [...new Set(store.items.flatMap((p) => p.tags))].sort())
const rows = computed(() => {
  const q = store.query.trim().toLowerCase()
  return store.items.filter(
    (p) =>
      (!group.value || p.group_name === group.value) &&
      (!status.value || p.status === status.value) &&
      (!tag.value || p.tags.includes(tag.value)) &&
      (!q ||
        p.id === q ||
        p.name.toLowerCase().includes(q) ||
        p.group_name.toLowerCase().includes(q) ||
        p.description.toLowerCase().includes(q) ||
        p.tags.some((t) => t.toLowerCase().includes(q))),
  )
})
const cursorProfile = computed(() => (cursor.value ? store.byId.get(cursor.value) : undefined))
/** Hotkey targets: the selection, or the cursor row when nothing is selected. */
const targets = computed(() =>
  selected.value.size ? rows.value.filter((p) => selected.value.has(p.id)) : cursorProfile.value ? [cursorProfile.value] : [],
)

// The editor lives in the URL (?edit=<id> / ?new=1&template=<id>): Device Lab links here, Back closes it.
const editorId = computed(() => (typeof route.query.edit === 'string' ? route.query.edit : null))
const editorOpen = computed(() => !!editorId.value || route.query.new === '1')
const editorTemplate = computed(() => (typeof route.query.template === 'string' ? route.query.template : null))

function openEditor(p?: Profile): void {
  void router.push({ query: p ? { edit: p.id } : { new: '1' } })
}
function closeEditor(): void {
  void router.push({ query: {} })
}

async function guarded(title: string, fn: () => Promise<unknown>): Promise<void> {
  try {
    await fn()
  } catch (e) {
    ui.error(e, title)
  }
}

function toggleRun(p: Profile): void {
  void guarded(`Could not ${isActive(p) ? 'stop' : 'start'} ${p.name}`, () => (isActive(p) ? store.stop(p.id) : store.start(p.id)))
}

async function remove(list: Profile[]): Promise<void> {
  if (!list.length) return
  const names = list.slice(0, 5).map((p) => p.name).join(', ') + (list.length > 5 ? ` and ${list.length - 5} more` : '')
  const backups = { label: 'Also delete their snapshot archives and exported packages', value: false }
  const ok = await ui.confirm({
    title: `Delete ${list.length} profile(s)?`,
    message:
      `${names}\n\nDeleted permanently: the profile settings and browser data (cookies, storage, history).\n\n` +
      'Kept unless you tick the box: snapshot archives and exported packages of these profiles ' +
      '(<data>/snapshots/<profile id>, <data>/exports). They can contain cookies; once the profile is gone, ' +
      'its snapshots are no longer listed here.',
    confirmLabel: 'Delete',
    danger: true,
    option: backups,
  })
  if (!ok) return
  const [only] = list
  if (list.length === 1 && only) await guarded('Delete failed', () => store.remove(only.id, backups.value))
  else await runBulk('delete', list.map((p) => p.id), { delete_backups: backups.value })
  selected.value = new Set()
}

async function runBulk(action: BulkAction, ids = [...selected.value], extra: Record<string, unknown> = {}): Promise<void> {
  await guarded('Bulk action failed', async () => {
    const { job_id } = await api<{ job_id: string }>('profiles/bulk', { method: 'POST', body: { ids, action, ...extra } })
    bulkJob.value = job_id
    await jobs.fetchOne(job_id)
  })
}

function onBulkParam(extra: Record<string, unknown>): void {
  const action = bulkParam.value
  bulkParam.value = null
  if (action) void runBulk(action, [...selected.value], extra)
}

function onBulk(action: BulkAction): void {
  if (action === 'delete') void remove(targets.value)
  else if (action === 'move_group' || action === 'set_network') bulkParam.value = action
  else void runBulk(action)
}

function menuItems(p: Profile): MenuItem[] {
  const run = isActive(p)
  const stopFirst = run ? 'Stop the profile first' : undefined
  return [
    { label: run ? 'Stop' : 'Start', icon: run ? 'square' : 'play', action: () => toggleRun(p), disabled: p.status === 'STOPPING' },
    {
      label: 'Live view',
      icon: 'eye',
      action: () => void router.push({ name: 'live', params: { id: p.id } }),
      disabled: p.status !== 'RUNNING',
      hint: p.status !== 'RUNNING' ? 'Start the profile first' : undefined,
    },
    { label: 'Edit…', icon: 'pencil', action: () => openEditor(p) },
    { label: 'Diagnostics', icon: 'stethoscope', action: () => void router.push({ name: 'profile-diagnostics', params: { id: p.id } }) },
    { label: 'Clone…', icon: 'copy', action: () => (cloneOf.value = p), separator: true },
    { label: 'Snapshots…', icon: 'history', action: () => (snapshotsOf.value = p) },
    { label: 'Export…', icon: 'download', action: () => (exportOf.value = p) },
    {
      label: p.archived_at ? 'Unarchive' : 'Archive',
      icon: 'archive',
      action: () => void guarded('Archive failed', () => store.setArchived(p.id, !p.archived_at)),
      disabled: run,
      hint: stopFirst,
      separator: true,
    },
    { label: 'Delete…', icon: 'x', action: () => void remove([p]), danger: true, disabled: run, hint: stopFirst },
  ]
}

function moveCursor(delta: number): void {
  const list = rows.value
  const i = list.findIndex((p) => p.id === cursor.value)
  const next = list[Math.max(0, Math.min(list.length - 1, i < 0 ? 0 : i + delta))]
  if (next) cursor.value = next.id
}

function onKey(e: KeyboardEvent): void {
  if (ui.modalDepth > 0 || isTyping(e) || e.altKey || menu.value) return
  // Enter/Space on a focused button or checkbox already activate it.
  if ((e.key === 'Enter' || e.key === ' ') && (e.target as HTMLElement).closest('button, a, input')) return
  const ctrl = e.ctrlKey || e.metaKey
  const handled = (() => {
    if (ctrl && e.key === 'a') selected.value = new Set(rows.value.map((p) => p.id))
    else if (ctrl) return false
    else if (e.key === 'n') openEditor()
    else if (e.key === 'ArrowDown' || e.key === 'j') moveCursor(1)
    else if (e.key === 'ArrowUp' || e.key === 'k') moveCursor(-1)
    else if (e.key === ' ' && cursor.value) {
      const s = new Set(selected.value)
      if (!s.delete(cursor.value)) s.add(cursor.value)
      selected.value = s
    } else if (e.key === 'Enter' && targets.value[0]) openEditor(targets.value[0])
    else if (e.key === 'Delete') void remove(targets.value)
    else if (e.key === 's' && targets.value.length === 1 && targets.value[0]) toggleRun(targets.value[0])
    else if (e.key === 's' && targets.value.length > 1) void runBulk(targets.value.some((p) => !isActive(p)) ? 'start' : 'stop')
    else if (e.key === 'Escape') selected.value = new Set()
    else return false
    return true
  })()
  if (handled) e.preventDefault()
}

// Report a finished bulk job once its full record (with the result) has been fetched.
watch(
  () => jobs.jobs.find((j) => j.id === bulkJob.value)?.finished_at,
  (finished) => {
    const j = jobs.jobs.find((x) => x.id === bulkJob.value)
    if (!j || !finished) return
    const failed = Number(j.result?.failed ?? 0)
    ui.toast({
      kind: j.status === 'succeeded' && !failed ? 'success' : 'error',
      title: `Bulk ${String(j.params.action ?? '')} ${j.status}`,
      message: j.error?.message ?? (j.result ? `${String(j.result.total)} profile(s), ${failed} failed` : undefined),
    })
  },
)

watch(() => store.archived, () => {
  selected.value = new Set()
  void guarded('Could not load profiles', store.load)
})

onMounted(() => {
  window.addEventListener('keydown', onKey)
  void guarded('Could not load profiles', () => Promise.all([store.load(), store.loadGroups()]))
})
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <div class="page flex h-full flex-col gap-4">
    <PageHeader title="Profiles" :subtitle="`${rows.length} shown of ${store.items.length}${store.total > store.items.length ? ` (first ${store.items.length} of ${store.total} loaded)` : ''}`">
      <template #help>
        <InfoTip label="Keyboard shortcuts" trigger-class="tip-btn">
          <template #trigger><Icon name="keyboard" /><span class="sr-only">Keyboard shortcuts</span></template>
          <p class="leading-7">
            <kbd class="kbd">n</kbd> new · <kbd class="kbd">↑↓</kbd> move · <kbd class="kbd">Space</kbd> select · <kbd class="kbd">Enter</kbd> edit ·
            <kbd class="kbd">s</kbd> start/stop · <kbd class="kbd">Del</kbd> delete
          </p>
        </InfoTip>
      </template>
      <SplitButton label="New profile" menu-label="More ways to add profiles" :items="addItems" @click="openEditor()" />
    </PageHeader>

    <BulkBar v-if="selected.size || bulkJob" :count="selected.size" :archived="store.archived" :job-id="bulkJob" @run="onBulk" @clear="selected = new Set()" />
    <!-- the filters stay under the bulk bar: a selection can grow across filters, and the active ones stay in view -->
    <div class="flex flex-wrap items-center gap-2" role="search" aria-label="Profile filters">
      <span v-if="store.query" class="chip-filter on pr-0.5">
        Search: “{{ store.query }}”
        <button class="btn btn-icon btn-sm" @click="store.query = ''"><Icon name="x" :size="14" /><span class="sr-only">clear</span></button>
      </span>
      <label class="chip-filter" :class="{ on: group }">
        Group
        <select v-model="group">
          <option value="">All groups</option>
          <option v-for="g in store.groups" :key="g.name" :value="g.name">{{ g.name }} ({{ g.count }})</option>
        </select>
      </label>
      <label class="chip-filter" :class="{ on: status }">
        Status
        <select v-model="status">
          <option value="">All statuses</option>
          <option v-for="s in PROFILE_STATES" :key="s" :value="s">{{ s }}</option>
        </select>
      </label>
      <label class="chip-filter" :class="{ on: tag }">
        Tag
        <select v-model="tag">
          <option value="">All tags</option>
          <option v-for="t in allTags" :key="t" :value="t">{{ t }}</option>
        </select>
      </label>
      <label class="chip-filter pr-2.5" :class="{ on: store.archived }">
        <input v-model="store.archived" type="checkbox" />
        Archived profiles
      </label>
    </div>

    <ProfileTable
      v-model:selected="selected"
      v-model:cursor="cursor"
      :rows="rows"
      :loading="store.loading"
      :filtered="filtered"
      @edit="openEditor"
      @toggle-run="toggleRun"
      @live="(p) => router.push({ name: 'live', params: { id: p.id } })"
      :menu-for="menu?.anchor ? menu.profile.id : null"
      @menu="(profile, x, y, anchor) => (menu = { profile, x, y, anchor })"
      @clear-filters="clearFilters"
    />

    <ContextMenu
      v-if="menu"
      :x="menu.x"
      :y="menu.y"
      :items="menuItems(menu.profile)"
      :label="`Actions for ${menu.profile.name}`"
      :anchor="menu.anchor"
      @close="closeMenu"
    />
    <ProfileEditor
      v-if="editorOpen"
      :key="editorId ?? `new:${editorTemplate ?? ''}`"
      :profile-id="editorId"
      :template-id="editorTemplate"
      @close="closeEditor"
      @created="(id) => router.replace({ query: { edit: id } })"
    />
    <CloneDialog v-if="cloneOf" :profile="cloneOf" @close="cloneOf = null" />
    <SnapshotsDialog v-if="snapshotsOf" :profile="snapshotsOf" @close="snapshotsOf = null" />
    <ExportDialog v-if="exportOf" :profile="exportOf" @close="exportOf = null" />
    <ImportBrowserDialog v-if="importing === 'browser'" @close="importing = null" />
    <ImportPackageDialog v-if="importing === 'package'" @close="importing = null" />
    <ImportProfilesDialog v-if="importing === 'rows'" @close="importing = null" />
    <BulkParamDialog
      v-if="bulkParam"
      :mode="bulkParam"
      :count="selected.size"
      @close="bulkParam = null"
      @submit="onBulkParam"
    />
  </div>
</template>
