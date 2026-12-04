<script setup lang="ts">
// (?) help, (!) caveat, (!) blocking and (i) info (design/SPEC.md §3.12): a button and a native popover, its next
// sibling. Opens by click, Enter or Space (popovertarget), never by hover; Esc closes it and returns focus to the button.
// The button is named by its content, never aria-label (get_by_label would match it). Eager bodies stay in the DOM
// (screen readers read them as the field's description; one copy of each text); lazy ones (data) render only while open.
// The #trigger slot replaces the icon for chip, value and list triggers (TruncText, CaveatsChip …).
import { onBeforeUnmount, onMounted, ref, useId } from 'vue'
import Icon from './Icon.vue'
import { describe } from './describe'

const props = withDefaults(
  defineProps<{ label: string; kind?: 'help' | 'warn' | 'block' | 'info'; text?: string; lazy?: boolean; triggerClass?: string }>(),
  { kind: 'help', text: undefined, triggerClass: 'chip' },
)
defineSlots<{ default?: () => unknown; footer?: () => unknown; trigger?: () => unknown }>()

const ICON = { help: 'help-circle', warn: 'alert-triangle', block: 'alert-octagon', info: 'info' } as const
const PREFIX = { help: 'Help: ', warn: 'Caveat: ', block: 'Blocks start: ', info: '' }
const pid = useId()
const open = ref(false)
const root = ref<HTMLElement>()
const btn = ref<HTMLButtonElement>()
const pop = ref<HTMLElement>()

// below the button, start-aligned; flipped above or to the end at the viewport's edges. Measured at the left edge with
// the stylesheet's max-height, so the width is the popover's own (not shrunk to the room after the trigger); taller
// than both sides, it takes the roomier one and scrolls inside, so its end is always on screen.
function place(): void {
  const b = btn.value?.getBoundingClientRect()
  const p = pop.value
  if (!b || !p) return
  const m = 8
  p.style.left = '0px'
  p.style.top = '0px'
  p.style.maxHeight = ''
  const w = p.offsetWidth
  const h = p.offsetHeight
  let left = b.left
  if (left + w > innerWidth - m) left = Math.max(m, Math.min(b.right, innerWidth - m) - w)
  const below = innerHeight - m - b.bottom - 4
  const above = b.top - 4 - m
  let top = b.bottom + 4
  if (h > below && (h <= above || above > below)) {
    if (h > above) p.style.maxHeight = `${above}px`
    top = b.top - 4 - Math.min(h, above)
  } else if (h > below) p.style.maxHeight = `${below}px`
  p.style.left = `${left}px`
  p.style.top = `${top}px`
}

function listen(on: boolean): void {
  const f = on ? addEventListener : removeEventListener
  f('scroll', place, true)
  f('resize', place)
}

function onToggle(e: Event): void {
  open.value = (e as ToggleEvent).newState === 'open'
  listen(open.value)
  // beforetoggle runs before the popover is shown (a microtask would still measure it as 0×0); the next frame comes
  // after it is shown and after a lazy body rendered, and before it is painted
  if (open.value) requestAnimationFrame(place)
}

function onKey(e: KeyboardEvent): void {
  if (e.key !== 'Escape' || !open.value) return
  // handled here, so a Modal's document listener does not close the dialog as well
  e.preventDefault()
  e.stopPropagation()
  pop.value?.hidePopover()
  btn.value?.focus()
}

onMounted(() => {
  pop.value?.addEventListener('beforetoggle', onToggle)
  if (!props.lazy) describe(root.value?.closest('[data-tip-host]'))
})
onBeforeUnmount(() => listen(false))
</script>

<template>
  <span ref="root" class="tip">
    <button
      ref="btn"
      type="button"
      :class="$slots.trigger ? triggerClass : 'tip-btn'"
      :data-kind="kind"
      :popovertarget="pid"
      :aria-expanded="open"
      :aria-controls="pid"
      @keydown="onKey"
    >
      <slot name="trigger"><Icon :name="ICON[kind]" /><span class="sr-only">{{ PREFIX[kind] }}{{ label }}</span></slot>
    </button>
    <div :id="pid" ref="pop" popover="auto" class="tip-pop" :data-kind="kind" @keydown="onKey">
      <div v-if="!lazy || open" :id="`${pid}-body`" :data-desc="lazy ? undefined : ''">
        <slot>{{ text }}</slot>
      </div>
      <slot name="footer" />
    </div>
  </span>
</template>
