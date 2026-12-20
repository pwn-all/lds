<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api/client'
import type { BrowserDiagnostics } from '../api/types'
import EmptyState from '../components/EmptyState.vue'
import Field from '../components/Field.vue'
import Icon from '../components/Icon.vue'
import PageHeader from '../components/PageHeader.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { useProfiles } from '../stores/profiles'
import { useUi } from '../stores/ui'
import { downloadJson } from '../util'
import BrowserReport from './diagnostics/BrowserReport.vue'

const props = defineProps<{ id: string }>()
const store = useProfiles()
const ui = useUi()
const profile = computed(() => store.byId.get(props.id))
const stun = ref('')
const camera = ref(false)
const busy = ref(false)
const report = ref<BrowserDiagnostics | null>(null)

async function run(): Promise<void> {
  const asked = props.id
  busy.value = true
  try {
    const row = await api<BrowserDiagnostics>(store.path(asked, '/diagnostics'), {
      method: 'POST',
      query: { stun: stun.value.trim() || null, camera: camera.value },
    })
    if (asked !== props.id) return
    report.value = row
  } catch (e) {
    if (asked !== props.id) return
    ui.error(e, 'Diagnostics failed')
  } finally {
    busy.value = false
  }
}

async function start(): Promise<void> {
  try {
    await store.start(props.id)
  } catch (e) {
    ui.error(e, 'Start failed')
  }
}

watch(() => props.id, () => {
  report.value = null
  if (!profile.value) store.load().catch((e: unknown) => ui.error(e, 'Could not load profiles'))
})
onMounted(() => {
  if (!profile.value) store.load().catch((e: unknown) => ui.error(e, 'Could not load profiles'))
})
</script>

<template>
  <div class="page space-y-4">
    <PageHeader
      :title="`Diagnostics — ${profile?.name ?? id}`"
      subtitle="What pages inside this profile actually observe, compared with its configuration"
      :back="{ label: 'Profiles', to: { name: 'profiles' } }"
    >
      <template v-if="profile" #meta><StatusBadge :status="profile.status" :reason="profile.status_reason" /></template>
      <button v-if="report" type="button" class="btn btn-text" @click="downloadJson(`lds-diagnostics-${id}.json`, report)">
        <Icon name="download" />Export JSON
      </button>
      <!-- while the profile is stopped this button is also the reason Run diagnostics is disabled -->
      <button v-if="profile && profile.status !== 'RUNNING'" type="button" class="btn" @click="start"><Icon name="play" />Start profile first</button>
      <button class="btn btn-primary" form="diag-form" :disabled="busy || profile?.status !== 'RUNNING'">
        {{ busy ? 'Running… (up to 45 s)' : 'Run diagnostics' }}
      </button>
    </PageHeader>

    <form id="diag-form" class="card flex flex-wrap items-start gap-x-6 gap-y-3 p-4" @submit.prevent="run">
      <Field label="STUN server (host:port)" hint="Empty: Settings → Diagnostics" class="w-72">
        <input v-model="stun" class="input font-mono" placeholder="stun.example.org:3478" />
      </Field>
      <label class="opt-label mt-6"><input v-model="camera" type="checkbox" class="switch" /> Probe camera</label>
    </form>

    <div v-if="report" class="card p-4"><BrowserReport :report="report" /></div>
    <div v-else class="card">
      <EmptyState icon="stethoscope" title="Not tested yet." />
    </div>
  </div>
</template>
