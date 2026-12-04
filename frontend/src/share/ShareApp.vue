<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import Screencast from '../views/live/Screencast.vue'

const token = location.pathname.split('/').at(-1) ?? ''
const path = new URL('../api/v1/s/' + encodeURIComponent(token) + '/ws', location.href).pathname
const expires = ref(0)
const now = ref(Date.now() / 1000)
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => (timer = setInterval(() => (now.value = Date.now() / 1000), 1000)))
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <main class="flex h-screen flex-col gap-3 bg-bg p-4">
    <header class="flex flex-wrap items-center gap-3">
      <h1 class="text-base font-semibold">Shared browser tab</h1>
      <span v-if="expires" class="chip-status" :data-tone="now < expires ? 'accent' : undefined">
        {{ now < expires ? 'Ends at ' + new Date(expires * 1000).toLocaleTimeString() : 'Link expired' }}
      </span>
    </header>
    <div class="flex min-h-0 flex-1 flex-col overflow-hidden rounded-xl">
      <Screencast :target-id="null" :path="path" read-only @share="expires = $event" />
    </div>
  </main>
</template>
