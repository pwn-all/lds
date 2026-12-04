<script setup lang="ts">
// "On this page": anchor links to section heading ids (Section's hid); the one in view is aria-current (§3.8). Names without counts, so they
// never repeat a heading text a test reads.
import { onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps<{ items: { id: string; label: string }[] }>()
const current = ref(props.items[0]?.id)
let io: IntersectionObserver | undefined

onMounted(() => {
  io = new IntersectionObserver(
    (entries) => {
      const hit = entries.find((e) => e.isIntersecting)
      if (hit) current.value = hit.target.id
    },
    { rootMargin: '0px 0px -70% 0px' },
  )
  for (const it of props.items) {
    const el = document.getElementById(it.id)
    if (el) io.observe(el)
  }
})
onBeforeUnmount(() => io?.disconnect())

// the router uses the URL hash, so the link scrolls instead of navigating; focus follows for keyboard users
function go(id: string): void {
  const el = document.getElementById(id)
  if (!el) return
  current.value = id
  el.scrollIntoView()
  if (!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '-1')
  el.focus({ preventScroll: true })
}
</script>

<template>
  <nav aria-label="On this page" class="sec-index">
    <a v-for="it in items" :key="it.id" :href="`#${it.id}`" :aria-current="current === it.id ? 'location' : undefined" @click.prevent="go(it.id)">{{ it.label }}</a>
  </nav>
</template>
