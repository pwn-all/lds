<script setup lang="ts">
// Photos, videos and audio for cameras and microphones. Replacing a file updates whatever uses it, live.
import { onMounted, ref } from 'vue'
import { api, apiUrl } from '../../api/client'
import type { MediaFile } from '../../api/types'
import EmptyState from '../../components/EmptyState.vue'
import Icon from '../../components/Icon.vue'
import Section from '../../components/Section.vue'
import { ACCEPT, loadMedia, mediaFiles, uploadMedia } from '../../composables/media'
import { useUi } from '../../stores/ui'
import { fmtBytes } from '../../util'

const ui = useUi()
const busy = ref<string | null>(null)
const ALL = [ACCEPT.image, ACCEPT.video, ACCEPT.audio].join(',')

async function upload(ev: Event, replace?: MediaFile): Promise<void> {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  busy.value = replace?.name ?? '+'
  try {
    const entry = await uploadMedia(file, replace?.name)
    const live = entry.applied_to?.length ? ` — updated live: ${entry.applied_to.join(', ')}` : ''
    ui.toast({ kind: 'success', title: replace ? `${replace.name} replaced${live}` : `${entry.name} uploaded` })
  } catch (e) {
    ui.error(e, replace ? 'Not replaced' : 'Upload failed')
  } finally {
    busy.value = null
    input.value = ''
  }
}

async function remove(m: MediaFile): Promise<void> {
  if (!(await ui.confirm({ title: `Delete ${m.name}?`, message: 'Cameras and profiles using it are refused.', confirmLabel: 'Delete', danger: true }))) return
  try {
    await api(`media/${encodeURIComponent(m.name)}`, { method: 'DELETE' })
    await loadMedia()
  } catch (e) {
    ui.error(e, 'Not deleted')
  }
}

const info = (m: MediaFile): string =>
  [m.width ? `${m.width}×${m.height}` : '', m.duration ? `${m.duration.toFixed(1)} s` : '', m.sample_rate ? `${m.sample_rate} Hz` : '', fmtBytes(m.size)]
    .filter(Boolean)
    .join(' · ')

onMounted(() => {
  loadMedia().catch((e: unknown) => ui.error(e, 'Media library'))
})
</script>

<template>
  <Section hid="h-media" title="Media library — photos, videos, audio" card>
    <template #actions>
      <label class="btn btn-sm cursor-pointer has-[input:focus-visible]:outline-2 has-[input:focus-visible]:outline-offset-2 has-[input:focus-visible]:outline-accent">
        <Icon name="upload" />{{ busy === '+' ? 'Uploading…' : 'Upload…' }}
        <input type="file" class="sr-only" :accept="ALL" :disabled="busy !== null" @change="upload($event)" />
      </label>
    </template>
    <div class="overflow-x-auto">
      <table class="tbl" aria-label="Media files">
        <thead><tr><th>File</th><th>Kind</th><th>Details</th><th>Actions</th></tr></thead>
        <tbody>
          <tr v-for="m in mediaFiles" :key="m.name">
            <td>
              <span class="flex items-center gap-2">
                <img v-if="m.kind === 'image'" :src="apiUrl(`media/${encodeURIComponent(m.name)}`).toString() + `?v=${m.modified}`" alt="" class="h-8 w-12 rounded object-cover" />
                <span class="font-mono text-xs">{{ m.name }}</span>
              </span>
            </td>
            <td>{{ m.kind }}</td>
            <td class="text-xs text-muted">{{ info(m) }}</td>
            <td class="whitespace-nowrap">
              <label
                class="btn btn-text btn-sm cursor-pointer has-[input:focus-visible]:outline-2 has-[input:focus-visible]:outline-offset-2 has-[input:focus-visible]:outline-accent"
                :aria-label="`Replace ${m.name}`"
              >
                {{ busy === m.name ? 'Replacing…' : 'Replace…' }}
                <input type="file" class="sr-only" :accept="ACCEPT[m.kind]" :disabled="busy !== null" @change="upload($event, m)" />
              </label>
              <button class="btn btn-text btn-sm danger ml-1" :aria-label="`Delete ${m.name}`" @click="remove(m)">Delete</button>
            </td>
          </tr>
          <tr v-if="!mediaFiles.length">
            <td colspan="4"><EmptyState icon="folder" title="No files yet." text="A replaced photo updates the cameras that show it." class="py-6" /></td>
          </tr>
        </tbody>
      </table>
    </div>
  </Section>
</template>
