<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, type Component } from 'vue'
import { api, ApiError } from '../../../api/client'
import type { Profile, ProfileEditable, ValidationReport } from '../../../api/types'
import CaveatsChip from '../../../components/CaveatsChip.vue'
import Icon from '../../../components/Icon.vue'
import Modal from '../../../components/Modal.vue'
import StatusBadge from '../../../components/StatusBadge.vue'
import { provideFieldErrors } from '../../../components/fieldErrors'
import { nextTab } from '../../../components/tabs'
import { useCatalog } from '../../../stores/catalog'
import { isActive, useProfiles } from '../../../stores/profiles'
import { useUi } from '../../../stores/ui'
import { clone } from '../../../util'
import {
  GATEWAY_KINDS,
  applyTemplate,
  changedFields,
  cleaned,
  draftFrom,
  emptyDraft,
  identityMode,
  leaveAndroidDefaults,
} from './draft'
import EditorAdvanced from './EditorAdvanced.vue'
import EditorAutomation from './EditorAutomation.vue'
import EditorBrowser from './EditorBrowser.vue'
import EditorCamera from './EditorCamera.vue'
import EditorDevice from './EditorDevice.vue'
import EditorFonts from './EditorFonts.vue'
import EditorGeneral from './EditorGeneral.vue'
import EditorNetwork from './EditorNetwork.vue'
import EditorPermissions from './EditorPermissions.vue'
import EditorPrivacy from './EditorPrivacy.vue'
import EditorStorage from './EditorStorage.vue'

const props = defineProps<{ profileId: string | null; templateId?: string | null }>()
const emit = defineEmits<{ close: []; created: [id: string] }>()

const ui = useUi()
const catalog = useCatalog()
const store = useProfiles()

const TABS: Record<string, Component> = {
  General: EditorGeneral,
  Browser: EditorBrowser,
  Device: EditorDevice,
  Fonts: EditorFonts,
  Privacy: EditorPrivacy,
  Network: EditorNetwork,
  Camera: EditorCamera,
  Permissions: EditorPermissions,
  Storage: EditorStorage,
  Automation: EditorAutomation,
  Advanced: EditorAdvanced,
}
// Which tab shows a field, to point 422 errors at the right place.
const TAB_OF: [string, string][] = [
  ['environment.viewport', 'Device'],
  ['environment.screen', 'Device'],
  ['environment.device_scale_factor', 'Device'],
  ['environment.platform', 'Device'],
  ['environment.hardware_concurrency', 'Device'],
  ['environment.device_memory', 'Device'],
  ['environment.color_depth', 'Device'],
  ['environment.touch', 'Device'],
  ['environment.max_touch_points', 'Device'],
  ['environment.geolocation', 'Device'],
  ['environment.vendor', 'Device'],
  ['environment.webgl_caps', 'Device'],
  ['environment.fonts', 'Fonts'],
  ['environment.disable_background_networking', 'Privacy'],
  ['environment.block_sensors', 'Privacy'],
  ['environment.webgl_identity', 'Privacy'],
  ['environment.noise', 'Privacy'],
  ['environment.noise_seed', 'Privacy'],
  ['environment.noise_readback', 'Privacy'],
  ['environment.cpu_throttling_rate', 'Privacy'],
  ['environment.block_trackers', 'Network'],
  ['environment.quic', 'Network'],
  ['environment.tls_min_version', 'Network'],
  ['environment', 'Browser'],
  ['network_id', 'Network'],
  ['isolation', 'Network'],
  ['camera_id', 'Camera'],
  ['media', 'Camera'],
  ['permissions', 'Permissions'],
  ['storage', 'Storage'],
  ['automation', 'Automation'],
  ['start_urls', 'Advanced'],
  ['priority', 'Advanced'],
  ['resource_limits', 'Advanced'],
  ['browser_build_id', 'Advanced'],
]

const tab = ref('General')
// tabs (APG): one Tab stop, the arrow keys, Home and End move and select; vertical from 768 px, a row below
const wideQuery = matchMedia('(min-width: 768px)')
const wideTabs = ref(wideQuery.matches)
const onWide = (e: MediaQueryListEvent): void => void (wideTabs.value = e.matches)
wideQuery.addEventListener('change', onWide)
onBeforeUnmount(() => wideQuery.removeEventListener('change', onWide))
function onTabKey(e: KeyboardEvent): void {
  const next = nextTab(e, Object.keys(TABS), tab.value)
  if (!next) return
  tab.value = next
  void nextTick(() => document.getElementById(`tab-${tab.value}`)?.focus())
}
const profile = ref<Profile | null>(null)
const original = ref<ProfileEditable>(emptyDraft())
const draft = ref<ProfileEditable>(emptyDraft())
const report = ref<Partial<ValidationReport> | null>(null)
const errors = ref<Record<string, string>>({})
const loading = ref(!!props.profileId)
const saving = ref(false)
const validating = ref(false)
provideFieldErrors(errors)

