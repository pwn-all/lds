<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { api } from '../api/client'
import { onEvent } from '../api/events'
import type { AuditEvent, StatsSample, SystemInfo } from '../api/types'
import EmptyState from '../components/EmptyState.vue'
import PageHeader from '../components/PageHeader.vue'
import ProgressBar from '../components/ProgressBar.vue'
import Section from '../components/Section.vue'
import StatusBadge from '../components/StatusBadge.vue'
import TruncText from '../components/TruncText.vue'
import { useCatalog } from '../stores/catalog'
import { useProfiles } from '../stores/profiles'
import { useUi } from '../stores/ui'
import { fmtBytes, fmtTime } from '../util'
import CpuRamChart from './dashboard/CpuRamChart.vue'

const ui = useUi()
const catalog = useCatalog()
const profiles = useProfiles()
const system = ref<SystemInfo | null>(null)
const stats = shallowRef<StatsSample[]>([])
const events = ref<AuditEvent[]>([])

async function loadSystem(): Promise<void> {
  system.value = await api<SystemInfo>('system')
  stats.value = system.value.stats
}
async function loadEvents(): Promise<void> {
  events.value = await api<AuditEvent[]>('events', { query: { limit: 100 } })
}

const count = (...states: string[]): number =>
  states.reduce((n, s) => n + (system.value?.profiles_by_status[s as keyof SystemInfo['profiles_by_status']] ?? 0), 0)
const last = computed(() => stats.value[stats.value.length - 1])
const dayAgo = Date.now() - 86_400_000
const events24h = computed(() => events.value.filter((e) => new Date(e.ts).getTime() > dayAgo).length)
const tiles = computed(() => [
  { label: 'Profiles', value: system.value?.profiles_total ?? '—', to: { name: 'profiles' } },
  { label: 'Running', value: count('RUNNING'), to: { name: 'profiles' } },
  { label: 'Queued', value: count('QUEUED'), to: { name: 'profiles' } },
  { label: 'Errors / crashed', value: count('ERROR', 'CRASHED'), to: { name: 'profiles' }, alert: count('ERROR', 'CRASHED') > 0 },
  { label: 'Networks', value: catalog.networks.length, to: { name: 'networks' } },
  {
    label: 'Events (24 h)',
    value: events24h.value === events.value.length && events.value.length === 100 ? '100+' : events24h.value,
    to: { name: 'jobs' },
  },
])

// Counters and the scheduler change with profile events: reload the summary (debounced), no polling.
let timer: ReturnType<typeof setTimeout> | undefined
function soon(fn: () => Promise<void>): void {
  clearTimeout(timer)
  timer = setTimeout(() => void fn().catch(() => undefined), 500)
}
const off = onEvent((e) => {
  if (e.type === 'system.stats') {
    stats.value = [...stats.value.slice(-719), e]
  } else if (e.type.startsWith('profile.') || e.type === 'ws.resync') {
    soon(loadSystem)
  }
  if (e.type === 'audit') void loadEvents().catch(() => undefined)
})

onMounted(() => {
  Promise.all([loadSystem(), loadEvents(), profiles.items.length ? null : profiles.load()]).catch((e: unknown) =>
    ui.error(e, 'Dashboard'),
  )
})
onBeforeUnmount(() => {
  off()
  clearTimeout(timer)
})

const profileName = (id: string | null): string => (id && profiles.byId.get(id)?.name) || id || ''
</script>

