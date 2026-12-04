<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../../api/client'
import { useProfiles } from '../../stores/profiles'
import { useUi } from '../../stores/ui'

interface Group {
  leader: string | null
  target_id: string | null
  followers: { id: string; name: string; state: string; last_error: string | null }[]
  refused: { id: string; reason: string }[]
}

const props = defineProps<{ profileId: string; targetId: string }>()
const profiles = useProfiles()
const ui = useUi()
const selected = ref<string[]>([])
const group = ref<Group | null>(null)
const busy = ref(false)
const candidates = computed(() =>
  profiles.items.filter((profile) =>
    profile.id !== props.profileId && profile.status === 'RUNNING' && profile.runtime !== 'android_avd',
  ),
)
const path = computed(() => 'profiles/' + encodeURIComponent(props.profileId) + '/sync')

async function update(method: 'GET' | 'PUT' | 'DELETE'): Promise<void> {
  if (busy.value) return
  busy.value = method !== 'GET'
  try {
    const result = await api<Group>(path.value, { method, body: method === 'PUT' ? { followers: selected.value, target_id: props.targetId } : undefined })
    if (method !== 'GET' || result.leader || group.value?.leader) group.value = result
  } catch (error) {
    if (method !== 'GET') ui.error(error, 'Window synchronization could not be updated')
  } finally {
    busy.value = false
  }
}

let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  void update('GET')
  timer = setInterval(() => void update('GET'), 3000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <section class="space-y-4" aria-label="Synchronize windows">
    <p class="text-muted">Clicks, typing and navigation from the selected tab also go to the selected profiles.</p>
    <p v-if="group?.leader && group.target_id !== targetId" class="text-muted">
      Another tab in this profile is synchronized.
    </p>
    <template v-if="group?.leader">
      <ul class="list border-y border-line">
        <li v-for="follower in group.followers" :key="follower.id" class="px-0">
          {{ follower.name }} · {{ follower.last_error ?? follower.state }}
        </li>
      </ul>
      <button type="button" class="btn" :disabled="busy" @click="update('DELETE')">Stop synchronizing</button>
    </template>
    <form v-else class="space-y-4" @submit.prevent="update('PUT')">
      <fieldset v-if="candidates.length" class="flex flex-col gap-1">
        <legend class="sr-only">Profiles to synchronize</legend>
        <label v-for="profile in candidates" :key="profile.id" class="opt-label min-h-8">
          <input v-model="selected" type="checkbox" :value="profile.id" />
          {{ profile.name }}
        </label>
      </fieldset>
      <p v-else class="text-muted">Start another Chromium profile to synchronize with it.</p>
      <button v-if="candidates.length" class="btn btn-primary" :disabled="busy || !selected.length">Start synchronizing</button>
    </form>
    <ul v-if="group?.refused.length" class="space-y-1 text-xs text-muted">
      <li v-for="entry in group.refused" :key="entry.id">{{ profiles.byId.get(entry.id)?.name ?? entry.id }} · {{ entry.reason }}</li>
    </ul>
  </section>
</template>
