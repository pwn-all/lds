<script setup lang="ts">
// "Controlled by agent: <token>" while an agent drives the profile: a relay client is connected or a tool ran lately.
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../../api/client'
import { onEvent } from '../../api/events'
import type { AgentActivityEvent, AgentState } from '../../api/types'
import InfoTip from '../../components/InfoTip.vue'

const props = defineProps<{ profileId: string }>()
const RECENT_MS = 60_000
const state = ref<AgentState | null>(null)
const now = ref(Date.now())

async function load(): Promise<void> {
  try {
    state.value = await api<AgentState>(`profiles/${encodeURIComponent(props.profileId)}/agent`)
  } catch {
    state.value = null
  }
}

const off = onEvent((e) => {
  const ev = e as unknown as AgentActivityEvent
  if (ev.type === 'automation.activity' && ev.profile_id === props.profileId) void load()
})
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  void load()
  timer = setInterval(() => (now.value = Date.now()), 5000)
})
onBeforeUnmount(() => {
  off()
  clearInterval(timer)
})

const agents = computed(() => {
  const s = state.value
  if (!s) return ''
  const recent = s.last && now.value - s.last.at * 1000 < RECENT_MS ? [s.last.actor] : []
  return [...new Set([...s.relay_actors, ...recent])].map((a) => a.replace(/^token:/, '')).join(', ')
})
</script>

<template>
  <!-- the chip is the live region; the last tool (or the relay client) is a lazy (i) after it -->
  <span v-if="agents" class="inline-flex items-center">
    <span class="chip-caveat" role="status">Automation connected · {{ agents }}</span>
    <InfoTip kind="info" label="Agent activity" lazy :text="state?.last ? `Last tool: ${state.last.tool}` : 'CDP relay client'" />
  </span>
</template>
