<script setup lang="ts">
// Pick a file of one kind from the media library, upload one, or type a path on the LDS host.
import { computed, onMounted, ref } from 'vue'
import type { MediaFile } from '../api/types'
import { ACCEPT, loadMedia, mediaFiles, uploadMedia } from '../composables/media'
import { useUi } from '../stores/ui'

const props = defineProps<{ kind: MediaFile['kind']; label: string }>()
const model = defineModel<string | null>({ required: true })
const ui = useUi()
const busy = ref(false)
const files = computed(() => mediaFiles.value.filter((m) => m.kind === props.kind))
const inLibrary = computed(() => files.value.some((m) => m.path === model.value))

async function upload(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  busy.value = true
  try {
    model.value = (await uploadMedia(file)).path
  } catch (e) {
    ui.error(e, 'Upload failed')
  } finally {
    busy.value = false
    input.value = ''
  }
}

onMounted(() => {
  loadMedia().catch(() => undefined)
})
</script>

<template>
  <div class="space-y-1">
    <div class="flex gap-2">
      <select v-model="model" class="input" :aria-label="label">
        <option :value="null" disabled>Choose a file…</option>
        <option v-for="m in files" :key="m.path" :value="m.path">
          {{ m.name }}{{ m.width ? ` · ${m.width}×${m.height}` : '' }}{{ m.duration ? ` · ${m.duration.toFixed(1)} s` : '' }}
        </option>
        <option v-if="model && !inLibrary" :value="model">{{ model }}</option>
      </select>
      <label class="btn btn-sm shrink-0 cursor-pointer self-center" :aria-busy="busy">
        {{ busy ? 'Uploading…' : 'Upload…' }}
        <input type="file" class="sr-only" :accept="ACCEPT[kind]" :disabled="busy" @change="upload" />
      </label>
    </div>
    <details class="text-xs">
      <summary class="cursor-pointer text-muted">Another path on the LDS host</summary>
      <input v-model.trim="model" class="input mt-1 font-mono" placeholder="/srv/media/file" />
    </details>
  </div>
</template>
