<script setup lang="ts">
import { computed, onMounted, ref, shallowRef, watch } from 'vue'
import { api } from '../../api/client'
import type { LabFont, LabList, OpenFontSets } from '../../api/types'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import ProgressBar from '../../components/ProgressBar.vue'
import Section from '../../components/Section.vue'
import { isFinished, useJobs } from '../../stores/jobs'
import { useUi } from '../../stores/ui'
import { fmtBytes } from '../../util'
import { onLabChange } from './lab'

const ui = useUi()
const jobs = useJobs()
const fonts = shallowRef<LabFont[]>([])
const available = shallowRef<string[]>([])
const busy = ref(false)
const input = ref<HTMLInputElement>()
// the user's own files (lds fonts import): font files and zip/tar archives, each file's OS chosen here or detected
const PLATFORMS: Record<string, string> = { macos: 'macOS', windows: 'Windows', android: 'Android', linux: 'Linux' }
const importPlatform = ref('')
const importId = ref<string | null>(null)
const importJob = computed(() => jobs.jobs.find((j) => j.id === importId.value))
const importing = computed(() => busy.value || (!!importJob.value && !isFinished(importJob.value)))
// the open font sets (lds fonts fetch): pinned downloads from their official sources, followed as a job
const openSets = shallowRef<OpenFontSets | null>(null)
const chosen = ref<string[]>([])
const jobId = ref<string | null>(null)
const job = computed(() => jobs.jobs.find((j) => j.id === jobId.value))
const fetching = computed(() => !!job.value && !isFinished(job.value))

async function load(): Promise<void> {
  try {
    const r = await api<LabList<LabFont> & { available_families: string[] }>('device-lab/fonts')
    fonts.value = r.items
    available.value = r.available_families
    openSets.value = await api<OpenFontSets>('device-lab/fonts/open')
  } catch (e) {
    ui.error(e, 'Could not load the font library')
  }
}
onMounted(load)
onLabChange(['font'], () => void load())

async function fetchOpen(): Promise<void> {
  try {
    const { job_id } = await api<{ job_id: string }>('device-lab/fonts/open', { method: 'POST', body: { sets: chosen.value } })
    jobId.value = job_id
    await jobs.fetchOne(job_id)
  } catch (e) {
    ui.error(e, 'Open fonts not downloaded')
  }
}

watch(
  () => job.value?.status,
  (status) => {
    if (!job.value || !status || !isFinished(job.value)) return
    if (status === 'succeeded') {
      const added = (job.value.result?.added as string[] | undefined)?.length ?? 0
      ui.toast({ kind: 'success', title: 'Open fonts downloaded', message: `${added} files added, ${String(job.value.result?.present ?? 0)} already here` })
    } else {
      ui.toast({ kind: 'error', title: `Open fonts download ${status}`, message: job.value.error?.message ?? '' })
    }
    void load()
  },
)

async function upload(): Promise<void> {
  const files = [...(input.value?.files ?? [])]
  if (!files.length) return
  busy.value = true
  try {
    const form = new FormData()
    for (const f of files) form.append('files', f)
    form.append('platform', importPlatform.value)
    const { job_id } = await api<{ job_id: string }>('device-lab/fonts/import', { method: 'POST', body: form })
    importId.value = job_id
    await jobs.fetchOne(job_id)
  } catch (e) {
    ui.error(e, 'Fonts not imported')
  } finally {
    busy.value = false
    if (input.value) input.value.value = ''
  }
}

watch(
  () => importJob.value?.status,
  (status) => {
    if (!importJob.value || !status || !isFinished(importJob.value)) return
    const r = importJob.value.result ?? {}
    if (status === 'succeeded') {
      const added = (r.added as string[] | undefined)?.length ?? 0
      const refused = Object.keys((r.refused as Record<string, string> | undefined) ?? {}).length
      const by = Object.entries((r.platforms as Record<string, number> | undefined) ?? {})
        .map(([k, n]) => `${PLATFORMS[k] ?? 'any OS'} ${n}`)
        .join(', ')
      ui.toast({ kind: refused ? 'info' : 'success', title: 'Fonts imported', message: `${added} added, ${String(r.present ?? 0)} already here${refused ? `, ${refused} refused` : ''}${by ? ` (${by})` : ''}` })
    } else {
      ui.toast({ kind: 'error', title: `Font import ${status}`, message: importJob.value.error?.message ?? '' })
    }
    void load()
  },
)

async function remove(f: LabFont): Promise<void> {
  if (!(await ui.confirm({ title: `Delete ${f.name}?`, message: 'Profiles that need its families report them as missing.', confirmLabel: 'Delete', danger: true }))) return
  try {
    await api(`device-lab/fonts/${encodeURIComponent(f.name)}`, { method: 'DELETE' })
    await load()
  } catch (e) {
    ui.error(e, 'Font not deleted')
  }
}
</script>

