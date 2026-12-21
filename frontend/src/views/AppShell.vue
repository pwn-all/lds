<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { routeViewKey } from '../routeViewKey'
import { wsState } from '../api/events'
import ContextMenu from '../components/ContextMenu.vue'
import Icon from '../components/Icon.vue'
import type { IconName } from '../components/icons'
import Modal from '../components/Modal.vue'
import { useAuth } from '../stores/auth'
import { useCatalog } from '../stores/catalog'
import { useProfiles } from '../stores/profiles'
import { useUi } from '../stores/ui'
import { isTyping } from '../util'
import ChangePasswordForm from './settings/ChangePasswordForm.vue'
import LinkChooser from './LinkChooser.vue'

const auth = useAuth()
const catalog = useCatalog()
const profiles = useProfiles()
const ui = useUi()
const route = useRoute()
const router = useRouter()
const search = ref<HTMLInputElement>()
const userButton = ref<HTMLButtonElement>()
const userMenu = ref<{ x: number; y: number } | null>(null)
const passwordDialog = ref(false)

// Order unchanged; `group` starts a new hairline-separated group; Settings is pinned to the bottom (design/SPEC.md §5.1).
const nav: { name: string; label: string; icon: IconName; group?: boolean }[] = [
  { name: 'dashboard', label: 'Dashboard', icon: 'layout-dashboard' },
  { name: 'profiles', label: 'Profiles', icon: 'users' },
  { name: 'networks', label: 'Network Center', icon: 'globe' },
  { name: 'devices', label: 'Device Templates', icon: 'smartphone-nfc' },
  { name: 'device-lab', label: 'Device Lab', icon: 'flask-conical', group: true },
  { name: 'android', label: 'Android', icon: 'smartphone' },
  { name: 'camera', label: 'Camera Studio', icon: 'camera' },
  { name: 'diagnostics', label: 'Diagnostics', icon: 'stethoscope', group: true },
  { name: 'automation', label: 'Automation', icon: 'workflow' },
  { name: 'jobs', label: 'Jobs & Events', icon: 'history' },
  { name: 'settings', label: 'Settings', icon: 'settings', group: true },
]
const wsLabel = { open: 'Live', connecting: 'Connecting…', closed: 'Offline' }
const wsDot = { open: 'bg-ok', connecting: 'bg-accent', closed: 'bg-danger' }
const userItems = [
  { label: 'Change password', icon: 'key-round' as const, action: () => (passwordDialog.value = true) },
  { label: 'Log out', icon: 'log-out' as const, separator: true, action: () => void logout() },
]

function toggleUserMenu(): void {
  const r = userButton.value?.getBoundingClientRect()
  userMenu.value = userMenu.value || !r ? null : { x: r.right - 176, y: r.bottom + 4 }
}

function closeUserMenu(): void {
  userMenu.value = null
  userButton.value?.focus()
}

function onSearch(): void {
  if (route.name !== 'profiles') void router.push({ name: 'profiles' })
}

function onKey(e: KeyboardEvent): void {
  if (e.key === '/' && !isTyping(e) && ui.modalDepth === 0) {
    e.preventDefault()
    search.value?.focus()
  }
}

async function logout(): Promise<void> {
  try {
    await auth.logout()
  } catch (e) {
    ui.error(e, 'Logout failed')
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKey)
  catalog.loadAll().catch((e: unknown) => ui.error(e, 'Could not load reference data'))
})
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <!-- ≥ 1280 px a 192 px drawer, 768–1279 px an 80 px rail with icons over the full labels, below 768 px a scrolling
       row on top, so phones keep the full width for content -->
  <div class="flex h-full flex-col md:flex-row">
    <nav class="app-nav relative flex shrink-0 items-center overflow-x-auto bg-bg md:w-20 md:flex-col md:items-stretch md:overflow-y-auto xl:w-48" aria-label="Main">
      <div class="app-nav-brand flex shrink-0 items-center gap-2 px-3 md:justify-center xl:justify-start xl:px-4">
        <span class="grid size-7 place-items-center rounded-lg bg-accent-soft text-xs font-bold text-on-accent-soft" aria-hidden="true">LDS</span>
        <span class="text-sm font-semibold whitespace-nowrap md:sr-only xl:not-sr-only">Device Studio</span>
      </div>
      <template v-for="item in nav" :key="item.name">
        <div v-if="item.group" class="app-nav-sep" :class="{ 'md:mt-auto': item.name === 'settings' }" aria-hidden="true" />
        <RouterLink
          :to="{ name: item.name }"
          class="app-nav-item"
          active-class="app-nav-on font-semibold"
          :exact-active-class="item.name === 'dashboard' ? 'app-nav-on font-semibold' : ''"
        >
          <Icon :name="item.icon" :size="20" class="app-nav-icon" />
          <span>{{ item.label }}</span>
        </RouterLink>
      </template>
    </nav>

    <div class="flex min-h-0 min-w-0 flex-1 flex-col">
      <header class="flex h-14 shrink-0 items-center gap-3 px-4 xl:px-6">
        <label class="relative w-full max-w-[480px]">
          <span class="sr-only">Search profiles</span>
          <Icon name="search" class="pointer-events-none absolute top-1/2 left-4 -translate-y-1/2 text-muted" />
          <input
            ref="search"
            v-model="profiles.query"
            type="search"
            class="input h-10 rounded-full border-transparent bg-low pr-10 pl-10 focus:border-accent"
            placeholder="Search profiles…"
            @input="onSearch"
            @keydown.enter="onSearch"
            @keydown.esc="search?.blur()"
          />
          <kbd aria-hidden="true" class="kbd pointer-events-none absolute top-1/2 right-4 -translate-y-1/2 text-muted">/</kbd>
        </label>
        <div class="flex-1" />
        <span class="flex items-center gap-1.5 text-xs whitespace-nowrap text-muted" role="status">
          <span class="size-2 rounded-full" :class="wsDot[wsState]" aria-hidden="true" />
          <span class="sr-only">Event stream: </span>{{ wsLabel[wsState] }}
        </span>
        <button
          ref="userButton"
          class="btn btn-icon w-auto gap-2 rounded-full pr-2 pl-1 text-fg"
          :aria-expanded="!!userMenu"
          aria-haspopup="menu"
          @click="toggleUserMenu"
        >
          <span class="grid size-7 place-items-center rounded-full bg-accent-soft text-xs font-semibold text-on-accent-soft uppercase" aria-hidden="true">{{ auth.user?.charAt(0) }}</span>
          {{ auth.user }}<span class="sr-only"> account</span>
          <Icon name="chevron-down" />
        </button>
        <ContextMenu v-if="userMenu" :x="userMenu.x" :y="userMenu.y" :items="userItems" label="Account" :anchor="userButton" @close="closeUserMenu" />
      </header>
      <main class="relative min-h-0 flex-1 overflow-auto">
        <RouterView v-slot="{ Component, route: shown }">
          <component :is="Component" :key="routeViewKey(shown, 1)" />
        </RouterView>
      </main>
    </div>

    <LinkChooser />
    <Modal v-if="passwordDialog" title="Change password" size="sm" @close="passwordDialog = false">
      <ChangePasswordForm @done="passwordDialog = false" />
    </Modal>
  </div>
</template>

