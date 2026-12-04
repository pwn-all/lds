<script setup lang="ts">
// Virtualized profile table: fixed row height, only the visible slice (+ overscan) is rendered,
// so thousands of rows stay smooth and no per-row components or watchers exist off-screen.
// On narrower screens Type, Browser and Group leave the table and become a muted second line under the name, so the
// row is taller (ROW follows a matchMedia ref, never only CSS: the spacer rows are computed from it).
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Profile } from '../../api/types'
import EmptyState from '../../components/EmptyState.vue'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import TruncText from '../../components/TruncText.vue'
import { useCatalog } from '../../stores/catalog'
import { isActive } from '../../stores/profiles'
import { fmtAgo, fmtTime } from '../../util'

// menuFor: the profile whose "More actions" menu is open (its button says aria-expanded)
const props = defineProps<{ rows: Profile[]; loading: boolean; filtered: boolean; menuFor?: string | null }>()
const selected = defineModel<Set<string>>('selected', { required: true })
const cursor = defineModel<string | null>('cursor', { required: true })
const emit = defineEmits<{
  edit: [Profile]
  toggleRun: [Profile]
  live: [Profile]
  menu: [Profile, number, number, HTMLElement?]
  clearFilters: []
}>()

const catalog = useCatalog()
// 1600, not the spec's 1280: next to the 192 px drawer, ten columns below it leave the name about 20 characters
const wideQuery = matchMedia('(min-width: 1600px)')
const wide = ref(wideQuery.matches)
const onWide = (e: MediaQueryListEvent): void => void (wide.value = e.matches)
const ROW = computed(() => (wide.value ? 40 : 56))
const COLS = computed(() => (wide.value ? 10 : 7))
const OVERSCAN = 12
const scroller = ref<HTMLElement>()
const scrollTop = ref(0)
const viewport = ref(600)
const first = computed(() => Math.max(0, Math.floor(scrollTop.value / ROW.value) - OVERSCAN))
const last = computed(() => Math.min(props.rows.length, Math.ceil((scrollTop.value + viewport.value) / ROW.value) + OVERSCAN))
const visible = computed(() => props.rows.slice(first.value, last.value))

const allSelected = computed(() => props.rows.length > 0 && props.rows.every((p) => selected.value.has(p.id)))
const someSelected = computed(() => selected.value.size > 0 && !allSelected.value)

const RUNTIME_LABEL: Record<string, string> = {
  chromium: 'Desktop',
  chromium_mobile: 'Mobile emulation',
  android_avd: 'Android VM',
}
// tags shown as chips, the rest behind "+N"; below 1280 px the name needs the room: one "N tags" chip
const roomyQuery = matchMedia('(min-width: 1280px)')
const roomy = ref(roomyQuery.matches)
const onRoomy = (e: MediaQueryListEvent): void => void (roomy.value = e.matches)
const tagChips = computed(() => (roomy.value ? 2 : 0))

function template(p: Profile): string {
  return p.template_id ? (catalog.templateById.get(p.template_id)?.name ?? p.template_id) : 'Custom'
}
function browser(p: Profile): { version: string; title: string } {
  const b = p.browser_build_id ? catalog.buildById.get(p.browser_build_id) : catalog.defaultBuild
  if (!b) return { version: p.browser_build_id ? 'missing build' : 'default', title: '' }
  return { version: b.version, title: `${b.name}${p.browser_build_id ? '' : ' (default build)'}` }
}
function network(p: Profile): string {
  return p.network_id ? (catalog.networkById.get(p.network_id)?.name ?? 'missing network') : 'Host network'
}

function toggle(id: string): void {
  const s = new Set(selected.value)
  if (s.has(id)) s.delete(id)
  else s.add(id)
  selected.value = s
}

function toggleAll(): void {
  selected.value = allSelected.value ? new Set() : new Set(props.rows.map((p) => p.id))
}

function click(p: Profile, e: MouseEvent): void {
  if (e.shiftKey && cursor.value) {
    const ids = props.rows.map((r) => r.id)
    const [a, b] = [ids.indexOf(cursor.value), ids.indexOf(p.id)].sort((x, y) => x - y)
    if (a !== undefined && b !== undefined && a >= 0) selected.value = new Set([...selected.value, ...ids.slice(a, b + 1)])
  } else if (e.ctrlKey || e.metaKey) {
    toggle(p.id)
  }
  cursor.value = p.id
}

