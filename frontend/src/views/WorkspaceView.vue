<script setup lang="ts">
import { onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { api } from '../api/client'
import EmptyState from '../components/EmptyState.vue'
import Field from '../components/Field.vue'
import Icon from '../components/Icon.vue'
import PageHeader from '../components/PageHeader.vue'
import Section from '../components/Section.vue'
import { useAuth } from '../stores/auth'
import { useUi } from '../stores/ui'
import ChangePasswordForm from './settings/ChangePasswordForm.vue'

interface Card {
  id: string
  name: string
  group_name: string
  description: string
  notes: string
  tags: string[]
  updated_at: string
}

const auth = useAuth()
const ui = useUi()
const cards = ref<Card[]>([])
const offset = ref(0)
const total = ref(0)
const pageSize = 100
const edited = ref<Card | null>(null)
const busy = ref(false)
const more = reactive(new Set<string>()) // cards whose description is expanded
// clamped descriptions that hide lines (measured, as TruncText does: any script, any card width); an expanded one
// keeps its "Show less"
const overflows = reactive(new Set<string>())
const ro = new ResizeObserver((entries) => {
  for (const e of entries) {
    const el = e.target as HTMLElement
    const id = el.dataset.card ?? ''
    if (more.has(id)) continue
    if (el.scrollHeight > el.clientHeight + 1) overflows.add(id)
    else overflows.delete(id)
  }
})
const observe = (el: unknown): void => void (el instanceof Element && ro.observe(el))
onBeforeUnmount(() => ro.disconnect())

async function load(start = 0): Promise<void> {
  busy.value = true
  try {
    const result = await api<{ items: Card[]; total: number }>(`workspace/profiles?offset=${start}`)
    cards.value = result.items
    total.value = result.total
    offset.value = start
    edited.value = null
  } catch (e) {
    ui.error(e, 'Workspace could not be loaded')
  } finally {
    busy.value = false
  }
}

async function save(card: Card): Promise<void> {
  busy.value = true
  try {
    const result = await api<Card>(`workspace/profiles/${encodeURIComponent(card.id)}`, {
      method: 'PATCH',
      body: { notes: card.notes, updated_at: card.updated_at },
    })
    cards.value = cards.value.map((item) => item.id === result.id ? result : item)
    edited.value = null
    ui.toast({ kind: 'success', title: 'Notes saved' })
  } catch (e) {
    ui.error(e, 'Notes could not be saved')
  } finally {
    busy.value = false
  }
}

onMounted(() => void load())
</script>

<template>
  <main class="page mx-auto max-w-6xl space-y-6">
    <PageHeader title="Workspace">
      <button class="btn btn-text" @click="auth.logout()"><Icon name="log-out" />Sign out</button>
    </PageHeader>
    <details class="group card">
      <summary class="flex cursor-pointer list-none items-center gap-2 rounded-xl px-4 py-2.5 font-medium [&::-webkit-details-marker]:hidden">
        <Icon name="chevron-right" class="transition-transform group-open:rotate-90" />Change password
      </summary>
      <div class="px-4 pb-4">
        <ChangePasswordForm @done="auth.sessionLost()" />
      </div>
    </details>
    <Section hid="h-shared" title="Shared profiles">
      <template #actions>
        <button class="btn btn-icon" data-tip="Refresh" :disabled="busy" @click="load(offset)"><Icon name="refresh-cw" /><span class="sr-only">Refresh</span></button>
      </template>
      <EmptyState v-if="!cards.length && !busy" icon="users" title="No shared profiles." />
      <div class="grid grid-cols-[repeat(auto-fill,minmax(320px,1fr))] gap-4">
        <article v-for="card in cards" :key="card.id" class="card flex flex-col gap-2 p-4">
          <h3 class="text-sm font-semibold">{{ card.name }}</h3>
          <p v-if="card.group_name || card.tags.length" class="flex flex-wrap items-center gap-1 text-xs text-muted">
            <span v-if="card.group_name" class="mr-1">{{ card.group_name }}</span>
            <span v-for="t in card.tags" :key="t" class="chip">{{ t }}</span>
          </p>
          <template v-if="card.description">
            <p :id="`desc-${card.id}`" :ref="observe" :data-card="card.id" class="whitespace-pre-wrap" :class="{ 'line-clamp-2': !more.has(card.id) }">{{ card.description }}</p>
            <button
              v-if="overflows.has(card.id) || more.has(card.id)"
              type="button"
              class="btn btn-text btn-sm -ml-3 self-start"
              :aria-expanded="more.has(card.id)"
              :aria-controls="`desc-${card.id}`"
              @click="more.has(card.id) ? more.delete(card.id) : more.add(card.id)"
            >
              {{ more.has(card.id) ? 'Show less' : 'Show more' }}
            </button>
          </template>
          <form v-if="edited?.id === card.id" class="mt-auto space-y-3" @submit.prevent="save(edited)">
            <Field label="Profile notes">
              <textarea v-model="edited.notes" class="input" rows="4" maxlength="20000" />
            </Field>
            <div class="flex justify-end gap-2">
              <button class="btn btn-text" type="button" @click="edited = null">Cancel</button>
              <button class="btn btn-primary" :disabled="busy">Save notes</button>
            </div>
          </form>
          <template v-else>
            <p v-if="card.notes" class="note whitespace-pre-wrap">{{ card.notes }}</p>
            <button class="btn btn-text btn-sm mt-auto -ml-3 self-start" :disabled="busy" @click="edited = { ...card }"><Icon name="pencil" />Edit notes</button>
          </template>
        </article>
      </div>
      <nav v-if="total > pageSize" class="mt-4 flex items-center justify-end gap-2" aria-label="Workspace pages">
        <span class="mr-2 text-xs text-muted tabular-nums">{{ offset + 1 }}–{{ offset + cards.length }} of {{ total }}</span>
        <button class="btn" :disabled="busy || offset === 0" @click="load(offset - pageSize)">Previous</button>
        <button class="btn" :disabled="busy || offset + pageSize >= total" @click="load(offset + pageSize)">Next</button>
      </nav>
    </Section>
  </main>
</template>