<template>
  <div class="page space-y-6">
    <PageHeader title="Dashboard" :subtitle="system ? `LDS ${system.version} · ${system.platform}` : ''" />

    <div class="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-6">
      <RouterLink v-for="t in tiles" :key="t.label" :to="t.to" class="card p-5 transition-shadow hover:shadow-e1">
        <p class="flex items-center gap-1.5 text-xs text-muted">
          <span v-if="t.alert" class="size-1.5 rounded-full bg-danger" aria-hidden="true" />{{ t.label }}
        </p>
        <p class="text-2xl font-semibold tabular-nums" :class="t.alert ? 'text-danger' : ''">{{ t.value }}</p>
      </RouterLink>
    </div>

    <div class="grid gap-4 xl:grid-cols-3">
      <Section hid="h-usage" title="Host usage (last hour, 5 s samples)" card class="xl:col-span-2">
        <template v-if="last" #badges>
          <span class="ml-auto flex gap-4 text-xs text-muted tabular-nums">
            <span>CPU {{ last.cpu.toFixed(1) }} %</span>
            <span>RAM {{ fmtBytes(last.ram_used) }} / {{ fmtBytes(last.ram_total) }}</span>
          </span>
        </template>
        <CpuRamChart v-if="stats.length" :samples="stats" />
        <p v-else class="py-16 text-center text-muted">The first sample arrives within 5 seconds of server start.</p>
      </Section>

      <div class="grid content-start gap-4 lg:grid-cols-2 xl:grid-cols-1">
        <Section hid="h-disk" title="Disk (data directory)" card class="mt-0">
          <div v-if="last" class="space-y-2">
            <!-- one reading, "5.9 GiB free of 16 GiB", not two values at opposite ends -->
            <p class="tabular-nums">
              <span class="font-semibold">{{ fmtBytes(last.disk_free) }}</span>
              <span class="text-muted"> free of {{ fmtBytes(last.disk_total) }}</span>
            </p>
            <ProgressBar :value="1 - last.disk_free / last.disk_total" label="Disk used" :danger="last.disk_free / last.disk_total <= 0.1" />
          </div>
        </Section>
        <Section hid="h-sched" title="Scheduler" card class="mt-0">
          <div v-if="system" class="space-y-3">
            <div v-for="(limit, kind) in system.scheduler.limits" :key="kind" class="space-y-1">
              <p class="flex justify-between gap-2">
                <span class="capitalize">{{ kind }}</span>
                <span class="tabular-nums">{{ system.scheduler.running[kind] ?? 0 }} / {{ limit }} running</span>
              </p>
              <ProgressBar :value="(system.scheduler.running[kind] ?? 0) / limit" :label="`${kind} slots in use`" />
            </div>
            <p class="text-muted">{{ system.scheduler.queued.length }} waiting in queue</p>
            <ul v-if="system.scheduler.queued.length" class="list -mx-4 -mb-4 border-t border-line">
              <li v-for="q in system.scheduler.queued.slice(0, 5)" :key="q.profile_id" class="min-h-0 flex-col items-start gap-0 py-1.5">
                <span class="font-medium">{{ profileName(q.profile_id) }}</span>
                <span class="text-xs text-muted">{{ q.waiting ?? 'waiting for a slot' }}</span>
              </li>
            </ul>
          </div>
        </Section>
      </div>
    </div>

    <Section hid="h-audit" title="Recent events" card>
      <template #actions>
        <RouterLink :to="{ name: 'jobs' }" class="btn btn-text btn-sm">All events</RouterLink>
      </template>
      <div class="-mx-4 -mb-4 overflow-x-auto">
        <table class="tbl">
          <thead>
            <tr><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Outcome</th></tr>
          </thead>
          <tbody>
            <tr v-for="e in events.slice(0, 10)" :key="e.id">
              <td class="whitespace-nowrap">{{ fmtTime(e.ts) }}</td>
              <td>{{ e.actor }}</td>
              <td class="font-mono text-xs">{{ e.action }}</td>
              <td class="max-w-80">
                <span class="flex min-w-0 items-baseline gap-1">
                  <span class="shrink-0">{{ e.target_type }}</span>
                  <TruncText
                    v-if="e.target_id"
                    :text="e.target_type === 'profile' ? profileName(e.target_id) : e.target_id"
                    :mode="e.target_type === 'profile' && profiles.byId.has(e.target_id) ? 'end' : 'middle'"
                    copy
                  />
                </span>
              </td>
              <td><StatusBadge :status="e.outcome" /></td>
            </tr>
            <tr v-if="!events.length"><td colspan="5"><EmptyState icon="history" title="No events yet" /></td></tr>
          </tbody>
        </table>
      </div>
    </Section>
  </div>
</template>
