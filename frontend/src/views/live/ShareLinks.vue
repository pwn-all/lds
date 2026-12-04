<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../../api/client'
import Icon from '../../components/Icon.vue'
import { useUi } from '../../stores/ui'

interface Link {
  id: string
  target_id: string
  expires_at: number
  viewers: number
  max_viewers: number
}

const props = defineProps<{ profileId: string; targetId: string }>()
const path = computed(() => 'profiles/' + encodeURIComponent(props.profileId) + '/shares')
const ui = useUi()
const links = ref<Link[]>([])
const created = ref<{ id: string; url: string } | null>(null)
const minutes = ref(30)
const busy = ref(false)

async function load(): Promise<void> {
  links.value = await api<Link[]>(path.value)
}

async function create(): Promise<void> {
  busy.value = true
  try {
    const link = await api<Link & { path: string }>(path.value, {
      method: 'POST',
      body: { target_id: props.targetId, ttl_minutes: minutes.value },
    })
    created.value = { id: link.id, url: new URL(link.path, location.origin).href }
    links.value.unshift(link)
  } catch (error) {
    ui.error(error, 'Link could not be created')
  } finally {
    busy.value = false
  }
}

async function revoke(id: string): Promise<void> {
  try {
    await api(path.value + '/' + encodeURIComponent(id), { method: 'DELETE' })
    if (created.value?.id === id) created.value = null
    links.value = links.value.filter((link) => link.id !== id)
  } catch (error) {
    ui.error(error, 'Link could not be revoked')
  }
}

async function copy(): Promise<void> {
  if (!created.value) return
  try {
    await navigator.clipboard.writeText(created.value.url)
    ui.toast({ kind: 'success', title: 'Link copied' })
  } catch {
    ui.toast({ kind: 'error', title: 'Select the link and copy it manually' })
  }
}

onMounted(() => load().catch((error) => ui.error(error, 'Links could not be loaded')))
</script>

<template>
  <section class="space-y-4" aria-label="Share tab">
    <form class="flex flex-wrap items-end gap-2" @submit.prevent="create">
      <label class="block w-40">
        <span class="label">Link expiry in minutes</span>
        <input v-model.number="minutes" class="input" type="number" min="1" max="1440" required />
      </label>
      <button class="btn btn-primary" :disabled="busy">Create view-only link</button>
    </form>
    <div v-if="created" class="flex items-center gap-1">
      <input :value="created.url" class="input flex-1 font-mono text-xs" readonly aria-label="New viewing link" @focus="($event.target as HTMLInputElement).select()" />
      <button class="btn btn-icon" type="button" data-tip="Copy" @click="copy"><Icon name="copy" /><span class="sr-only">Copy</span></button>
    </div>
    <ul v-if="links.length" class="list border-t border-line">
      <li v-for="link in links" :key="link.id" class="px-0">
        <span class="min-w-0 flex-1">
          {{ link.target_id === targetId ? 'This tab' : 'Another tab' }}
          · {{ new Date(link.expires_at * 1000).toLocaleString() }}
        </span>
        <button class="btn btn-text btn-sm danger" type="button" @click="revoke(link.id)">Revoke link</button>
      </li>
    </ul>
  </section>
</template>
