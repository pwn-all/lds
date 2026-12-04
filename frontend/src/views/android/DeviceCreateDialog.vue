<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, ApiError } from '../../api/client'
import type { AndroidDevice, AndroidSdk, AndroidSpec } from '../../api/types'
import Field from '../../components/Field.vue'
import Modal from '../../components/Modal.vue'
import NumInput from '../../components/NumInput.vue'
import Section from '../../components/Section.vue'
import { provideFieldErrors } from '../../components/fieldErrors'
import { useCatalog } from '../../stores/catalog'
import { useUi } from '../../stores/ui'

defineProps<{ sdk: AndroidSdk | null }>()
const emit = defineEmits<{ close: []; created: [AndroidDevice] }>()
const ui = useUi()
const catalog = useCatalog()
const errors = ref<Record<string, string>>({})
const busy = ref(false)
provideFieldErrors(errors)

const templates = computed(() => catalog.templates.filter((t) => t.backend === 'android_avd'))
const cameras = computed(() => catalog.cameras.filter((c) => c.backend === 'v4l2loopback' || c.backend === 'host_device'))
const networks = computed(() => catalog.networks.filter((n) => n.kind === 'direct' || n.kind === 'http'))

const name = ref('')
const mode = ref<'template' | 'custom'>('template')
const templateId = ref('')
const cameraId = ref<string | null>(null)
const networkId = ref<string | null>(null)
const spec = ref<AndroidSpec>({
  device: 'pixel_7',
  api_level: 34,
  variant: 'google_apis',
  abi: 'x86_64',
  ram_mb: 4096,
  cores: 4,
  screen: null,
  sdcard_mb: 512,
})
const screen = ref<{ width: number | null; height: number | null; density: number | null }>({ width: null, height: null, density: null })

function useImage(pkg: string): void {
  const [, api_dir, variant, abi] = pkg.split(';')
  if (!api_dir || !variant || !abi) return
  spec.value.api_level = Number(api_dir.replace('android-', ''))
  spec.value.variant = variant
  spec.value.abi = abi as AndroidSpec['abi']
}

async function create(): Promise<void> {
  busy.value = true
  errors.value = {}
  const sc = screen.value
  const body = {
    name: name.value.trim(),
    camera_id: cameraId.value,
    network_id: networkId.value,
    ...(mode.value === 'template'
      ? { template_id: templateId.value }
      : { spec: { ...spec.value, screen: sc.width || sc.height || sc.density ? sc : null } }),
  }
  try {
    const d = await api<AndroidDevice>('devices', { method: 'POST', body })
    ui.toast({ kind: 'success', title: `Device ${d.name} created`, message: `AVD ${d.avd_name}` })
    emit('created', d)
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) errors.value = e.fieldErrors
    ui.error(e, 'Device not created')
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  Promise.all([catalog.loadTemplates(), catalog.loadCameras(), catalog.loadNetworks()])
    .then(() => (templateId.value ||= templates.value[0]?.id ?? ''))
    .catch((e: unknown) => ui.error(e, 'Could not load templates'))
})
</script>

<template>
  <Modal title="New Android device" size="md" @close="emit('close')">
    <form id="device-form" class="space-y-6" @submit.prevent="create">
      <Field label="Name" path="name"><input v-model="name" class="input" maxlength="128" required autofocus /></Field>

      <Section hid="h-android-hw" title="Hardware" :level="3">
        <div class="space-y-4">
          <fieldset class="seg">
            <legend class="sr-only">Hardware from</legend>
            <label><input v-model="mode" type="radio" value="template" /><span>From an AVD template</span></label>
            <label><input v-model="mode" type="radio" value="custom" /><span>Custom spec</span></label>
          </fieldset>
          <Field v-if="mode === 'template'" label="Template" path="template_id" :hint="templates.length ? undefined : 'No android_avd templates; use a custom spec.'">
            <select v-model="templateId" class="input" required>
              <option v-for="t in templates" :key="t.id" :value="t.id">{{ t.name }}</option>
            </select>
          </Field>
          <div v-else class="grid gap-4 sm:grid-cols-4">
            <Field label="Device profile (avdmanager id)" path="spec.device" class="sm:col-span-2">
              <input v-model.trim="spec.device" class="input font-mono" required pattern="[A-Za-z0-9_.\-]{1,64}" />
            </Field>
            <Field label="API level" path="spec.api_level"><input v-model.number="spec.api_level" class="input" type="number" min="21" max="40" required /></Field>
            <Field label="ABI" path="spec.abi">
              <select v-model="spec.abi" class="input"><option>x86_64</option><option>x86</option><option>arm64-v8a</option></select>
            </Field>
            <Field label="Variant" path="spec.variant" class="sm:col-span-2"><input v-model.trim="spec.variant" class="input font-mono" required /></Field>
            <Field label="RAM (MiB)" path="spec.ram_mb"><input v-model.number="spec.ram_mb" class="input" type="number" min="1024" max="65536" required /></Field>
            <Field label="CPU cores" path="spec.cores"><input v-model.number="spec.cores" class="input" type="number" min="1" max="32" required /></Field>
            <Field label="Screen width (px)" path="spec.screen"><NumInput v-model="screen.width" :min="240" :max="8192" :step="1" placeholder="device default" /></Field>
            <Field label="Screen height (px)" path="spec.screen"><NumInput v-model="screen.height" :min="240" :max="8192" :step="1" placeholder="device default" /></Field>
            <Field label="Density (dpi)" path="spec.screen"><NumInput v-model="screen.density" :min="120" :max="800" :step="1" placeholder="device default" /></Field>
            <Field label="SD card (MiB)" path="spec.sdcard_mb"><input v-model.number="spec.sdcard_mb" class="input" type="number" min="0" max="65536" required /></Field>
            <div v-if="sdk?.system_images?.length" class="flex flex-wrap items-center gap-1.5 text-xs sm:col-span-4">
              Installed images:
              <button v-for="i in sdk.system_images" :key="i.package" type="button" class="chip font-mono" @click="useImage(i.package)">
                {{ i.package.replace('system-images;', '') }}
              </button>
            </div>
          </div>
        </div>
      </Section>

      <div class="grid gap-4 sm:grid-cols-2">
        <Field label="Camera (optional)" path="camera_id" help="The emulator maps V4L2 devices only: v4l2loopback or host cameras." caveat="File-backed Chromium fake cameras cannot be bridged.">
          <select v-model="cameraId" class="input">
            <option :value="null">Emulator default (emulated scene)</option>
            <option v-for="c in cameras" :key="c.id" :value="c.id">{{ c.name }} — {{ c.backend }}</option>
          </select>
        </Field>
        <Field label="Network (optional)" path="network_id" help="The emulator supports a direct connection or an HTTP proxy (-http-proxy) only." caveat="SOCKS, SSH and VPN networks are not wired to it.">
          <select v-model="networkId" class="input">
            <option :value="null">Host network</option>
            <option v-for="n in networks" :key="n.id" :value="n.id">{{ n.name }} — {{ n.kind }}</option>
          </select>
        </Field>
      </div>
    </form>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="device-form" :disabled="busy">{{ busy ? 'Creating AVD…' : 'Create device' }}</button>
    </template>
  </Modal>
</template>
