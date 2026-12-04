<script setup lang="ts">
// Emulator console features (POST devices/{id}/control); one small form per feature.
import { ref } from 'vue'
import { api } from '../../api/client'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import NumInput from '../../components/NumInput.vue'
import { useUi } from '../../stores/ui'

const props = defineProps<{ deviceId: string }>()
const ui = useUi()
const busy = ref(false)

const geo = ref({ latitude: 52.52, longitude: 13.405, altitude: null as number | null })
const sensor = ref({ name: 'acceleration', x: 0, y: 9.81, z: 0 })
const battery = ref({ capacity: 80, ac: true, status: 'charging' })
const net = ref({ speed: 'full', delay: 'none' })
const sms = ref({ from: '+15550100', text: 'Test message' })
const call = ref({ number: '+15550100', action: 'call' })

const SENSORS = ['acceleration', 'gyroscope', 'magnetic-field', 'orientation']
const SPEEDS = ['gsm', 'hscsd', 'gprs', 'edge', 'umts', 'hsdpa', 'lte', 'evdo', '5g', 'full']
const DELAYS = ['gsm', 'edge', 'umts', 'none']

async function apply(label: string, body: Record<string, unknown>): Promise<void> {
  busy.value = true
  try {
    await api(`devices/${encodeURIComponent(props.deviceId)}/control`, { method: 'POST', body })
    ui.toast({ kind: 'success', title: `${label} applied` })
  } catch (e) {
    ui.error(e, `${label} failed`)
  } finally {
    busy.value = false
  }
}

const sendGeo = () =>
  apply('Location', { geo: { latitude: geo.value.latitude, longitude: geo.value.longitude, ...(geo.value.altitude !== null ? { altitude: geo.value.altitude } : {}) } })
const sendSensor = () => apply('Sensor', { sensors: { [sensor.value.name]: [sensor.value.x, sensor.value.y, sensor.value.z] } })
</script>

<template>
  <fieldset :disabled="busy" class="grid gap-x-8 gap-y-6 md:grid-cols-2">
    <form class="space-y-3" @submit.prevent="sendGeo">
      <h4 class="text-sm font-semibold">GPS location</h4>
      <div class="grid grid-cols-3 gap-3">
        <Field label="Latitude"><input v-model.number="geo.latitude" class="input" type="number" step="any" min="-90" max="90" required /></Field>
        <Field label="Longitude"><input v-model.number="geo.longitude" class="input" type="number" step="any" min="-180" max="180" required /></Field>
        <Field label="Altitude (m)"><NumInput v-model="geo.altitude" /></Field>
      </div>
      <button class="btn btn-tonal btn-sm">Set location</button>
    </form>

    <form class="space-y-3" @submit.prevent="sendSensor">
      <h4 class="text-sm font-semibold">Sensors (x : y : z)</h4>
      <div class="grid grid-cols-4 gap-3">
        <Field label="Sensor">
          <select v-model="sensor.name" class="input"><option v-for="s in SENSORS" :key="s">{{ s }}</option></select>
        </Field>
        <Field label="x"><input v-model.number="sensor.x" class="input" type="number" step="any" required /></Field>
        <Field label="y"><input v-model.number="sensor.y" class="input" type="number" step="any" required /></Field>
        <Field label="z"><input v-model.number="sensor.z" class="input" type="number" step="any" required /></Field>
      </div>
      <button class="btn btn-tonal btn-sm">Set sensor</button>
    </form>

    <form class="space-y-3" @submit.prevent="apply('Battery', { battery })">
      <h4 class="text-sm font-semibold">Battery</h4>
      <div class="grid grid-cols-3 items-end gap-3">
        <Field label="Capacity (%)"><input v-model.number="battery.capacity" class="input" type="number" min="0" max="100" required /></Field>
        <Field label="Status">
          <select v-model="battery.status" class="input">
            <option v-for="s in ['unknown', 'charging', 'discharging', 'not-charging', 'full']" :key="s">{{ s }}</option>
          </select>
        </Field>
        <label class="opt-label h-8"><input v-model="battery.ac" type="checkbox" class="switch" /> AC power</label>
      </div>
      <button class="btn btn-tonal btn-sm">Set battery</button>
    </form>

    <form class="space-y-3" @submit.prevent="apply('Network shaping', { network: net })">
      <h4 class="text-sm font-semibold">Network speed and delay</h4>
      <div class="grid grid-cols-2 gap-3">
        <Field label="Speed preset"><select v-model="net.speed" class="input"><option v-for="s in SPEEDS" :key="s">{{ s }}</option></select></Field>
        <Field label="Delay preset"><select v-model="net.delay" class="input"><option v-for="s in DELAYS" :key="s">{{ s }}</option></select></Field>
      </div>
      <button class="btn btn-tonal btn-sm">Apply shaping</button>
    </form>

    <form class="space-y-3" @submit.prevent="apply('Simulated SMS', { sms })">
      <div>
        <h4 class="text-sm font-semibold">SMS</h4>
        <p class="hint flex items-center gap-1"><Icon name="alert-triangle" :size="14" class="text-warn-icon" />Simulation for QA — no real network: the emulator injects the message.</p>
      </div>
      <div class="grid grid-cols-3 gap-3">
        <Field label="From"><input v-model.trim="sms.from" class="input" required /></Field>
        <Field label="Text" class="col-span-2"><input v-model="sms.text" class="input" maxlength="1000" required /></Field>
      </div>
      <button class="btn btn-tonal btn-sm">Send simulated SMS</button>
    </form>

    <form class="space-y-3" @submit.prevent="apply('Simulated call', { call })">
      <div>
        <h4 class="text-sm font-semibold">Phone call</h4>
        <p class="hint flex items-center gap-1"><Icon name="alert-triangle" :size="14" class="text-warn-icon" />Simulation for QA — no real network: no call is placed anywhere.</p>
      </div>
      <div class="grid grid-cols-2 gap-3">
        <Field label="Number"><input v-model.trim="call.number" class="input" required /></Field>
        <Field label="Action">
          <select v-model="call.action" class="input">
            <option value="call">incoming call</option><option value="accept">accept</option><option value="busy">busy</option>
            <option value="hold">hold</option><option value="cancel">hang up</option>
          </select>
        </Field>
      </div>
      <button class="btn btn-tonal btn-sm">Simulate</button>
    </form>
  </fieldset>
</template>