function menu(p: Profile, e: MouseEvent): void {
  cursor.value = p.id
  emit('menu', p, e.clientX, e.clientY)
}

function moreButton(p: Profile, e: MouseEvent): void {
  const el = e.currentTarget as HTMLElement
  const r = el.getBoundingClientRect()
  cursor.value = p.id
  emit('menu', p, r.right - 176, r.bottom + 4, el)
}

// Keep the cursor row on screen when it moves by keyboard.
watch(cursor, (id) => {
  const el = scroller.value
  const i = props.rows.findIndex((p) => p.id === id)
  if (!el || i < 0) return
  const row = ROW.value
  const top = i * row
  const header = 36
  if (top < el.scrollTop) el.scrollTop = top
  else if (top + row + header > el.scrollTop + el.clientHeight) el.scrollTop = top + row + header - el.clientHeight
})

let ro: ResizeObserver | undefined
onMounted(() => {
  wideQuery.addEventListener('change', onWide)
  roomyQuery.addEventListener('change', onRoomy)
  ro = new ResizeObserver(() => (viewport.value = scroller.value?.clientHeight ?? 600))
  if (scroller.value) ro.observe(scroller.value)
})
onBeforeUnmount(() => {
  wideQuery.removeEventListener('change', onWide)
  roomyQuery.removeEventListener('change', onRoomy)
  ro?.disconnect()
})
</script>

