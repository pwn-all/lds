// Session jobs (start, verify, calibrate) this tab started, plus the running ones found when a page loads: progress
// comes from the jobs store (job.* events); the list is module state so it survives moving between the Device Lab pages.
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../../api/client'
import type { LabJobStart, LabSession } from '../../api/types'
import { isFinished, useJobs } from '../../stores/jobs'
import { useUi } from '../../stores/ui'

/** POST device-lab/sessions/{id}/{verify|calibrate|stop}: a job ({job_id}) or the session. */
export function sessionPost(id: string, action: 'verify' | 'calibrate' | 'stop', body?: unknown): Promise<LabJobStart | LabSession> {
  return api<LabJobStart | LabSession>(`device-lab/sessions/${encodeURIComponent(id)}/${action}`, { method: 'POST', body })
}

const tracked = ref<{ id: string; session: string | null; label: string }[]>([])
let seq = 0
const KINDS: Record<string, string> = { 'device_lab.session': 'Start session', 'device_lab.calibrate': 'Calibration' }

export function useSessionJobs(done: () => void) {
  const jobs = useJobs()
  const ui = useUi()
  const active = computed(() => tracked.value.map((t) => ({ ...t, job: jobs.jobs.find((j) => j.id === t.id) })))

  // After a page reload (or from another tab): follow the session jobs that are still running.
  onMounted(() => {
    jobs
      .load()
      .then(() => {
        const known = new Set(tracked.value.map((t) => t.id))
        const found = jobs.jobs.filter((j) => KINDS[j.kind] && !isFinished(j) && !known.has(j.id))
        const session = (p: Record<string, unknown>) => (typeof p.session_id === 'string' ? p.session_id : null)
        tracked.value = [...tracked.value, ...found.map((j) => ({ id: j.id, session: session(j.params), label: KINDS[j.kind]! }))]
      })
      .catch(() => undefined)
  })

  watch(
    () => active.value.map((a) => a.job?.status),
    () => {
      for (const a of active.value) {
        if (!a.job || !isFinished(a.job)) continue
        tracked.value = tracked.value.filter((t) => t.id !== a.id)
        if (a.job.status === 'succeeded') ui.toast({ kind: 'success', title: `${a.label}: done` })
        else ui.toast({ kind: 'error', title: `${a.label}: ${a.job.status}`, message: a.job.error?.message ?? a.job.message ?? undefined })
        done()
      }
    },
    { immediate: true },
  )

  /** Runs the request; a {job_id} answer is followed in the jobs store. A request that does the work itself (verify,
   * stop) shows as pending until it answers. */
  async function track(label: string, session: string | null, call: () => Promise<LabJobStart | LabSession | null>): Promise<void> {
    const pending = `pending-${++seq}`
    tracked.value = [...tracked.value, { id: pending, session, label }]
    try {
      const r = await call()
      if (r && 'job_id' in r) {
        tracked.value = [...tracked.value, { id: r.job_id, session: r.id ?? session, label }]
        await jobs.fetchOne(r.job_id)
      } else ui.toast({ kind: 'success', title: `${label}: done` })
      done()
    } catch (e) {
      ui.error(e, `${label} failed`)
    } finally {
      tracked.value = tracked.value.filter((t) => t.id !== pending)
    }
  }

  return { active, track }
}
