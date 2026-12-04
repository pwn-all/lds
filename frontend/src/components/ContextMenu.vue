<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, useId } from 'vue'
import Icon from './Icon.vue'
import type { MenuItem } from './menu'

// anchor: the button that opened the menu; a click on it is its own toggle, not an outside click
const props = defineProps<{ x: number; y: number; items: MenuItem[]; label: string; anchor?: HTMLElement | null }>()
const emit = defineEmits<{ close: [] }>()
const menu = ref<HTMLElement>()
const pos = ref({ left: props.x, top: props.y })
const uid = useId()

// disabled items stay in the arrow order (aria-disabled, APG menu), so they and their reason (hint) are read
function buttons(): HTMLButtonElement[] {
  return [...(menu.value?.querySelectorAll<HTMLButtonElement>('button') ?? [])]
}

function onKey(e: KeyboardEvent): void {
  e.stopPropagation()
  const els = buttons()
  const i = els.indexOf(document.activeElement as HTMLButtonElement)
  if (e.key === 'Escape' || e.key === 'Tab') {
    e.preventDefault() // a Modal under the menu ignores a handled Escape
    emit('close')
  } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    const next = (i + (e.key === 'ArrowDown' ? 1 : -1) + els.length) % els.length
    els[next]?.focus()
  } else if (e.key === 'Home' || e.key === 'End') {
    e.preventDefault()
    els[e.key === 'Home' ? 0 : els.length - 1]?.focus()
  }
}

function pick(item: MenuItem): void {
  if (item.disabled) return
  emit('close')
  item.action()
}

function outside(e: MouseEvent): void {
  const t = e.target as Node
  if (!menu.value?.contains(t) && !props.anchor?.contains(t)) emit('close')
}

onMounted(async () => {
  await nextTick()
  const r = menu.value?.getBoundingClientRect()
  if (r) {
    pos.value = {
      left: Math.min(props.x, window.innerWidth - r.width - 8),
      top: Math.min(props.y, window.innerHeight - r.height - 8),
    }
  }
  ;(buttons().find((b) => b.getAttribute('aria-disabled') !== 'true') ?? buttons()[0])?.focus()
  document.addEventListener('mousedown', outside, true)
  window.addEventListener('blur', close)
})
onBeforeUnmount(() => {
  document.removeEventListener('mousedown', outside, true)
  window.removeEventListener('blur', close)
})

function close(): void {
  emit('close')
}
</script>

<template>
  <Teleport to="body">
    <div
      ref="menu"
      role="menu"
      :aria-label="label"
      class="menu fixed z-50"
      :style="{ left: pos.left + 'px', top: pos.top + 'px' }"
      @keydown="onKey"
      @contextmenu.prevent
    >
      <template v-for="(item, i) in items" :key="item.label">
        <div v-if="item.separator" class="menu-sep" role="separator" />
        <button
          role="menuitem"
          class="menu-item"
          :class="{ danger: item.danger }"
          :aria-disabled="item.disabled ? 'true' : undefined"
          :aria-describedby="item.hint ? `${uid}-${i}` : undefined"
          @click="pick(item)"
        >
          <Icon v-if="item.icon" :name="item.icon" />
          <span class="min-w-0 flex-1 py-1.5">
            {{ item.label }}
            <!-- read as the item's description, not as part of its name -->
            <span v-if="item.hint" :id="`${uid}-${i}`" class="block text-xs text-muted" aria-hidden="true">{{ item.hint }}</span>
          </span>
        </button>
      </template>
    </div>
  </Teleport>
</template>