<template>
  <!-- as tall as its rows (never stretched to the bottom), scrolling inside once they fill the page -->
  <div ref="scroller" class="card min-h-0 shrink overflow-auto" @scroll="scrollTop = ($event.target as HTMLElement).scrollTop">
    <table class="tbl table-fixed" :class="wide ? 'min-w-[1180px]' : 'min-w-[860px]'" aria-label="Profiles" :aria-rowcount="rows.length + 1">
      <!-- OS/Device and Network grow with the table (they are cut first otherwise); Name keeps the rest -->
      <colgroup>
        <col class="w-10" /><col /><col v-if="wide" class="w-24" /><col class="w-[20%]" /><col v-if="wide" class="w-28" />
        <col class="w-[15%]" /><col v-if="wide" class="w-24" /><col class="w-28" /><col class="w-24" /><col class="w-[196px]" />
      </colgroup>
      <thead>
        <tr>
          <th>
            <input
              type="checkbox"
              aria-label="Select all shown profiles"
              :checked="allSelected"
              :indeterminate="someSelected"
              @change="toggleAll"
            />
          </th>
          <th>Name</th><th v-if="wide">Type</th><th>OS / Device</th><th v-if="wide">Browser</th><th>Network</th>
          <th v-if="wide">Group</th><th>Status</th><th>Last used</th><th>Actions</th>
        </tr>
      </thead>
      <tbody>
        <tr v-if="first > 0" :style="{ height: first * ROW + 'px' }" aria-hidden="true"><td :colspan="COLS" class="border-0 p-0" /></tr>
        <tr
          v-for="(p, i) in visible"
          :key="p.id"
          class="cursor-default"
          :class="{ 'outline-1 -outline-offset-1 outline-accent': p.id === cursor }"
          :style="{ height: ROW + 'px' }"
          :aria-selected="selected.has(p.id)"
          :aria-rowindex="first + i + 2"
          @click="click(p, $event)"
          @dblclick="emit('edit', p)"
          @contextmenu.prevent="menu(p, $event)"
        >
          <td>
            <input type="checkbox" :aria-label="`Select ${p.name}`" :checked="selected.has(p.id)" @click.stop @change="toggle(p.id)" />
          </td>
          <td>
            <div class="flex min-w-0 items-center gap-1">
              <span class="min-w-0 font-medium"><TruncText :text="p.name" :full="p.description || p.name" /></span>
              <InfoTip v-if="p.data_encrypted" label="encrypted" kind="info" lazy trigger-class="chip shrink-0" @click.stop>
                <template #trigger><Icon name="lock" :size="12" />encrypted</template>
                {{ p.status === 'ERROR' && p.status_reason?.includes('unencrypted') ? 'Its browser data could not be encrypted again and is open until its next run ends' : 'Its browser data is encrypted with a password while it is closed' }}
              </InfoTip>
              <!-- two tag chips and "+N", or one "N tags" chip below 1280 px -->
              <span v-for="t in p.tags.slice(0, tagChips)" :key="t" class="chip max-w-28 shrink-0 truncate">{{ t }}</span>
              <InfoTip v-if="p.tags.length > tagChips" :label="`${p.tags.length - tagChips} tags`" kind="info" lazy trigger-class="chip shrink-0" @click.stop>
                <template #trigger>
                  <template v-if="tagChips">+{{ p.tags.length - tagChips }}<span class="sr-only"> more tags</span></template>
                  <template v-else>{{ p.tags.length }} tag{{ p.tags.length === 1 ? '' : 's' }}</template>
                </template>
                <span class="flex flex-wrap gap-1"><span v-for="t in p.tags.slice(tagChips)" :key="t" class="chip">{{ t }}</span></span>
              </InfoTip>
            </div>
            <!-- below the wide layout: the Type, Browser and Group columns as a second line -->
            <div v-if="!wide" class="flex min-w-0 items-center gap-1 text-xs whitespace-nowrap text-muted">
              <span class="shrink-0">{{ RUNTIME_LABEL[p.runtime] ?? p.runtime }} ·</span>
              <TruncText :text="browser(p).version" :full="browser(p).title || undefined" />
              <span class="truncate">· {{ p.group_name }}</span>
            </div>
          </td>
          <td v-if="wide" class="truncate">{{ RUNTIME_LABEL[p.runtime] ?? p.runtime }}</td>
          <td><TruncText :text="template(p)" /></td>
          <td v-if="wide"><TruncText :text="browser(p).version" :full="browser(p).title || undefined" /></td>
          <td><TruncText :text="network(p)" /></td>
          <td v-if="wide" class="truncate">{{ p.group_name }}</td>
          <td><StatusBadge :status="p.status" :reason="p.status_reason" :of="p.name" /></td>
          <td><TruncText :text="fmtAgo(p.last_started_at)" :full="p.last_started_at ? fmtTime(p.last_started_at) : undefined" /></td>
          <td>
            <!-- one fixed layout: Start or Stop, Edit, ⋯, then Live view only while running (its slot at the end) -->
            <div class="flex items-center gap-1">
              <button
                class="btn btn-sm min-w-16"
                :disabled="p.status === 'STOPPING'"
                :aria-label="`${isActive(p) ? 'Stop' : 'Start'} ${p.name}`"
                @click.stop="emit('toggleRun', p)"
              >
                {{ isActive(p) ? 'Stop' : 'Start' }}
              </button>
              <button class="btn btn-text btn-sm px-2.5" :aria-label="`Edit ${p.name}`" @click.stop="emit('edit', p)">Edit</button>
              <button
                class="btn btn-icon btn-sm"
                aria-haspopup="menu"
                :aria-expanded="menuFor === p.id"
                :aria-label="`More actions for ${p.name}`"
                data-tip="More actions"
                @click.stop="moreButton(p, $event)"
              >
                <Icon name="more-horizontal" />
              </button>
              <button
                v-if="p.status === 'RUNNING'"
                class="btn btn-icon btn-sm"
                :aria-label="`Live view of ${p.name}`"
                data-tip="Live view"
                data-tip-end
                @click.stop="emit('live', p)"
              >
                <Icon name="eye" />
              </button>
            </div>
          </td>
        </tr>
        <tr v-if="last < rows.length" :style="{ height: (rows.length - last) * ROW + 'px' }" aria-hidden="true">
          <td :colspan="COLS" class="border-0 p-0" />
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="COLS" class="border-0">
            <p v-if="loading" class="py-10 text-center text-muted">Loading…</p>
            <EmptyState v-else-if="filtered" icon="filter" title="No profiles match these filters">
              <template #actions><button class="btn btn-tonal" @click="emit('clearFilters')">Clear filters</button></template>
            </EmptyState>
            <EmptyState v-else icon="users" title="No profiles match." text="Press n to create one." />
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
