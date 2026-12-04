<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../../../api/client'
import type { FontPresets, FontSet, ProfileEditable } from '../../../api/types'
import Field from '../../../components/Field.vue'
import Icon from '../../../components/Icon.vue'
import InfoTip from '../../../components/InfoTip.vue'
import ListInput from '../../../components/ListInput.vue'
import Section from '../../../components/Section.vue'
import { useUi } from '../../../stores/ui'

const props = defineProps<{ d: ProfileEditable }>()
const ui = useUi()

const data = ref<FontPresets | null>(null)
const preset = ref('')
const requested = ref('')
const substitute = ref('')
// the families this host has for the profile's OS: the font library's files of another OS never load in its sessions
const identity = computed(() => ({ user_agent: props.d.environment.user_agent ?? '', platform: props.d.environment.platform ?? '' }))
async function loadPresets(): Promise<void> {
  try {
    data.value = await api<FontPresets>(`profiles/font-presets?${new URLSearchParams(identity.value).toString()}`)
  } catch (e) {
    ui.error(e, 'Could not load the font presets')
  }
}
onMounted(loadPresets)
watch(() => [identity.value.user_agent, identity.value.platform], loadPresets)

const fonts = computed(() => props.d.environment.fonts as FontSet) // only while a set is on
// the set the server applies at launch to a profile that keeps this host's identity (font_presets.host_identity_fonts)
const hostIdentity = computed(() => {
  const e = props.d.environment
  return e.fonts || e.user_agent || e.client_hints || e.platform || e.mobile ? null : data.value?.host_identity ?? null
})
const fontKey = (name: string): string => name.replace(/\s/g, '').toLowerCase()
const installed = computed(() => new Set((data.value?.available ?? []).map(fontKey)))
const aliasesByName = computed(() => new Map(
  Object.entries(props.d.environment.fonts?.aliases ?? {}).map(([name, target]) => [fontKey(name), fontKey(target)]),
))
// what the next start draws each missing family with: the server's own rule (metric-compatible, else the most similar
// installed family of its kind, measured as present), asked again whenever the list changes
const suggested = ref<Record<string, { family: string; how: string }>>({})
let asked = 0
watch(
  () => [props.d.environment.fonts?.auto_substitute, props.d.environment.fonts?.android, identity.value.user_agent, identity.value.platform, ...(props.d.environment.fonts?.families ?? [])],
  async () => {
    const set = props.d.environment.fonts
    const ticket = ++asked
    if (!set?.auto_substitute || set.android || !set.families.length) {
      suggested.value = {}
      return
    }
    try {
      const r = await api<{ substitutions: Record<string, { family: string; how: string }> }>(
        'profiles/font-substitutions', { method: 'POST', body: { families: set.families, ...identity.value } },
      )
      if (ticket === asked) suggested.value = r.substitutions
    } catch (e) {
      if (ticket === asked) ui.error(e, 'Could not check the font substitutions')
    }
  },
  { immediate: true },
)
const automatic = computed(() => {
  const set = props.d.environment.fonts
  if (!set?.auto_substitute || set.android) return []
  const known = new Map(Object.entries(suggested.value).map(([name, s]) => [fontKey(name), s]))
  const pinned = new Set((set.faces ?? []).map(({ family }) => fontKey(family)))
  return set.families.flatMap((name) => {
    const key = fontKey(name)
    const s = known.get(key)
    return s && !pinned.has(key) && !aliasesByName.value.has(key) ? [{ name, target: s.family, how: s.how }] : []
  })
})
const automaticNames = computed(() => new Set(automatic.value.map(({ name }) => fontKey(name))))
const canSubstitute = computed(() =>
  requested.value.trim() && installed.value.has(fontKey(substitute.value))
  && fontKey(requested.value) !== fontKey(substitute.value),
)
const isMissing = (f: string): boolean => {
  const key = fontKey(f)
  const target = aliasesByName.value.get(key)
  return !installed.value.has(key) && !automaticNames.value.has(key) && !(target && installed.value.has(target))
}
const missing = computed(() => (data.value && props.d.environment.fonts ? fonts.value.families.filter(isMissing) : []))

function toggle(on: boolean): void {
  props.d.environment.fonts = on ? { families: [], aliases: {}, auto_substitute: true } : null
}
async function applyPreset(id: string): Promise<void> {
  const p = data.value?.presets.find((x) => x.id === id)
  preset.value = ''
  if (!p) return
  if (fonts.value.families.length && !(await ui.confirm({ title: `Replace the font list with ${p.name}?`, message: 'The families and aliases now in the list are replaced.', confirmLabel: 'Replace' }))) {
    return
  }
  props.d.environment.fonts = {
    families: [...p.families], aliases: { ...p.aliases }, android: p.android ?? null,
    auto_substitute: !p.android,
  }
}
function removeMissing(): void {
  const gone = new Set(missing.value.map(fontKey))
  const aliases = Object.fromEntries(Object.entries(fonts.value.aliases).filter(([k]) => !gone.has(fontKey(k))))
  props.d.environment.fonts = {
    ...fonts.value, families: fonts.value.families.filter((f) => !gone.has(fontKey(f))), aliases,
  }
}
function applySubstitution(): void {
  if (!canSubstitute.value || fonts.value.android) return
  const families = fonts.value.families
  const key = fontKey(requested.value)
  const existing = families.find((name) => fontKey(name) === key)
  const name = existing ?? requested.value.trim()
  const aliases = Object.fromEntries(Object.entries(fonts.value.aliases).filter(([k]) => fontKey(k) !== key))
  props.d.environment.fonts = {
    ...fonts.value, families: existing ? families : [...families, name], aliases: { ...aliases, [name]: substitute.value },
  }
  requested.value = ''
  substitute.value = ''
}
function removeSubstitution(name: string): void {
  const aliases = { ...fonts.value.aliases }
  delete aliases[name]
  props.d.environment.fonts = { ...fonts.value, aliases }
}
</script>

