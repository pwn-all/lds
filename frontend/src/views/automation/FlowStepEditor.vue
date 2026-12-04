<script setup lang="ts">
import { computed, ref } from 'vue'
import type { StepTarget } from '../../api/types'
import type { AutomationStep } from './flowTypes'

const step = defineModel<AutomationStep>({ required: true })
defineProps<{ modules: string[] }>()
const types: Record<AutomationStep['type'], string> = {
  goto: 'Open URL', click: 'Click', type: 'Type text', press: 'Press key', scroll: 'Scroll',
  wait: 'Wait', extract: 'Extract text', screenshot: 'Screenshot', handoff: 'Ask the operator', wasm: 'WASM module',
}
const targetTypes = ['css', 'text', 'role', 'xy'] as const
type TargetType = typeof targetTypes[number]
const values = { goto: 'URL', type: 'Text', scroll: 'Scroll delta (dx,dy)', wait: 'Delay (ms)', handoff: 'Message' }
const target = computed(() => step.value.type === 'wasm' ? undefined : step.value.target)
const targetType = computed(() => targetTypes.find((key) => target.value?.[key] != null) ?? '')
const targetEnabled = computed(() => ['click', 'type', 'scroll', 'wait', 'extract'].includes(step.value.type))
const valueLabel = computed(() => {
  const type = step.value.type
  return type === 'wait' && target.value ? '' : values[type as keyof typeof values]
})
const input = ref(step.value.type === 'wasm' && step.value.input != null ? JSON.stringify(step.value.input, null, 2) : '')
const inputError = ref('')

function changeType(type: AutomationStep['type']): void {
  input.value = ''
  inputError.value = ''
  step.value = type === 'wasm' ? { type, module: '' } : { type, optional: step.value.optional }
}
function setTarget(type: TargetType | ''): void {
  if (step.value.type === 'wasm') return
  step.value.target = type === 'xy' ? { xy: [0, 0], fragile: true } : type ? { [type]: '' } : undefined
  if (step.value.type === 'wait' && type) step.value.value = undefined
}
function setTargetField<K extends keyof StepTarget>(key: K, value: StepTarget[K]): void {
  if (step.value.type !== 'wasm' && target.value) step.value.target = { ...target.value, [key]: value }
}
function setCoordinate(axis: number, value: string): void {
  const xy: [number, number] = [...(target.value?.xy ?? [0, 0])]
  xy[axis] = Number(value)
  setTargetField('xy', xy)
}
function updateInput(event: Event): void {
  const field = event.target as HTMLTextAreaElement
  input.value = field.value
  if (step.value.type !== 'wasm') return
  try {
    const data = input.value.trim() ? JSON.parse(input.value) : undefined
    inputError.value = ''
    step.value.input = data
  } catch {
    inputError.value = 'Enter valid JSON for the module input.'
  }
  field.setCustomValidity(inputError.value)
}
</script>

<template>
  <!-- columns by the step's own width (the flow editor's li is the container): 1, 2, or 3 from 672 px -->
  <div class="grid gap-x-4 gap-y-3 @lg:grid-cols-2 @2xl:grid-cols-3">
    <label class="block"><span class="label">Action</span>
      <select class="input" :value="step.type" @change="changeType(($event.target as HTMLSelectElement).value as AutomationStep['type'])">
        <option v-for="(label, kind) in types" :key="kind" :value="kind">{{ label }}</option>
      </select>
    </label>

    <label class="opt-label min-h-8 self-end">
      <input v-model="step.optional" type="checkbox" /> Skip if this step fails
    </label>

    <template v-if="step.type === 'wasm'">
      <label class="block"><span class="label">Module</span>
        <select v-model="step.module" class="input" required>
          <option disabled value="">Select a module</option>
          <option v-if="step.module && !modules.includes(step.module)" :value="step.module">{{ step.module }} (missing)</option>
          <option v-for="module in modules" :key="module">{{ module }}</option>
        </select>
      </label>
      <label class="block"><span class="label">Input (JSON)</span>
        <textarea class="input font-mono" rows="2" :value="input" :aria-invalid="!!inputError" @input="updateInput" />
        <span v-if="inputError" class="field-error" role="alert">{{ inputError }}</span>
      </label>
    </template>
    <template v-else>
      <label v-if="valueLabel" class="block"><span class="label">{{ valueLabel }}</span>
        <input :value="step.value" class="input" :required="['goto', 'type', 'scroll'].includes(step.type)" maxlength="4096"
          @input="step.value = ($event.target as HTMLInputElement).value || undefined" />
      </label>
      <label v-if="step.type === 'press'" class="block"><span class="label">Key</span>
        <input v-model="step.key" class="input" placeholder="Control+a" maxlength="64" required />
      </label>
      <label v-if="targetEnabled" class="block"><span class="label">Target</span>
        <select class="input" :value="targetType" :required="step.type === 'click'"
          @change="setTarget(($event.target as HTMLSelectElement).value as TargetType | '')">
          <option value="">{{ step.type === 'click' ? 'Select a target' : 'Default' }}</option>
          <option value="css">CSS selector</option>
          <option value="text">Text</option>
          <option value="role">Accessible role</option>
          <option value="xy">Coordinates</option>
        </select>
      </label>
      <label v-if="targetType && targetType !== 'xy'" class="block">
        <span class="label">{{ { css: 'CSS selector', text: 'Matching text', role: 'Role' }[targetType] }}</span>
        <input class="input" required :value="target?.[targetType]" :maxlength="targetType === 'role' ? 64 : 1000"
          @input="setTargetField(targetType, ($event.target as HTMLInputElement).value)" />
      </label>
      <template v-if="targetType === 'xy'">
        <label v-for="(axis, i) in ['X', 'Y']" :key="axis" class="block"><span class="label">{{ axis }} (CSS pixels)</span>
          <input class="input" type="number" min="0" max="100000" step="any" required :value="target?.xy?.[i]"
            @input="setCoordinate(i, ($event.target as HTMLInputElement).value)" />
        </label>
      </template>
      <label v-if="targetType === 'role'" class="block"><span class="label">Accessible name</span>
        <input class="input" :value="target?.name" maxlength="1000"
          @input="setTargetField('name', ($event.target as HTMLInputElement).value || undefined)" />
      </label>
      <label v-if="targetType === 'role' || targetType === 'text'" class="opt-label min-h-8 self-end">
        <input type="checkbox" :checked="target?.exact" @change="setTargetField('exact', ($event.target as HTMLInputElement).checked)" />
        Match exactly
      </label>
      <span v-if="target?.fragile" class="hint self-center">This target may need updating if the page changes.</span>
      <label v-if="['click', 'type', 'press', 'scroll'].includes(step.type)" class="opt-label min-h-8 self-end">
        <input type="checkbox" :checked="step.input === 'instant'"
          @change="step.input = ($event.target as HTMLInputElement).checked ? 'instant' : undefined" />
        Instant input (no human timing)
      </label>
      <label class="block"><span class="label">Timeout (ms)</span>
        <input class="input" type="number" min="1" max="120000" :value="step.timeout_ms"
          @input="step.timeout_ms = ($event.target as HTMLInputElement).valueAsNumber || undefined" />
      </label>
    </template>
  </div>
</template>
