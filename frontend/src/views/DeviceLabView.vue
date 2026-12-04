<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api, formData } from '../api/client'
import type { DeviceTemplate } from '../api/types'
import Icon from '../components/Icon.vue'
import InfoTip from '../components/InfoTip.vue'
import PageHeader from '../components/PageHeader.vue'
import Section from '../components/Section.vue'
import TruncText from '../components/TruncText.vue'
import { useCatalog } from '../stores/catalog'
import { useUi } from '../stores/ui'

const catalog = useCatalog()
const ui = useUi()
const router = useRouter()
const fileInput = ref<HTMLInputElement>()
const importing = ref(false)

const KIND_LABEL: Record<string, string> = {
  desktop: 'Desktop',
  android_phone: 'Android phone',
  android_tablet: 'Android tablet',
  tablet: 'Tablet',
  ios_preset: 'iOS UA on Chromium (compatibility presets)',
  custom: 'Custom',
}
const groups = computed(() => {
  const m = new Map<string, DeviceTemplate[]>()
  for (const t of catalog.templates) m.set(t.kind, [...(m.get(t.kind) ?? []), t])
  return [...m].map(([kind, list]) => ({ kind, label: KIND_LABEL[kind] ?? kind, list }))
})

function summary(t: DeviceTemplate): [string, string][] {
  const e = t.data.environment
  const a = t.data.android
  const rows: [string, string][] = []
  if (a) rows.push(['AVD', `${a.device}, API ${a.api_level}, ${a.abi}, ${a.cores} cores, ${a.ram_mb} MiB`])
  if (!e) return rows
  if (e.viewport) rows.push(['Viewport', `${e.viewport.width}×${e.viewport.height}`])
  if (e.screen) rows.push(['Screen', `${e.screen.width}×${e.screen.height}`])
  if (e.device_scale_factor) rows.push(['DPR', String(e.device_scale_factor)])
  if (e.platform) rows.push(['Platform', e.platform])
  rows.push(['Input', `${e.mobile ? 'mobile' : 'desktop'}${e.touch ? ', touch' : ''}`])
  if (e.languages?.length) rows.push(['Languages', e.languages.join(', ')])
  if (e.user_agent) rows.push(['UA', e.user_agent])
  return rows
}

async function importFile(): Promise<void> {
  const file = fileInput.value?.files?.[0]
  if (!file) return
  importing.value = true
  try {
    const t = await api<DeviceTemplate>('device-templates/import', { method: 'POST', body: formData(file) })
    ui.toast({ kind: 'success', title: `Imported template ${t.name}` })
    await catalog.loadTemplates()
  } catch (e) {
    ui.error(e, `Could not import ${file.name}`)
  } finally {
    importing.value = false
    if (fileInput.value) fileInput.value.value = ''
  }
}

async function remove(t: DeviceTemplate): Promise<void> {
  if (!(await ui.confirm({ title: `Delete template ${t.name}?`, message: 'Profiles created from it keep their settings.', confirmLabel: 'Delete', danger: true }))) return
  try {
    await api(`device-templates/${encodeURIComponent(t.id)}`, { method: 'DELETE' })
    await catalog.loadTemplates()
  } catch (e) {
    ui.error(e, 'Template not deleted')
  }
}

function createProfile(t: DeviceTemplate): void {
  void router.push({ name: 'profiles', query: { new: '1', template: t.id } })
}

onMounted(() => catalog.loadTemplates().catch((e: unknown) => ui.error(e, 'Could not load templates')))
</script>

<template>
  <div class="page space-y-6">
    <PageHeader title="Device Templates" subtitle="Device templates: what a profile's browser environment starts from">
      <input ref="fileInput" type="file" accept=".yaml,.yml,.json" class="sr-only" tabindex="-1" aria-label="Template file" @change="importFile" />
      <button class="btn btn-primary" :disabled="importing" @click="fileInput?.click()"><Icon name="upload" />{{ importing ? 'Importing…' : 'Import YAML/JSON…' }}</button>
    </PageHeader>

    <Section v-for="g in groups" :key="g.kind" :hid="`kind-${g.kind}`" :title="g.label">
      <ul class="card list">
        <li v-for="t in g.list" :key="t.id" class="!items-start">
          <div class="min-w-0 flex-1 space-y-1">
            <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
              <h3 class="text-sm font-semibold">{{ t.name }}</h3>
              <span v-if="t.builtin" class="chip">built-in</span>
              <!-- the chip is the caveat's trigger (one triangle, as in the profile editor) -->
              <InfoTip v-if="t.compatibility.compatibility_preset" kind="warn" label="Compatibility preset" trigger-class="chip-caveat">
                <template #trigger><Icon name="alert-triangle" :size="14" />Compatibility preset</template>
                Compatibility preset — not a real {{ t.os === 'ios' ? 'iOS/WebKit' : t.os === 'android' ? 'Android WebView' : 'device' }} runtime
              </InfoTip>
            </div>
            <p class="text-xs text-muted">{{ t.compatibility.backend_label ?? t.backend }} · OS: {{ t.os }}</p>
            <p v-if="t.data.description" class="text-xs">{{ t.data.description }}</p>
            <dl class="flex flex-wrap gap-x-4 gap-y-0.5 text-xs">
              <div v-for="[k, v] in summary(t)" :key="k" class="flex min-w-0 max-w-full gap-1.5">
                <dt class="text-muted">{{ k }}</dt>
                <dd class="min-w-0">
                  <TruncText v-if="k === 'UA'" :text="v" mono copy />
                  <template v-else>{{ v }}</template>
                </dd>
              </div>
            </dl>
          </div>
          <div class="flex shrink-0 gap-1">
            <button class="btn btn-sm btn-tonal" @click="createProfile(t)">Create profile</button>
            <button v-if="!t.builtin" class="btn btn-sm btn-text danger" :aria-label="`Delete template ${t.name}`" @click="remove(t)">Delete</button>
          </div>
        </li>
      </ul>
    </Section>
    <p v-if="!catalog.templates.length" class="text-muted">No templates.</p>
  </div>
</template>
