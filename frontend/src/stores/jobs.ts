import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api } from '../api/client'
import { onEvent } from '../api/events'
import type { Job, JobStatus } from '../api/types'

const EVENT_STATUS: Record<string, JobStatus> = {
  'job.queued': 'queued',
  'job.started': 'running',
  'job.progress': 'running',
  'job.succeeded': 'succeeded',
  'job.failed': 'failed',
  'job.cancelled': 'cancelled',
}

export function isFinished(j: Pick<Job, 'status'>): boolean {
  return !['queued', 'running'].includes(j.status)
}

export const useJobs = defineStore('jobs', () => {
  const jobs = ref<Job[]>([])

  async function load(): Promise<void> {
    jobs.value = await api<Job[]>('jobs', { query: { limit: 200 } })
  }

  function put(job: Job): void {
    const i = jobs.value.findIndex((j) => j.id === job.id)
    if (i < 0) jobs.value.unshift(job)
    else jobs.value[i] = job
  }

  async function fetchOne(id: string): Promise<Job> {
    const job = await api<Job>(`jobs/${encodeURIComponent(id)}`)
    put(job)
    return job
  }

  async function cancel(id: string): Promise<void> {
    put(await api<Job>(`jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST' }))
  }

  onEvent((e) => {
    if (e.type === 'ws.resync') return void load().catch(() => undefined)
    // Queued cancel publishes job.cancel with only the id; a running cancel later publishes job.cancelled.
    if (e.type === 'job.cancel') return void fetchOne(e.id).catch(() => undefined)
    if (!e.type.startsWith('job.') || !('kind' in e)) return
    const status = EVENT_STATUS[e.type]
    if (!status) return
    const cur = jobs.value.find((j) => j.id === e.id)
    if (!cur) {
      put({
        id: e.id,
        kind: e.kind,
        status,
        progress: e.progress ?? 0,
        message: e.message ?? null,
        params: {},
        result: null,
        error: e.error ?? null,
        created_at: e.ts ?? null,
        started_at: null,
        finished_at: null,
      })
    } else {
      cur.status = status
      if (e.progress !== undefined) cur.progress = e.progress
      if (e.message !== undefined) cur.message = e.message
      if (status === 'succeeded') cur.progress = 1
    }
    // Terminal events carry no result: fetch the full record (failed count, error details).
    if (isFinished({ status })) void fetchOne(e.id).catch(() => undefined)
  })

  return { jobs, load, fetchOne, cancel }
})
