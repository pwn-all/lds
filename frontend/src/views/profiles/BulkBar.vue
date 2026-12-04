<script setup lang="ts">
import { computed } from 'vue'
import { apiUrl } from '../../api/client'
import Icon from '../../components/Icon.vue'
import ProgressBar from '../../components/ProgressBar.vue'
import { isFinished, useJobs } from '../../stores/jobs'

export type BulkAction = 'start' | 'stop' | 'move_group' | 'set_network' | 'archive' | 'unarchive' | 'export' | 'delete'

const props = defineProps<{ count: number; archived: boolean; jobId: string | null }>()
const emit = defineEmits<{ run: [BulkAction]; clear: [] }>()
const jobs = useJobs()
const job = computed(() => jobs.jobs.find((j) => j.id === props.jobId))
// Bulk export results are "ok: <server path>"; the packages are downloadable by file name.
const exports = computed(() =>
  job.value?.params.action === 'export'
    ? Object.values((job.value.result?.results ?? {}) as Record<string, string>)
        .filter((r) => r.startsWith('ok: '))
        .map((r) => r.slice(4).split('/').pop() ?? '')
    : [],
)
</script>

<template>
  <div
    class="sticky top-0 z-10 flex min-h-11 flex-wrap items-center gap-1 rounded-xl px-2 py-1"
    :class="count ? 'bg-accent-soft text-on-accent-soft shadow-e1' : 'card'"
    role="toolbar"
    aria-label="Bulk actions"
  >
    <template v-if="count">
      <button class="btn btn-icon btn-sm" data-tip="Clear selection" @click="emit('clear')">
        <Icon name="x" /><span class="sr-only">Clear selection</span>
      </button>
      <span class="mr-2 font-semibold">{{ count }} selected</span>
      <button class="btn btn-text btn-sm" @click="emit('run', 'start')">Start</button>
      <button class="btn btn-text btn-sm" @click="emit('run', 'stop')">Stop</button>
      <button class="btn btn-text btn-sm" @click="emit('run', 'move_group')">Move group…</button>
      <button class="btn btn-text btn-sm" @click="emit('run', 'set_network')">Set network…</button>
      <button class="btn btn-text btn-sm" @click="emit('run', archived ? 'unarchive' : 'archive')">{{ archived ? 'Unarchive' : 'Archive' }}</button>
      <button class="btn btn-text btn-sm" @click="emit('run', 'export')">Export</button>
      <button class="btn btn-text btn-sm danger" @click="emit('run', 'delete')">Delete</button>
    </template>
    <div v-if="job" class="ml-auto flex w-72 items-center gap-2 text-xs" role="status">
      <span class="whitespace-nowrap">{{ String(job.params.action ?? job.kind) }}: {{ job.status }}</span>
      <ProgressBar :value="job.progress" label="Bulk job progress" />
      <span class="whitespace-nowrap tabular-nums">{{ job.message ?? '' }}</span>
      <span v-if="isFinished(job) && job.result" class="whitespace-nowrap">{{ job.result.failed }} failed</span>
    </div>
    <div v-if="exports.length" class="flex w-full flex-wrap gap-x-3 text-xs">
      <span class="text-muted">Packages:</span>
      <a v-for="f in exports" :key="f" class="link font-mono" :href="apiUrl(`exports/${encodeURIComponent(f)}`).href" download>{{ f }}</a>
    </div>
  </div>
</template>
