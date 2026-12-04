<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, apiUrl } from '../../api/client'
import type { Profile } from '../../api/types'
import Icon from '../../components/Icon.vue'
import Section from '../../components/Section.vue'
import { useUi } from '../../stores/ui'
import type { AutomationFlow, FlowJob } from './flowTypes'

const props = defineProps<{ flow: AutomationFlow; profileId: string; dirty: boolean }>()
const ui = useUi()
const profiles = ref<Profile[]>([])
const profile = ref(props.profileId)
const vars = ref('')
const rows = ref('')
const range = ref<'all' | 'start_at' | 'only'>('all')
const position = ref(1)
const job = ref<FlowJob>()
const jobId = ref('')
const requesting = ref(false)
const active = computed(() => Boolean(jobId.value && (!job.value || ['queued', 'running'].includes(job.value.status))))
const results = computed(() => job.value?.result?.steps ?? job.value?.error?.details?.steps ?? [])
let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false

onMounted(async () => {
  try {
    const { items } = await api<{ items: Profile[] }>('profiles', { query: { archived: false, limit: 5000 } })
    profiles.value = items.filter((p) => p.runtime !== 'android_avd' && p.automation.cdp_enabled)
    if (!profiles.value.some((p) => p.id === profile.value)) profile.value = ''
  } catch (e) {
    ui.error(e, 'Could not load profiles')
  }
})

function readVars(value: unknown): Record<string, string> {
  if (!value || typeof value !== 'object' || Array.isArray(value) ||
    Object.values(value).some((item) => typeof item !== 'string')) {
    throw new Error('Each variable set must be a JSON object with string values.')
  }
  return value as Record<string, string>
}

async function refresh(): Promise<void> {
  clearTimeout(timer)
  try {
    const data = await api<FlowJob>(`jobs/${jobId.value}`)
    if (disposed) return
    job.value = data
    if (active.value) timer = setTimeout(() => void refresh(), 700)
  } catch (e) {
    if (!disposed) ui.error(e, 'Could not refresh the run')
  }
}

async function run(): Promise<void> {
  if (active.value || requesting.value || props.dirty) return
  requesting.value = true
  try {
    const parsed: unknown = rows.value.trim() ? JSON.parse(rows.value) : undefined
    if (parsed !== undefined && (!Array.isArray(parsed) || !parsed.length)) {
      throw new Error('Rows must be a non-empty JSON array of variable sets.')
    }
    const body = {
      profile_id: profile.value,
      vars: vars.value.trim() ? readVars(JSON.parse(vars.value)) : {},
      rows: Array.isArray(parsed) ? parsed.map(readVars) : undefined,
      ...(range.value === 'all' ? {} : { [range.value]: position.value - 1 }),
    }
    const receipt = await api<{ job_id: string }>(`automation/flows/${props.flow.id}/run`, { method: 'POST', body })
    if (disposed) return
    job.value = undefined
    jobId.value = receipt.job_id
    await refresh()
  } catch (e) {
    ui.error(e, 'Could not run the flow')
  } finally {
    requesting.value = false
  }
}

async function cancel(): Promise<void> {
  try {
    await api(`jobs/${jobId.value}/cancel`, { method: 'POST' })
    if (!disposed) await refresh()
  } catch (e) {
    ui.error(e, 'Could not cancel the run')
  }
}

onBeforeUnmount(() => {
  disposed = true
  clearTimeout(timer)
})
</script>

<template>
  <Section hid="h-run-flow" title="Run flow" card>
    <div class="space-y-4">
    <form class="space-y-4" @submit.prevent="run">
      <div>
        <label class="block"><span class="label">Browser profile</span>
          <select v-model="profile" class="input" required aria-describedby="flow-run-profile-hint">
            <option disabled value="">Select a profile</option>
            <option v-for="p in profiles" :key="p.id" :value="p.id">{{ p.name }}</option>
          </select>
        </label>
        <p id="flow-run-profile-hint" class="hint">Start the selected profile before running a flow. Automation must be enabled in its settings.</p>
      </div>
      <div class="grid gap-x-4 gap-y-3 sm:grid-cols-2">
        <div>
          <label for="flow-run-range" class="label">Step range</label>
          <select id="flow-run-range" v-model="range" class="input">
            <option value="all">All steps</option>
            <option value="start_at">From a step</option>
            <option value="only">One step</option>
          </select>
        </div>
        <label v-if="range !== 'all'" class="block"><span class="label">Step number</span>
          <input v-model.number="position" type="number" class="input" min="1" :max="flow.steps.length" required />
        </label>
      </div>
      <details class="group">
        <summary class="inline-flex cursor-pointer items-center gap-1 rounded-lg font-medium">
          <Icon name="chevron-right" class="transition-transform group-open:rotate-90" />Variables and rows
        </summary>
        <div class="mt-3 space-y-3">
          <label class="block"><span class="label">Variables (JSON object)</span>
            <textarea v-model="vars" class="input font-mono" rows="2" placeholder='{"name":"value"}' />
          </label>
          <label class="block"><span class="label">Rows (JSON array)</span>
            <textarea v-model="rows" class="input font-mono" rows="2" placeholder='[{"name":"first"}, {"name":"second"}]' />
          </label>
          <p class="hint">Use secret:&lt;id&gt; for credentials. The flow runs once for each row.</p>
        </div>
      </details>
      <div class="flex flex-wrap items-center gap-x-3 gap-y-1">
        <button class="btn btn-tonal" type="submit" :disabled="!profile || !flow.steps.length || dirty || requesting || active"><Icon name="play" />Run flow</button>
        <span v-if="dirty" class="text-xs text-muted">Save changes before running the flow.</span>
      </div>
    </form>
    <div v-if="jobId" class="space-y-2 border-t border-line pt-3">
      <p role="status">{{ job?.status ?? 'queued' }} · {{ Math.round((job?.progress ?? 0) * 100) }}% {{ job?.message }}</p>
      <p v-if="job?.error?.message" class="text-danger" role="alert">{{ job.error.message }}</p>
      <div v-if="active" class="flex gap-2">
        <button class="btn btn-text btn-sm" type="button" @click="refresh">Refresh</button>
        <button class="btn btn-text btn-sm danger" type="button" @click="cancel">Cancel run</button>
      </div>
      <ol v-if="results.length" class="max-h-96 divide-y divide-line overflow-auto border-t border-line">
        <li v-for="result in results" :key="`${result.row}-${result.step}-${result.sub}`" class="space-y-1 py-2">
          <p>Row {{ result.row + 1 }}, step {{ result.step + 1 }}<template v-if="result.sub !== null">.{{ result.sub + 1 }}</template>
            · {{ result.type }} · {{ result.skipped ? 'skipped' : result.ok ? 'done' : 'failed' }} · {{ result.ms }} ms</p>
          <p v-if="result.error" class="break-words text-danger">{{ result.error }}</p>
          <pre v-if="result.value != null" class="max-h-40 overflow-auto rounded-lg bg-low p-2 font-mono text-xs whitespace-pre-wrap break-words">{{ result.value }}</pre>
          <a v-if="result.screenshot" class="link" :href="apiUrl(`automation/runs/${jobId}/${result.screenshot}`).href"
            target="_blank" rel="noopener">Open screenshot</a>
        </li>
      </ol>
    </div>
    </div>
  </Section>
</template>
