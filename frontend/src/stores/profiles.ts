import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'
import { api } from '../api/client'
import { onEvent } from '../api/events'
import type { Profile, ProfileGroup } from '../api/types'
import { useUi } from './ui'

const ACTIVE = new Set(['VALIDATING', 'QUEUED', 'STARTING', 'RUNNING', 'STOPPING'])

export function isActive(p: Pick<Profile, 'status'>): boolean {
  return ACTIVE.has(p.status)
}

export const useProfiles = defineStore('profiles', () => {
  // shallowRef + immutable updates: 1000+ rows without a deep reactive proxy per field.
  const items = shallowRef<Profile[]>([])
  const total = ref(0)
  const loading = ref(false)
  const archived = ref(false)
  const query = ref('')
  const groups = ref<ProfileGroup[]>([])
  const byId = computed(() => new Map(items.value.map((p) => [p.id, p])))

  async function load(): Promise<void> {
    loading.value = true
    try {
      const r = await api<{ items: Profile[]; total: number }>('profiles', {
        query: { archived: archived.value, limit: 5000 },
      })
      items.value = r.items
      total.value = r.total
    } finally {
      loading.value = false
    }
  }

  async function loadGroups(): Promise<void> {
    groups.value = await api<ProfileGroup[]>('profiles/groups')
  }

  function upsert(p: Profile): void {
    const belongs = (p.archived_at !== null) === archived.value
    const rest = items.value.filter((x) => x.id !== p.id)
    if (!belongs) {
      if (rest.length !== items.value.length) items.value = rest
      return
    }
    const i = items.value.findIndex((x) => x.id === p.id)
    items.value = i < 0 ? [...rest, p].sort((a, b) => a.name.localeCompare(b.name)) : items.value.with(i, p)
  }

  function patch(id: string, fields: Partial<Profile>): void {
    const i = items.value.findIndex((x) => x.id === id)
    const cur = items.value[i]
    if (cur) items.value = items.value.with(i, { ...cur, ...fields })
  }

  // created/updated events carry only the id: fetch changed rows in batches; a bulk job touching
  // many profiles triggers one list reload instead of hundreds of GETs.
  const pending = new Set<string>()
  let flushTimer: ReturnType<typeof setTimeout> | undefined
  function refetch(id: string): void {
    pending.add(id)
    clearTimeout(flushTimer)
    flushTimer = setTimeout(flush, 250)
  }
  async function flush(): Promise<void> {
    const ids = [...pending]
    pending.clear()
    if (ids.length > 20) return load()
    for (const id of ids) {
      try {
        upsert(await api<Profile>(`profiles/${encodeURIComponent(id)}`))
      } catch {
        // deleted meanwhile; its delete event removes it
      }
    }
  }

  onEvent((e) => {
    switch (e.type) {
      case 'profile.status':
        patch(e.id, { status: e.status, status_reason: e.reason })
        break
      case 'profile.queued':
        patch(e.id, { status_reason: e.reason })
        break
      case 'profile.created':
      case 'profile.updated':
        refetch(e.id)
        break
      case 'profile.deleted':
        items.value = items.value.filter((p) => p.id !== e.id)
        break
      case 'profile.error':
        useUi().toast({ kind: 'error', title: `Profile ${byId.value.get(e.id)?.name ?? e.id}`, message: e.message })
        break
      case 'ws.resync':
        void load()
        break
    }
  })

  const path = (id: string, action = ''): string => `profiles/${encodeURIComponent(id)}${action}`

  /** A profile with a password asks for it: its data is opened at start and encrypted again at stop. */
  async function start(id: string): Promise<void> {
    let body: { password: string } | undefined
    if (byId.value.get(id)?.data_encrypted) {
      const input = { label: 'Password', value: '', autocomplete: 'current-password' as const }
      const ok = await useUi().confirm({
        title: `Start ${byId.value.get(id)?.name ?? 'profile'}`,
        message: 'This profile\'s browser data is encrypted with its password while it is closed.',
        confirmLabel: 'Start',
        inputs: [input],
      })
      if (!ok) return
      body = { password: input.value }
    }
    upsert(await api<Profile>(path(id, '/start'), { method: 'POST', query: { wait: false }, body }))
  }
  /** Set (no password yet), change or remove the password that encrypts the profile's data. */
  async function changePassword(id: string, action: 'set' | 'change' | 'remove'): Promise<boolean> {
    const field = (label: string, autocomplete: 'current-password' | 'new-password') => ({ label, value: '', autocomplete })
    const current = action === 'set' ? null : field('Current password', 'current-password')
    const next = action === 'remove' ? null : field('New password (at least 8 characters)', 'new-password')
    const again = action === 'remove' ? null : field('Repeat the new password', 'new-password')
    const ui = useUi()
    const ok = await ui.confirm({
      title: { set: 'Set a password', change: 'Change the password', remove: 'Remove the password' }[action],
      message: {
        set: 'The browser data (cookies, saved logins, site storage, client certificates) is encrypted while the profile is closed and opened with this password at every start. There is no recovery: without the password the data is lost. Snapshots and exports made before keep their own protection.',
        change: 'The data is encrypted again under a new key: an older copy of the LDS database with the old password no longer opens it.',
        remove: 'The browser data is decrypted and stays unencrypted on disk.',
      }[action],
      confirmLabel: { set: 'Set password', change: 'Change password', remove: 'Remove password' }[action],
      danger: action === 'remove',
      inputs: [current, next, again].filter((f) => f !== null),
    })
    if (!ok) return false
    if (next && next.value !== again?.value) {
      ui.toast({ kind: 'error', title: 'The new passwords differ' })
      return false
    }
    const body = { password: current?.value ?? null, new_password: next?.value ?? null }
    upsert(await api<Profile>(path(id, '/password'), { method: 'POST', body }))
    return true
  }
  async function stop(id: string): Promise<void> {
    upsert(await api<Profile>(path(id, '/stop'), { method: 'POST', query: { wait: false } }))
  }
  async function remove(id: string, deleteBackups = false): Promise<void> {
    await api(path(id), { method: 'DELETE', query: { delete_backups: deleteBackups } })
    items.value = items.value.filter((p) => p.id !== id)
  }
  async function setArchived(id: string, value: boolean): Promise<void> {
    upsert(await api<Profile>(path(id, value ? '/archive' : '/unarchive'), { method: 'POST' }))
  }

  return {
    items,
    total,
    loading,
    archived,
    query,
    groups,
    byId,
    load,
    loadGroups,
    upsert,
    start,
    changePassword,
    stop,
    remove,
    setArchived,
    path,
  }
})