<template>
  <Section hid="h-fonts" title="Font library" card>
    <template #help>
      <InfoTip label="Font library">
        Font files you are licensed to use (.ttf, .otf, .ttc), alone or in zip/tar archives, e.g. copied from your Mac or Windows PC.
        A profile's font set takes the captured families that this host has: its system fonts plus this library
        ({{ available.length }} families now). Each file belongs to one platform, chosen when you import it or detected from the
        captures, its folder (/System/Library/Fonts, Windows\Fonts) and its own name table; a profile uses only its own OS's files
        and those of no platform, so a Windows identity gets Windows' Arial and a Mac identity the Mac's.
      </InfoTip>
    </template>
    <template #actions>
      <input ref="input" type="file" multiple accept=".ttf,.otf,.ttc,.zip,.tar,.tgz,.gz,.xz,.bz2" class="sr-only" tabindex="-1" aria-label="Font files or archives" @change="upload" />
      <select v-model="importPlatform" class="input w-36" aria-label="Platform of the imported fonts" :disabled="importing">
        <option value="">Detect platform</option>
        <option v-for="(label, key) in PLATFORMS" :key="key" :value="key">{{ label }}</option>
      </select>
      <button class="btn" :disabled="importing" @click="input?.click()"><Icon name="upload" />{{ importing ? 'Importing…' : 'Import fonts…' }}</button>
      <InfoTip label="Your own fonts" kind="warn" trigger-class="chip-caveat">
        LDS ships no Apple or Microsoft font. Fonts you import are yours: you are responsible for their licence.
      </InfoTip>
    </template>
    <div class="space-y-4">
      <fieldset v-if="openSets" class="min-w-0 space-y-2" aria-labelledby="h-open-fonts">
        <legend class="flex items-center gap-0.5">
          <span id="h-open-fonts" class="text-sm font-semibold">Open fonts</span>
          <InfoTip label="Open fonts">
            Downloaded from their official sources (AOSP {{ openSets.aosp_tag }}, Google Fonts, Noto, Liberation, DejaVu), each checked
            against its pinned SHA-256, with its licence beside it. Windows and macOS have no Android fonts: an Android profile there needs
            the android set. No Apple or Microsoft font.
          </InfoTip>
        </legend>
        <div class="overflow-x-auto">
          <table class="tbl tbl-dense">
            <thead><tr><th><span class="sr-only">Download</span></th><th>Set</th><th>Contents</th><th class="text-right">In the library</th><th class="text-right">Size</th></tr></thead>
            <tbody>
              <tr v-for="(set, name) in openSets.sets" :key="name">
                <td><input v-model="chosen" type="checkbox" :value="name" :aria-label="`Download the ${name} set`" :disabled="fetching" /></td>
                <td class="font-mono text-xs">{{ name }}</td>
                <td class="text-xs">{{ set.description }}</td>
                <td class="text-right">{{ set.installed }} / {{ set.files }}</td>
                <td class="text-right whitespace-nowrap">{{ fmtBytes(set.bytes) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <button class="btn btn-sm btn-tonal" :disabled="!chosen.length || fetching" @click="fetchOpen"><Icon name="download" />{{ fetching ? 'Downloading…' : 'Download selected' }}</button>
          <div v-if="job" class="flex min-w-64 flex-1 items-center gap-2 text-xs" role="status">
            <span class="whitespace-nowrap">{{ job.status }}</span>
            <ProgressBar :value="job.progress" label="Open fonts download progress" />
            <span class="truncate tabular-nums">{{ job.message ?? '' }}</span>
          </div>
        </div>
      </fieldset>
      <div v-if="importJob && !isFinished(importJob)" class="flex min-w-64 items-center gap-2 text-xs" role="status">
        <span class="whitespace-nowrap">{{ importJob.status }}</span>
        <ProgressBar :value="importJob.progress" label="Font import progress" />
        <span class="truncate tabular-nums">{{ importJob.message ?? '' }}</span>
      </div>
      <div class="overflow-x-auto">
        <table v-if="fonts.length" class="tbl tbl-dense">
          <thead><tr><th>File</th><th>Families</th><th>Platform</th><th class="text-right">Faces</th><th class="text-right">Size</th><th><span class="sr-only">Actions</span></th></tr></thead>
          <tbody>
            <tr v-for="f in fonts" :key="f.name">
              <td class="font-mono text-xs">{{ f.name }}</td>
              <td>{{ f.families.join(', ') }}</td>
              <td class="whitespace-nowrap text-xs">
                {{ f.platform ? (PLATFORMS[f.platform] ?? f.platform) : 'Any' }}<span v-if="f.platform_source" class="text-muted"> · {{ f.platform_source }}</span>
              </td>
              <td class="text-right">{{ f.faces.length }}</td>
              <td class="text-right whitespace-nowrap">{{ fmtBytes(f.size) }}</td>
              <td class="text-right"><button class="btn btn-sm btn-text danger" :aria-label="`Delete ${f.name}`" @click="remove(f)">Delete</button></td>
            </tr>
          </tbody>
        </table>
        <p v-else class="text-muted">No fonts in the library.</p>
      </div>
      <details v-if="available.length">
        <summary class="cursor-pointer text-xs">Families available on this host ({{ available.length }})</summary>
        <p class="mt-1 text-xs break-words">{{ available.join(', ') }}</p>
      </details>
    </div>
  </Section>
</template>
