<script setup lang="ts">
import { ref } from 'vue'
import Field from '../../components/Field.vue'
import InfoTip from '../../components/InfoTip.vue'
import Modal from '../../components/Modal.vue'
import { useDeviceLab } from '../../stores/deviceLab'

// Calibration measures the control set at rate 1, then searches the CPU throttling rate that matches the target.
const emit = defineEmits<{ close: []; calibrate: [body: { target_snapshot_id: string | null; save_to_profile: boolean }] }>()
const lab = useDeviceLab()
const target = ref<string | null>(null)
const save = ref(false)
</script>

<template>
  <Modal title="Calibrate CPU throttling" size="sm" @close="emit('close')">
    <form id="lab-calibrate" class="space-y-3" @submit.prevent="emit('calibrate', { target_snapshot_id: target, save_to_profile: save })">
      <Field label="Target snapshot" help="Its control-set benchmarks (main thread) are the target; default: the profile's throttling target">
        <select v-model="target" class="input">
          <option :value="null">the profile's target</option>
          <option v-for="s in lab.snapshots" :key="s.id" :value="s.id">{{ lab.snapshotLabel(s.id) }}</option>
        </select>
      </Field>
      <div class="opt">
        <label class="opt-label"><input v-model="save" type="checkbox" /> Save the calibrated rate to the configuration profile</label>
      </div>
      <p class="flex items-center gap-0.5 text-xs text-muted">
        Calibration runs
        <InfoTip label="Calibration runs">Up to 6 iterations; the result is reported within or out of tolerance with the measured error.</InfoTip>
        <InfoTip kind="warn" label="Calibration target">A target faster than this host cannot be reached: LDS only slows the page down.</InfoTip>
      </p>
    </form>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="lab-calibrate">Calibrate</button>
    </template>
  </Modal>
</template>