const dirty = computed(() => JSON.stringify(original.value) !== JSON.stringify(draft.value))
const running = computed(() => !!profile.value && isActive(profile.value))
const errorList = computed(() =>
  Object.entries(errors.value).map(([path, msg]) => ({
    path: path || 'request',
    msg,
    tab: TAB_OF.find(([prefix]) => path === prefix || path.startsWith(prefix + '.'))?.[1] ?? 'General',
  })),
)
// The conditional (!) of every tab whose condition holds now, by field label (design/SPEC.md §3.20): only the active
// tab is mounted, so the list is computed here from the draft, never collected from the tabs.
const caveats = computed(() => {
  const d = draft.value
  const e = d.environment
  const net = d.network_id ? catalog.networkById.get(d.network_id) : undefined
  const cam = d.camera_id ? catalog.cameraById.get(d.camera_id) : undefined
  const android = d.runtime === 'android_avd'
  const gateway = !!net && GATEWAY_KINDS.includes(net.kind)
  const all: [tab: string, label: string, kind: 'warn' | 'block', on: boolean][] = [
    ['Privacy', 'GPU identity mode', 'block', identityMode(e.webgl_identity) !== 'host'],
    ['Privacy', 'Noise mode', 'block', e.noise === 'profile'],
    ['Privacy', 'Noise on getImageData too', 'block', e.noise === 'profile' && !!e.noise_readback],
    ['Browser', 'WebRTC IP handling', 'warn', e.webrtc_policy === 'off'],
    ['Browser', 'WebGL', 'warn', e.webgl === 'swiftshader'],
    ['Network', 'Network', 'block', !!net?.compatibility.requires_os_isolation],
    ['Network', 'Block trackers and ads by domain', 'warn', android || (!!e.block_trackers && !gateway)],
    ['Storage', 'Password store', 'warn', d.storage.password_store === 'os_keyring'],
    ['Automation', 'Enable automation', 'warn', d.automation.cdp_enabled && !d.automation.stealth],
    ['Automation', 'Stealth mode', 'warn', d.automation.cdp_enabled && d.automation.stealth],
    ['Camera', 'Virtual camera', 'warn', !!cam?.compatibility.visibility],
  ]
  return all.filter((c) => c[3]).map(([t, label, kind]) => ({ tab: t, label, kind, go: () => void goTo(t, label) }))
})
const caveatTabs = computed(() => new Set(caveats.value.map((c) => c.tab)))

/** Switch to a tab, then scroll to and focus the field labelled `label` (a <label>, or a fieldset's legend or label). */
async function goTo(name: string, label: string): Promise<void> {
  document.querySelector<HTMLElement>(':popover-open')?.hidePopover() // the caveat list that was clicked
  tab.value = name
  await nextTick()
  const heads = [...(document.getElementById(`panel-${name}`)?.querySelectorAll('label, legend, fieldset .label') ?? [])]
  const text = (el: Element): string => el.textContent?.trim() ?? ''
  const head = heads.find((el) => text(el) === label) ?? heads.find((el) => text(el).startsWith(label))
  const ctl = head instanceof HTMLLabelElement ? head.control : head?.closest('fieldset')?.querySelector('input, select, textarea')
  ;(ctl ?? head)?.scrollIntoView({ block: 'center' })
  ;(ctl as HTMLElement | null | undefined)?.focus({ preventScroll: true })
}

async function toValidation(): Promise<void> {
  tab.value = 'Advanced'
  await nextTick()
  document.getElementById('h-validation')?.scrollIntoView({ block: 'start' })
}

// Each tab gets only the props it declares (anything else would leak into DOM attributes).
const tabProps = computed(() => {
  const d = draft.value
  switch (tab.value) {
    case 'General':
      return { d, isNew: !profile.value, running: running.value }
    case 'Privacy':
      return { d, isNew: !profile.value }
    case 'Network':
    case 'Storage':
      return { d, profile: profile.value }
    case 'Automation':
      return { d, profileId: profile.value?.id ?? null }
    case 'Advanced':
      return { d, report: report.value, canValidate: !!profile.value, validating: validating.value, onValidate: validate }
    default:
      return { d }
  }
})

function adopt(p: Profile): void {
  profile.value = p
  original.value = draftFrom(p)
  draft.value = clone(original.value)
  report.value = p.validation
}

onMounted(async () => {
  void store.loadGroups().catch(() => undefined)
  try {
    if (props.profileId) {
      adopt(await api<Profile>(store.path(props.profileId)))
    } else if (props.templateId) {
      if (!catalog.templates.length) await catalog.loadTemplates()
      const t = catalog.templateById.get(props.templateId)
      if (t) {
        applyTemplate(draft.value, t)
        draft.value.name = t.name
        original.value = clone(draft.value)
      }
    }
  } catch (e) {
    ui.error(e, 'Could not load the profile')
    emit('close')
  } finally {
    loading.value = false
  }
})

