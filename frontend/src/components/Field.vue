<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, onUpdated, ref, useId } from 'vue'
import Icon from './Icon.vue'
import InfoTip from './InfoTip.vue'
import { CONTROL, describe } from './describe'
import { shows, useFieldErrors } from './fieldErrors'

// A head row (<label for> and the (?)/(!) tips as its siblings, outside the label), the control, a hint and the error
// (design/SPEC.md §3.3). The first input/select/textarea/output of the slot gets the label's id (or lends its own), so
// get_by_label() resolves through for/id and the accessible name is the label alone; hint and tip bodies describe it.
// flag: a few words that make the caveat trigger a visible chip ("DNS leak"), for a caveat that must not hide in an icon
const props = defineProps<{ label: string; path?: string; hint?: string; help?: string; caveat?: string; block?: string; flag?: string }>()
const form = useFieldErrors()
if (form && props.path) {
  // registered so the form itself shows errors no mounted Field covers; a Field's path is fixed for its lifetime
  const p = props.path
  form.paths.push(p)
  onBeforeUnmount(() => form.paths.splice(form.paths.indexOf(p), 1))
}
const error = computed(() => {
  const all = form?.errors.value
  const p = props.path
  if (!all || !p) return ''
  return Object.entries(all)
    .filter(([k]) => shows(p, k))
    .map(([k, msg]) => (k === p ? msg : `${k.slice(p.length + 1)}: ${msg}`))
    .join('; ')
})

const uid = useId()
const forId = ref(uid)
const root = ref<HTMLElement>()
const ctl = ref<HTMLElement>()

let marked: Element | undefined
function wire(): void {
  const el = ctl.value?.querySelector(CONTROL)
  if (!el) return
  if (!el.id) el.id = uid
  forId.value = el.id
  describe(root.value, el)
  // the control says it is invalid while this Field shows an error (a hand-set aria-invalid is left alone)
  if (error.value) {
    el.setAttribute('aria-invalid', 'true')
    marked = el
  } else if (marked) {
    marked.removeAttribute('aria-invalid')
    marked = undefined
  }
}
onMounted(wire)
onUpdated(wire)
</script>

<template>
  <div ref="root" class="min-w-0" data-tip-host>
    <div class="field-head">
      <label class="label" :for="forId">{{ label }}</label>
      <InfoTip v-if="help || $slots.help" :label="label"><slot name="help">{{ help }}</slot></InfoTip>
      <!-- one caveat trigger per field, coloured by the highest severity, with both texts ($slots in the template: a
           conditional slot re-renders this Field, a computed over useSlots() would not follow it) -->
      <InfoTip
        v-if="block || $slots.block || caveat || $slots.caveat"
        :kind="block || $slots.block ? 'block' : 'warn'"
        :label="label"
        trigger-class="chip-caveat ml-1 -my-px"
      >
        <template v-if="flag" #trigger>
          <Icon :name="block || $slots.block ? 'alert-octagon' : 'alert-triangle'" :size="14" />{{ flag }}<span class="sr-only"> ({{ label }})</span>
        </template>
        <div v-if="block || $slots.block" class="tip-part"><slot name="block">{{ block }}</slot></div>
        <div v-if="caveat || $slots.caveat" class="tip-part"><slot name="caveat">{{ caveat }}</slot></div>
      </InfoTip>
    </div>
    <div ref="ctl"><slot /></div>
    <span v-if="hint" :id="`${uid}-hint`" class="hint" data-desc>{{ hint }}</span>
    <span v-if="error" :id="`${uid}-error`" class="field-error" role="alert" data-desc>{{ error }}</span>
  </div>
</template>
