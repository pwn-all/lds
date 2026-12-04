<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api, ApiError } from '../../api/client'
import type { LabProfile } from '../../api/types'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import Modal from '../../components/Modal.vue'
import PageHeader from '../../components/PageHeader.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import { provideFieldErrors } from '../../components/fieldErrors'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'
import { fmtTime } from '../../util'
import { exportHref } from './lab'

const lab = useDeviceLab()
const ui = useUi()
const router = useRouter()
const archived = ref(false)
const rows = computed(() => lab.profiles.filter((p) => archived.value || !p.archived_at))
const adapters = (p: LabProfile) => Object.entries(p.enabled_adapters).filter(([, on]) => on).map(([k]) => k)

const creating = ref(false)
const draft = ref({ name: '', source_snapshot_id: '', description: '' })
const errors = ref<Record<string, string>>({})
const busy = ref(false)
const setInvalid = provideFieldErrors(errors)

function openNew(): void {
  draft.value = { name: '', source_snapshot_id: lab.snapshots.at(-1)?.id ?? '', description: '' }
  errors.value = {}
  creating.value = true
}

async function create(): Promise<void> {
  busy.value = true
  errors.value = {}
  try {
    const p = await api<LabProfile>('device-lab/profiles', { method: 'POST', body: draft.value })
    await lab.loadProfiles()
    creating.value = false
    void router.push({ name: 'lab-profile', params: { id: p.id } })
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) setInvalid(e)
    ui.error(e, 'Profile not created')
  } finally {
    busy.value = false
  }
}

async function act(p: LabProfile, what: 'duplicate' | 'archive' | 'restore'): Promise<void> {
  try {
    const id = encodeURIComponent(p.id)
    if (what === 'duplicate') await api(`device-lab/profiles/${id}/duplicate`, { method: 'POST' })
    else await api(`device-lab/profiles/${id}`, { method: 'PATCH', body: { archived: what === 'archive' } })
    await lab.loadProfiles()
  } catch (e) {
    ui.error(e, `Could not ${what} ${p.name}`)
  }
}

async function remove(p: LabProfile): Promise<void> {
  const ok = await ui.confirm({
    title: `Delete configuration profile ${p.name}?`,
    message: 'Its snapshots stay. Sessions keep their frozen copy of the profile.',
    confirmLabel: 'Delete',
    danger: true,
  })
  if (!ok) return
  try {
    await api(`device-lab/profiles/${encodeURIComponent(p.id)}`, { method: 'DELETE' })
    await lab.loadAll()
  } catch (e) {
    ui.error(e, 'Profile not deleted')
  }
}
</script>

<template>
  <div class="space-y-4">
    <PageHeader title="Configuration Profiles" subtitle="Settings applied on top of a snapshot; the snapshot itself never changes">
      <label class="opt-label text-xs"><input v-model="archived" type="checkbox" /> Show archived</label>
      <button class="btn btn-primary" :disabled="!lab.snapshots.length" @click="openNew"><Icon name="plus" />New profile</button>
      <span v-if="lab.devicesLoaded && !lab.devices.some((d) => d.snapshot_count)" class="hint mt-0 w-full text-right">Save a snapshot first</span>
    </PageHeader>
    <div class="card overflow-x-auto">
      <table v-if="rows.length" class="tbl">
        <thead>
          <tr><th>Name</th><th>Source snapshot</th><th>Version</th><th>Adapters</th><th>Validation</th><th>Updated</th><th><span class="sr-only">Actions</span></th></tr>
        </thead>
        <tbody>
          <tr v-for="p in rows" :key="p.id">
            <td>
              <RouterLink class="row-link" :to="{ name: 'lab-profile', params: { id: p.id } }">{{ p.name }}</RouterLink>
              <span v-if="p.composite" class="chip-caveat ml-1.5"><Icon name="alert-triangle" :size="14" />composite — not one physical device</span>
              <span v-if="p.archived_at" class="chip ml-1.5">archived</span>
            </td>
            <td class="text-xs">{{ lab.snapshotLabel(p.source_snapshot_id) }}</td>
            <td>v{{ p.profile_version }}</td>
            <td>
              <span class="flex flex-wrap gap-1"><span v-for="a in adapters(p)" :key="a" class="chip">{{ a }}</span></span>
            </td>
            <td><StatusBadge :status="p.validation_status" /></td>
            <td class="whitespace-nowrap">{{ fmtTime(p.updated_at) }}</td>
            <td>
              <div class="flex flex-wrap justify-end">
                <button class="btn btn-sm btn-text" :aria-label="`Duplicate ${p.name}`" @click="act(p, 'duplicate')">Duplicate</button>
                <button class="btn btn-sm btn-text" :aria-label="`${p.archived_at ? 'Restore' : 'Archive'} ${p.name}`" @click="act(p, p.archived_at ? 'restore' : 'archive')">
                  {{ p.archived_at ? 'Restore' : 'Archive' }}
                </button>
                <a class="btn btn-sm btn-text" :href="exportHref('profile', p.id)" download :aria-label="`Export ${p.name}`">Export</a>
                <button class="btn btn-sm btn-text danger" :aria-label="`Delete ${p.name}`" @click="remove(p)">Delete</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else class="empty">
        <span class="empty-icon"><Icon name="flask-conical" :size="20" /></span>
        <p class="text-sm font-semibold">No configuration profiles. Create one from a snapshot.</p>
      </div>
    </div>

    <Modal v-if="creating" title="New configuration profile" size="sm" @close="creating = false">
      <form id="lab-profile-form" class="space-y-3" @submit.prevent="create">
        <p v-if="errors['']" class="text-xs text-danger" role="alert">{{ errors[''] }}</p>
        <Field label="Name" path="name">
          <input v-model="draft.name" class="input" maxlength="128" required autofocus />
        </Field>
        <Field label="Source snapshot" path="source_snapshot_id" hint="Device values come from it; your settings are stored apart">
          <select v-model="draft.source_snapshot_id" class="input" required>
            <option v-for="s in lab.snapshots" :key="s.id" :value="s.id">{{ lab.snapshotLabel(s.id) }} ({{ s.validation_status }})</option>
          </select>
        </Field>
        <Field label="Description" path="description">
          <textarea v-model="draft.description" class="input" rows="2" maxlength="4000" />
        </Field>
      </form>
      <template #footer>
        <button class="btn btn-text" @click="creating = false">Cancel</button>
        <button class="btn btn-primary" form="lab-profile-form" :disabled="busy">Create profile</button>
      </template>
    </Modal>
  </div>
</template>