async function save(): Promise<void> {
  saving.value = true
  errors.value = {}
  try {
    const body = cleaned(draft.value)
    let p: Profile
    if (profile.value) {
      const changes = changedFields(original.value, body)
      if (!Object.keys(changes).length) {
        ui.toast({ kind: 'info', title: 'No changes to save' })
        return
      }
      p = await api<Profile>(store.path(profile.value.id), { method: 'PATCH', body: changes })
    } else {
      leaveAndroidDefaults(body)
      p = await api<Profile>('profiles', { method: 'POST', body })
      emit('created', p.id)
    }
    adopt(p)
    store.upsert(p)
    ui.toast({
      kind: p.validation_state === 'invalid' ? 'error' : 'success',
      title: `Saved ${p.name}`,
      message: `Validation: ${p.validation_state}${p.validation.issues?.length ? ` (${p.validation.issues.length} issue(s), see Advanced)` : ''}`,
    })
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) {
      errors.value = Object.keys(e.fieldErrors).length ? e.fieldErrors : { '': e.message }
      tab.value = errorList.value[0]?.tab ?? tab.value
    }
    ui.error(e, 'Profile not saved')
  } finally {
    saving.value = false
  }
}

async function validate(): Promise<void> {
  if (!profile.value) return
  validating.value = true
  try {
    report.value = await api<ValidationReport>(store.path(profile.value.id, '/validate'), { method: 'POST' })
    ui.toast({ kind: 'info', title: `Validation: ${report.value.state}` })
  } catch (e) {
    ui.error(e, 'Validation failed')
  } finally {
    validating.value = false
  }
}

async function close(): Promise<void> {
  if (dirty.value && !(await ui.confirm({ title: 'Discard changes?', message: 'The profile has unsaved changes.', confirmLabel: 'Discard', danger: true }))) {
    return
  }
  emit('close')
}
</script>

<template>
  <Modal :title="profile ? `Edit profile — ${profile.name}` : 'New profile'" size="form" fixed @close="close">
    <template #header>
      <StatusBadge v-if="profile" :status="profile.status" :reason="profile.status_reason" />
      <!-- the saved profile's validation: a click shows its report (Advanced) -->
      <button v-if="report?.state" type="button" class="rounded-full" @click="toValidation">
        <span class="sr-only">Validation report: </span><StatusBadge :status="report.state" />
      </button>
      <CaveatsChip :items="caveats" />
    </template>
    <p v-if="loading" class="py-10 text-center text-muted">Loading…</p>
    <!-- below 768 px the tabs are a scrolling row above the form (320 px reflow) -->
    <form v-else id="profile-form" class="flex min-h-[28rem] gap-6 max-md:flex-col max-md:gap-4" @submit.prevent="save">
      <div
        role="tablist"
        :aria-orientation="wideTabs ? 'vertical' : 'horizontal'"
        aria-label="Profile sections"
        class="tabs-v sticky top-0 z-[1] self-start bg-surface max-md:w-full max-md:flex-row max-md:overflow-x-auto max-md:pb-1"
        @keydown="onTabKey"
      >
        <button
          v-for="name in Object.keys(TABS)"
          :id="`tab-${name}`"
          :key="name"
          type="button"
          role="tab"
          :tabindex="tab === name ? 0 : -1"
          :aria-selected="tab === name"
          :aria-controls="tab === name ? `panel-${name}` : undefined"
          :class="{ 'font-semibold': tab === name }"
          @click="tab = name"
        >
          <span class="flex-1">{{ name }}</span>
          <span v-if="errorList.some((e) => e.tab === name)" class="size-1.5 rounded-full bg-danger" aria-label="has errors" />
          <span v-else-if="caveatTabs.has(name)" class="size-1.5 rounded-full bg-warn-icon" aria-hidden="true" />
        </button>
      </div>
      <div class="min-w-0 flex-1">
        <div v-if="errorList.length" class="note note-danger mb-4 text-xs" role="alert">
          <p class="mb-1 flex items-center gap-1.5 font-semibold"><Icon name="alert-octagon" :size="14" />The server rejected these fields:</p>
          <ul class="space-y-0.5">
            <li v-for="e in errorList" :key="e.path">
              <button type="button" class="link font-medium" @click="tab = e.tab">{{ e.tab }}</button>
              · <span class="font-mono">{{ e.path }}</span>: {{ e.msg }}
            </li>
          </ul>
        </div>
        <div :id="`panel-${tab}`" role="tabpanel" :aria-labelledby="`tab-${tab}`">
          <component :is="TABS[tab]" v-bind="tabProps" />
        </div>
      </div>
    </form>
    <template #footer>
      <span v-if="dirty" class="chip-caveat mr-auto">Unsaved changes</span>
      <button type="button" class="btn btn-text" @click="close">Close</button>
      <button class="btn btn-primary" form="profile-form" :disabled="saving || loading">
        {{ saving ? 'Saving…' : profile ? 'Save' : 'Create profile' }}
      </button>
    </template>
  </Modal>
</template>
