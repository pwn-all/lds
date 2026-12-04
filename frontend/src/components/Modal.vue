<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, useId } from 'vue'
import { useUi } from '../stores/ui'
import Icon from './Icon.vue'

// sheet: a right side sheet (still role=dialog: same naming, focus trap, Esc, return focus); fixed: a constant panel
// height, so switching tabs inside does not make it jump (design/SPEC.md §3.17). The DOM stays [role=dialog] > header,
// div.overflow-y-auto (the body), footer: tests and the screenshot kit select the body that way.
const props = withDefaults(
  defineProps<{ title: string; size?: 'sm' | 'md' | 'lg' | 'xl' | 'form'; variant?: 'dialog' | 'sheet'; fixed?: boolean }>(),
  { size: 'md', variant: 'dialog' },
)
const emit = defineEmits<{ close: [] }>()

const ui = useUi()
const panel = ref<HTMLElement>()
const body = ref<HTMLElement>()
const titleId = useId()
// form: a tab column and a 720 px form column, nothing to spare (the profile editor); full screen below 1280 px as xl
const widths = { sm: 'max-w-md', md: 'max-w-2xl', lg: 'max-w-4xl', xl: 'max-w-6xl', form: 'max-w-[992px]' }
const sheetWidths = { sm: 'max-w-md', md: 'max-w-[480px]', lg: 'max-w-[640px]', xl: 'max-w-[640px]', form: 'max-w-[640px]' }
const big = props.size === 'xl' || props.size === 'form'
let returnFocus: HTMLElement | null = null

const FOCUSABLE = 'button, [href], input, select, textarea, summary, [tabindex]:not([tabindex="-1"])'

function focusables(root: ParentNode | undefined, sel = FOCUSABLE): HTMLElement[] {
  return [...(root?.querySelectorAll<HTMLElement>(sel) ?? [])].filter(
    (el) => !el.hasAttribute('disabled') && el.tabIndex >= 0 && el.offsetParent !== null,
  )
}

let level = 0
// On the document, not the panel: focus can fall to <body> (e.g. a button disabled while busy), and Tab from there
// must come back into the dialog, not walk the page behind it.
// An Escape a popover or menu handled is not for the dialog; an open popover closes first.
function onEscape(e: KeyboardEvent): void {
  if (level !== ui.modalDepth) return
  if (e.key === 'Tab') return trap(e)
  if (e.key !== 'Escape' || e.defaultPrevented) return
  const pop = panel.value?.querySelector(':popover-open') ?? document.querySelector('[popover]:popover-open')
  e.stopPropagation()
  if (pop) (pop as HTMLElement).hidePopover()
  else emit('close')
}

// The browser's order inside the dialog; at its ends, and from outside it (focus fell to <body>), focus wraps. The
// toasts' Dismiss buttons (Toasts.vue places them over the dialog) follow its last control in the cycle.
function trap(e: KeyboardEvent): void {
  const inner = focusables(panel.value)
  const first = inner[0]
  const last = inner[inner.length - 1]
  if (!first || !last) return
  const toasts = focusables(document, '[data-toasts] button')
  const active = document.activeElement as HTMLElement | null
  const t = active ? toasts.indexOf(active) : -1
  let to: HTMLElement | undefined
  if (t >= 0) to = e.shiftKey ? (toasts[t - 1] ?? last) : (toasts[t + 1] ?? first)
  else if (!active || !panel.value?.contains(active)) to = e.shiftKey ? last : first
  else if (!e.shiftKey && active === last) to = toasts[0] ?? first
  else if (e.shiftKey && active === first) to = toasts[toasts.length - 1] ?? last
  if (to) {
    e.preventDefault()
    to.focus()
  }
}

onMounted(async () => {
  level = ++ui.modalDepth
  document.addEventListener('keydown', onEscape)
  returnFocus = document.activeElement as HTMLElement | null
  await nextTick()
  const auto = panel.value?.querySelector<HTMLElement>('[autofocus]')
  const firstInBody = focusables(body.value)[0]
  ;(auto ?? firstInBody ?? panel.value)?.focus()
})
onBeforeUnmount(() => {
  document.removeEventListener('keydown', onEscape)
  ui.modalDepth--
  returnFocus?.focus()
})
</script>

<template>
  <Teleport to="body">
    <div
      class="modal-scrim fixed inset-0 z-40 flex overflow-y-auto bg-scrim"
      :class="variant === 'sheet' ? 'justify-end' : ['items-start justify-center', big ? 'xl:p-8' : 'p-4 sm:p-8']"
      @mousedown.self="emit('close')"
    >
      <div
        ref="panel"
        role="dialog"
        aria-modal="true"
        data-modal-panel
        :aria-labelledby="titleId"
        tabindex="-1"
        class="modal-panel relative flex w-full flex-col bg-surface shadow-e3 outline-none"
        :class="
          variant === 'sheet'
            ? ['modal-sheet h-full rounded-l-2xl', sheetWidths[props.size]]
            : [
                'modal-dialog rounded-2xl',
                widths[props.size],
                big ? 'max-xl:h-full max-xl:max-w-none max-xl:rounded-none xl:max-h-[calc(100vh-4rem)]' : 'max-h-[calc(100vh-4rem)]',
                fixed ? 'xl:h-[min(760px,90vh)]' : '',
              ]
        "
      >
        <!-- the title and its chips wrap (320 px reflow); Close stays at the end of the first line -->
        <header class="flex min-h-14 items-start gap-2 px-6 py-3">
          <div class="flex min-h-8 min-w-0 flex-1 flex-wrap items-center gap-2">
            <h2 :id="titleId" class="mr-auto min-w-0 text-base font-semibold break-words">{{ title }}</h2>
            <slot name="header" />
          </div>
          <button class="btn btn-icon -mr-2" aria-label="Close dialog" data-tip="Close dialog" data-tip-end @click="emit('close')"><Icon name="x" :size="20" /></button>
        </header>
        <div ref="body" class="min-h-0 flex-1 overflow-y-auto px-6 pt-1 pb-6">
          <slot />
        </div>
        <footer v-if="$slots.footer" class="flex min-h-16 items-center justify-end gap-2 border-t border-line px-6 py-3">
          <slot name="footer" />
        </footer>
      </div>
    </div>
  </Teleport>
</template>
