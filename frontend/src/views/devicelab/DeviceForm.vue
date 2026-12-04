<script setup lang="ts">
import { ref } from 'vue'
import { api, ApiError } from '../../api/client'
import type { LabDevice, LabDeviceBody } from '../../api/types'
import Field from '../../components/Field.vue'
import Modal from '../../components/Modal.vue'
import { provideFieldErrors } from '../../components/fieldErrors'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'
import { DEVICE_TYPES, PLATFORMS } from './lab'

const props = defineProps<{ device?: LabDevice }>()
const emit = defineEmits<{ close: [] }>()
const ui = useUi()
const lab = useDeviceLab()
const d = ref<LabDeviceBody>({
  name: props.device?.name ?? '',
  device_type: props.device?.device_type ?? 'desktop',
  platform: props.device?.platform ?? 'windows',
  description: props.device?.description ?? '',
})
const errors = ref<Record<string, string>>({})
const busy = ref(false)
const setInvalid = provideFieldErrors(errors)

async function save(): Promise<void> {
  busy.value = true
  errors.value = {}
  try {
    const path = props.device ? `device-lab/devices/${encodeURIComponent(props.device.id)}` : 'device-lab/devices'
    await api<LabDevice>(path, { method: props.device ? 'PATCH' : 'POST', body: d.value })
    await lab.loadDevices()
    ui.toast({ kind: 'success', title: `Device ${d.value.name} saved` })
    emit('close')
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) setInvalid(e)
    ui.error(e, 'Device not saved')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :title="device ? `Edit device — ${device.name}` : 'New device'" size="sm" @close="emit('close')">
    <form id="lab-device-form" class="space-y-3" @submit.prevent="save">
      <p v-if="errors['']" class="text-xs text-danger" role="alert">{{ errors[''] }}</p>
      <Field label="Name" path="name">
        <input v-model="d.name" class="input" maxlength="128" required autofocus />
      </Field>
      <div class="grid grid-cols-2 gap-3">
        <Field label="Type" path="device_type">
          <select v-model="d.device_type" class="input">
            <option v-for="t in DEVICE_TYPES" :key="t" :value="t">{{ t }}</option>
          </select>
        </Field>
        <Field label="Platform" path="platform" hint="What you say it is; snapshots record what the browser reports">
          <select v-model="d.platform" class="input">
            <option v-for="p in PLATFORMS" :key="p" :value="p">{{ p }}</option>
          </select>
        </Field>
      </div>
      <Field label="Description" path="description">
        <textarea v-model="d.description" class="input" rows="3" maxlength="4000" />
      </Field>
    </form>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="lab-device-form" :disabled="busy">{{ device ? 'Save' : 'Create device' }}</button>
    </template>
  </Modal>
</template>
