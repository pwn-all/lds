<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { api, formData } from '../../api/client'
import Icon from '../../components/Icon.vue'
import { useUi } from '../../stores/ui'

const props = defineProps<{ deviceId: string }>()
const ui = useUi()
const apps = ref<string[]>([])
const all = ref(false)
const busy = ref(false)
const file = ref<HTMLInputElement>()
const base = () => `devices/${encodeURIComponent(props.deviceId)}/apps`

async function load(): Promise<void> {
  try {
    apps.value = await api<string[]>(base(), { query: { all_packages: all.value } })
  } catch (e) {
    ui.error(e, 'Could not list apps')
  }
}

async function run(label: string, fn: () => Promise<{ result: string }>): Promise<void> {
  busy.value = true
  try {
    const r = await fn()
    ui.toast({ kind: 'success', title: label, message: r.result })
    await load()
  } catch (e) {
    ui.error(e, `${label} failed`)
  } finally {
    busy.value = false
  }
}

function upload(): void {
  const f = file.value?.files?.[0]
  if (!f) return
  void run(`Install ${f.name}`, () => api(base(), { method: 'POST', body: formData(f) })).finally(() => {
    if (file.value) file.value.value = ''
  })
}

const action = (pkg: string, what: 'launch' | 'clear') =>
  run(`${what === 'launch' ? 'Launch' : 'Clear data of'} ${pkg}`, () => api(`${base()}/${encodeURIComponent(pkg)}/${what}`, { method: 'POST' }))

async function guarded(pkg: string, what: 'clear' | 'uninstall'): Promise<void> {
  const ok = await ui.confirm({
    title: what === 'clear' ? `Clear data of ${pkg}?` : `Uninstall ${pkg}?`,
    message: what === 'clear' ? 'All app data and settings on the device are erased.' : 'The app and its data are removed from the device.',
    confirmLabel: what === 'clear' ? 'Clear data' : 'Uninstall',
    danger: true,
  })
  if (!ok) return
  if (what === 'clear') await action(pkg, 'clear')
  else await run(`Uninstall ${pkg}`, () => api(`${base()}/${encodeURIComponent(pkg)}`, { method: 'DELETE' }))
}

watch(all, load)
onMounted(load)
</script>

<template>
  <div class="space-y-3">
    <div class="flex flex-wrap items-center gap-3">
      <input ref="file" type="file" accept=".apk" class="sr-only" tabindex="-1" aria-label="APK file" @change="upload" />
      <button class="btn btn-tonal" :disabled="busy" @click="file?.click()"><Icon name="upload" />Install APK…</button>
      <label class="opt-label"><input v-model="all" type="checkbox" /> Show system packages</label>
      <button class="btn btn-text btn-sm" @click="load"><Icon name="refresh-cw" />Refresh</button>
    </div>
    <table class="tbl">
      <thead><tr><th>Package</th><th /></tr></thead>
      <tbody>
        <tr v-for="p in apps" :key="p">
          <td class="font-mono text-xs">{{ p }}</td>
          <td class="text-right whitespace-nowrap">
            <button class="btn btn-text btn-sm" :disabled="busy" @click="action(p, 'launch')">Launch</button>
            <button class="btn btn-text btn-sm ml-1" :disabled="busy" @click="guarded(p, 'clear')">Clear data</button>
            <button class="btn btn-text btn-sm danger ml-1" :disabled="busy" @click="guarded(p, 'uninstall')">Uninstall</button>
          </td>
        </tr>
        <tr v-if="!apps.length"><td colspan="2" class="py-3 text-center text-muted">No apps</td></tr>
      </tbody>
    </table>
  </div>
</template>
