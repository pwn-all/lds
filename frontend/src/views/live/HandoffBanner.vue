<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../../api/client'
import { onEvent } from '../../api/events'
import type { Handoff, HandoffEvent } from '../../api/types'
import { useUi } from '../../stores/ui'

const props = defineProps<{ profileId: string }>()
const ui = useUi()
const pending = ref<Handoff | null>(null)
const busy = ref(false)
const now = ref(Date.now())
const path = computed(() => `profiles/${encodeURIComponent(props.profileId)}/handoff`)
const left = computed(() => (pending.value ? Math.max(0, Math.round(pending.value.deadline - now.value / 1000)) : 0))

async function load(): Promise<void> {
  try {
    pending.value = (await api<{ pending: Handoff | null }>(path.value)).pending
  } catch {
    pending.value = null
  }
}

async function answer(action: 'done' | 'cancel'): Promise<void> {
  const request = pending.value
  if (!request) return
  busy.value = true
  try {
    await api(path.value, { method: 'POST', body: { action, request_id: request.request_id } })
    if (pending.value?.request_id === request.request_id) pending.value = null
  } catch (e) {
    ui.error(e, 'Handoff not answered')
    await load()
  } finally {
    busy.value = false
  }
}

const off = onEvent((e) => {
  const ev = e as unknown as HandoffEvent
  if (ev.type !== 'automation.handoff' || ev.profile_id !== props.profileId) return
  if (ev.state === 'pending') pending.value = ev
  else if (pending.value?.request_id === ev.request_id) pending.value = null
})
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  void load()
  timer = setInterval(() => (now.value = Date.now()), 1000)
})
onBeforeUnmount(() => {
  off()
  clearInterval(timer)
})
</script>

<template>
  <div v-if="pending && left > 0" class="flex flex-wrap items-center gap-3 rounded-xl bg-accent-soft px-4 py-3 text-on-accent-soft" role="alert">
    <div class="min-w-0 flex-1">
      <p class="font-medium">{{ pending.actor.replace(/^token:/, '') }} hands you the page: {{ pending.message }}</p>
      <p class="text-xs">
        Agent page tools pause while you respond ({{ left }} s left). Act in the live view below, then press Done.
      </p>
    </div>
    <button class="btn btn-text" :disabled="busy" @click="answer('cancel')">Cancel</button>
    <button class="btn btn-primary" :disabled="busy" @click="answer('done')">Done</button>
  </div>
</template>