<template>
  <div class="space-y-5">
    <div class="opt" data-tip-host>
      <label class="opt-label">
        <input type="checkbox" class="switch" :checked="d.environment.fonts !== null" @change="toggle(($event.target as HTMLInputElement).checked)" />
        Restrict fonts to a set
      </label>
      <InfoTip label="Restrict fonts to a set">
        Use a profile-specific font set for CSS and Canvas on Linux. Font substitutions select the
        actual family used for rendering.
      </InfoTip>
      <InfoTip v-if="hostIdentity" kind="warn" label="Restrict fonts to a set">
        This machine lacks part of the fonts a Linux desktop has (DejaVu, Liberation, Noto, Noto Color Emoji). Without a set,
        User-Agent, Client Hints, platform or mobile mode, this profile shows this machine's families plus those the font
        library has ({{ hostIdentity.families.length }} families), from its next start.
      </InfoTip>
    </div>

    <template v-if="d.environment.fonts">
      <Field
        label="Preset like an OS"
        class="md:w-1/2"
        help="The families a default installation offers, approximately; a Device Lab snapshot gives a real device's set. LDS ships no fonts: Windows and Apple fonts are yours to install or upload (Device Lab → Font library) under their licence."
      >
        <select v-model="preset" class="input" :disabled="!data" @change="applyPreset(preset)">
          <option value="">Choose a preset…</option>
          <option v-for="p in data?.presets ?? []" :key="p.id" :value="p.id">{{ p.name }} ({{ p.families.length }} families)</option>
        </select>
      </Field>

      <Field label="Families" path="environment.fonts.families" hint="One per line, as fontconfig names them">
        <ListInput v-model="fonts.families" multiline placeholder="DejaVu Sans" />
      </Field>

      <div v-if="missing.length" class="note note-warn space-y-2 text-xs" role="status">
        <div class="flex items-center gap-1">
          <Icon name="alert-triangle" :size="14" class="text-warn-icon" />
          <span class="font-semibold">{{ missing.length }} of {{ fonts.families.length }} families need a font</span>.
          <InfoTip label="Missing fonts">Add a substitution, install the font, or upload it to the font library.</InfoTip>
        </div>
        <p class="font-mono break-words">{{ missing.join(', ') }}</p>
        <button type="button" class="btn btn-text btn-sm -ml-3" @click="removeMissing">Remove missing families</button>
      </div>
      <p v-else-if="data && fonts.families.length" class="flex items-center gap-1.5 text-xs text-muted" role="status">
        <Icon name="check" :size="14" class="text-ok" />
        Every configured family has a font or a substitution.
      </p>

      <Section hid="h-font-substitutions" title="Font substitutions" :level="3">
        <div class="space-y-3">
          <p v-if="fonts.android" class="text-xs text-muted">Android substitutions follow the selected fonts.xml.</p>
          <label v-else class="opt-label">
            <input v-model="fonts.auto_substitute" type="checkbox" class="switch" />
            Choose compatible substitutions automatically
          </label>
          <div v-if="automatic.length" class="rounded-xl bg-low px-4 py-3 text-xs">
            <p class="mb-1 text-muted">Expected on next start</p>
            <ul class="space-y-0.5 font-mono">
              <li v-for="{ name, target, how } in automatic" :key="name">
                {{ name }} → {{ target }} <span class="text-muted">({{ how === 'metric' ? 'metric-compatible' : `similar ${how}` }})</span>
              </li>
            </ul>
          </div>
          <div v-if="!fonts.android" class="flex flex-wrap items-end gap-2">
            <Field label="Requested family" path="environment.fonts.aliases" class="min-w-40 flex-1">
              <input v-model="requested" class="input" maxlength="128" />
            </Field>
            <Field label="Render with" class="min-w-40 flex-1">
              <select v-model="substitute" class="input" :disabled="!data">
                <option value="">Choose a family…</option>
                <option v-for="family in data?.available ?? []" :key="family" :value="family">{{ family }}</option>
              </select>
            </Field>
            <button type="button" class="btn btn-tonal" :disabled="!canSubstitute" @click="applySubstitution">
              Set substitution
            </button>
          </div>
          <ul v-if="Object.keys(fonts.aliases).length" class="list rounded-xl bg-low text-xs">
            <li v-for="(target, name) in fonts.aliases" :key="name" class="!min-h-9 !py-1">
              <span class="min-w-0 flex-1 font-mono break-words">{{ name }} → {{ target }}</span>
              <button v-if="!fonts.android" type="button" class="btn btn-text btn-sm danger" :aria-label="`Remove substitution for ${name}`"
                @click="removeSubstitution(name)">Remove</button>
            </li>
          </ul>
        </div>
      </Section>
    </template>
  </div>
</template>
