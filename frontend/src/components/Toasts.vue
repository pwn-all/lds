<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useUi } from '../stores/ui'
import Icon from './Icon.vue'

const ui = useUi()
const icon = { info: 'info', success: 'check', error: 'alert-octagon' } as const
const tone = { info: 'text-accent', success: 'text-ok', error: 'text-danger' }
// With a dialog open the stack sits beside it, or where there is no room, over it just above its footer: a toast never covers Save or Cancel
// (WCAG 2.4.11); its Dismiss is in the dialog's Tab cycle (Modal.vue). It stays outside the dialog's DOM.
const pos = ref<{ right: string; bottom: string } | null>(null)
function place(): void {
  const panel = [...document.querySelectorAll<HTMLElement>('[data-modal-panel]')].pop()
  if (!ui.modalDepth || !panel) {
    pos.value = null
    return
  }
  const p = panel.getBoundingClientRect()
  // room beside the dialog (a small one on a wide screen): the usual corner covers nothing of it
  if (p.right <= innerWidth - 16 - 360 - 8) {
    pos.value = null
    return
  }
  const top = panel.querySelector(':scope > footer')?.getBoundingClientRect().top ?? p.bottom
  pos.value = { right: `${Math.max(16, innerWidth - p.right + 16)}px`, bottom: `${Math.max(16, innerHeight - top + 8)}px` }
}
watch(
  () => ui.modalDepth,
  async () => {
    await nextTick()
    place()
  },
)
onMounted(() => addEventListener('resize', place))
onBeforeUnmount(() => removeEventListener('resize', place))

// the timer runs again only when the toast has neither the pointer nor the focus
function leave(e: MouseEvent | FocusEvent, id: number): void {
  const el = e.currentTarget as HTMLElement
  const still = e.type === 'focusout' ? el.matches(':hover') || el.contains((e as FocusEvent).relatedTarget as Node | null) : el.contains(document.activeElement)
  if (!still) ui.resume(id)
}
</script>

<template>
  <!-- above an unsaved-changes bar too (style.css) -->
  <div
    data-toasts
    class="pointer-events-none fixed right-4 bottom-4 z-50 flex w-[360px] max-w-[calc(100vw-2rem)] flex-col gap-2"
    :style="pos ?? undefined"
    aria-live="polite"
  >
    <TransitionGroup name="toast">
      <div
        v-for="t in ui.toasts"
        :key="t.id"
        :role="t.kind === 'error' ? 'alert' : 'status'"
        class="pointer-events-auto flex gap-3 rounded-xl border border-transparent bg-surface p-3 pl-4 shadow-e2 dark:bg-raised"
        @mouseenter="ui.pause(t.id)"
        @mouseleave="leave($event, t.id)"
        @focusin="ui.pause(t.id)"
        @focusout="leave($event, t.id)"
      >
        <Icon :name="icon[t.kind]" :size="20" class="mt-px" :class="tone[t.kind]" />
        <div class="min-w-0 flex-1">
          <p class="font-semibold">{{ t.title }}</p>
          <p v-if="t.message" class="mt-0.5 break-words">{{ t.message }}</p>
          <p v-if="t.hint" class="mt-1 text-xs text-muted">Hint: {{ t.hint }}</p>
        </div>
        <button class="btn btn-icon btn-sm -mt-1 -mr-1" aria-label="Dismiss notification" @click="ui.dismiss(t.id)"><Icon name="x" /></button>
      </div>
    </TransitionGroup>
  </div>
</template>

<style>
.toast-enter-active {
  transition:
    opacity var(--lds-dur-3) var(--lds-ease-out),
    translate var(--lds-dur-3) var(--lds-ease-out);
}
.toast-enter-from {
  opacity: 0;
  translate: 0 8px;
}
</style>
