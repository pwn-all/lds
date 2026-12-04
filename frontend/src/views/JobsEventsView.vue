<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import { onEvent } from '../api/events'
import type { AuditEvent, Job } from '../api/types'
import EmptyState from '../components/EmptyState.vue'
import PageHeader from '../components/PageHeader.vue'
import Section from '../components/Section.vue'
import ProgressBar from '../components/ProgressBar.vue'
import StatusBadge from '../components/StatusBadge.vue'
import TruncText from '../components/TruncText.vue'
import { vRoving } from '../components/roving'
import { isFinished, useJobs } from '../stores/jobs'
import { useUi } from '../stores/ui'
import { fmtTime } from '../util'

const jobs = useJobs()
const ui = useUi()
const events = ref<AuditEvent[]>([])
const more = ref(true)
const loadingMore = ref(false)
const expanded = ref<string | null>(null)
const PAGE = 100

async function loadMore(): Promise<void> {
  loadingMore.value = true
  try {
    const before = events.value[events.value.length - 1]?.id
    const page = await api<AuditEvent[]>('events', { query: { limit: PAGE, before_id: before } })
    events.value.push(...page)
    more.value = page.length === PAGE
  } catch (e) {
    ui.error(e, 'Could not load events')
  } finally {
    loadingMore.value = false
  }
}

// New audit events: fetch the newest page and prepend what is not shown yet.
async function loadNewer(): Promise<void> {
  const top = events.value[0]?.id ?? 0
  const page = await api<AuditEvent[]>('events', { query: { limit: 50 } })
  events.value.unshift(...page.filter((e) => e.id > top))
}

async function cancel(j: Job): Promise<void> {
  try {
    await jobs.cancel(j.id)
  } catch (e) {
    ui.error(e, 'Cancel failed')
  }
}

const summary = (j: Job): string =>
  j.error?.message ??
  (j.result && 'total' in j.result ? `${String(j.result.total)} item(s), ${String(j.result.failed ?? 0)} failed` : (j.message ?? ''))

let timer: ReturnType<typeof setTimeout> | undefined
const off = onEvent((e) => {
  if (e.type !== 'audit') return
  clearTimeout(timer)
  timer = setTimeout(() => void loadNewer().catch(() => undefined), 300)
})

onMounted(() => {
  jobs.load().catch((e: unknown) => ui.error(e, 'Could not load jobs'))
  void loadMore()
})
onBeforeUnmount(() => {
  off()
  clearTimeout(timer)
})
</script>

<template>
  <div class="page space-y-6">
    <PageHeader title="Jobs & Events" />

    <Section hid="h-jobs" title="Jobs" card>
      <div class="tbl-flush -mx-4 -mb-4 max-h-[45vh] overflow-auto rounded-b-xl">
        <table class="tbl">
          <thead><tr><th>Created</th><th>Kind</th><th>Status</th><th class="w-48">Progress</th><th>Summary</th><th>Actions</th></tr></thead>
          <tbody>
            <template v-for="j in jobs.jobs" :key="j.id">
              <tr>
                <td class="whitespace-nowrap">{{ fmtTime(j.created_at) }}</td>
                <td class="font-mono text-xs">{{ j.kind }}{{ j.params.action ? ` · ${String(j.params.action)}` : '' }}</td>
                <td><StatusBadge :status="j.status" /></td>
                <td class="align-middle"><ProgressBar :value="j.progress" :label="`Progress of job ${j.id}`" /></td>
                <td><div class="max-w-80"><TruncText :text="summary(j)" /></div></td>
                <td class="whitespace-nowrap">
                  <button v-if="!isFinished(j)" class="btn btn-text btn-sm danger" @click="cancel(j)">Cancel</button>
                  <button class="btn btn-text btn-sm" :aria-expanded="expanded === j.id" @click="expanded = expanded === j.id ? null : j.id">Details</button>
                </td>
              </tr>
              <tr v-if="expanded === j.id">
                <td colspan="6" class="bg-low">
                  <pre class="max-h-64 overflow-auto font-mono text-xs">{{ JSON.stringify({ id: j.id, params: j.params, result: j.result, error: j.error, started_at: j.started_at, finished_at: j.finished_at }, null, 2) }}</pre>
                </td>
              </tr>
            </template>
            <tr v-if="!jobs.jobs.length"><td colspan="6"><EmptyState title="No jobs" icon="history" /></td></tr>
          </tbody>
        </table>
      </div>
    </Section>

    <Section hid="h-events" title="Audit log" card>
      <!-- a log: dense rows; its cut values share one Tab stop (arrow keys inside) -->
      <div v-roving class="tbl-flush -mx-4 overflow-x-auto">
      <table class="tbl tbl-dense">
        <thead><tr><th>#</th><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Outcome</th><th>Correlation ID</th></tr></thead>
        <tbody>
          <tr v-for="e in events" :key="e.id">
            <td class="text-muted tabular-nums">{{ e.id }}</td>
            <td class="whitespace-nowrap">{{ fmtTime(e.ts) }}</td>
            <td>{{ e.actor }}</td>
            <td class="text-xs"><div class="max-w-64"><TruncText :text="e.action" :full="e.details ? JSON.stringify(e.details) : undefined" mono /></div></td>
            <td class="text-xs whitespace-nowrap">{{ e.target_type }} <TruncText v-if="e.target_id" :text="e.target_id" mode="middle" mono copy /></td>
            <td><StatusBadge :status="e.outcome" /></td>
            <td class="text-xs text-muted"><TruncText v-if="e.correlation_id" :text="e.correlation_id" mode="middle" mono copy /></td>
          </tr>
          <tr v-if="!events.length && !loadingMore"><td colspan="7"><EmptyState title="No events" icon="history" /></td></tr>
        </tbody>
      </table>
      </div>
      <div class="pt-3 text-center">
        <button v-if="more" class="btn" :disabled="loadingMore" @click="loadMore">{{ loadingMore ? 'Loading…' : 'Load more' }}</button>
        <span v-else class="text-xs text-muted">End of the log</span>
      </div>
    </Section>
  </div>
</template>
