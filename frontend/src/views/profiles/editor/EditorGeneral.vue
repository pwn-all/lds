<script setup lang="ts">
import { computed } from 'vue'
import type { DeviceTemplate, ProfileEditable } from '../../../api/types'
import Field from '../../../components/Field.vue'
import Icon from '../../../components/Icon.vue'
import InfoTip from '../../../components/InfoTip.vue'
import ListInput from '../../../components/ListInput.vue'
import { useCatalog } from '../../../stores/catalog'
import { useProfiles } from '../../../stores/profiles'
import { applyTemplate } from './draft'

const props = defineProps<{ d: ProfileEditable; isNew: boolean; running: boolean }>()
const catalog = useCatalog()
const profiles = useProfiles()

const byKind = computed(() => {
  const groups = new Map<string, DeviceTemplate[]>()
  for (const t of catalog.templates) groups.set(t.kind, [...(groups.get(t.kind) ?? []), t])
  return [...groups]
})
const template = computed(() => (props.d.template_id ? catalog.templateById.get(props.d.template_id) : undefined))

function pickTemplate(id: string): void {
  const t = catalog.templateById.get(id)
  if (!id || !t) props.d.template_id = null
  else if (props.isNew) applyTemplate(props.d, t)
  else props.d.template_id = id
}
</script>

<template>
  <div class="grid gap-4 md:grid-cols-2">
    <Field label="Name" path="name">
      <input v-model="d.name" class="input" maxlength="128" required autofocus />
    </Field>
    <Field label="Group" path="group_name">
      <input v-model.trim="d.group_name" class="input" list="profile-groups" maxlength="64" required />
      <datalist id="profile-groups">
        <option v-for="g in profiles.groups" :key="g.name" :value="g.name">{{ g.count }} profile(s)</option>
      </datalist>
    </Field>
    <Field label="Tags" path="tags" hint="Comma separated, up to 32">
      <ListInput v-model="d.tags" placeholder="qa, checkout" />
    </Field>
    <Field label="Runtime" path="runtime" :hint="running ? 'Stop the profile to change its runtime' : undefined">
      <select v-model="d.runtime" class="input" :disabled="running">
        <option value="chromium">Desktop browser (Chromium)</option>
        <option value="chromium_mobile">Mobile browser emulation (Chromium)</option>
        <option value="android_avd">Android VM (AVD)</option>
      </select>
    </Field>
    <Field label="Device template" path="template_id" class="md:col-span-2">
      <select class="input" :value="d.template_id ?? ''" @change="pickTemplate(($event.target as HTMLSelectElement).value)">
        <option value="">None (custom)</option>
        <optgroup v-for="[kind, list] in byKind" :key="kind" :label="kind">
          <option v-for="t in list" :key="t.id" :value="t.id">
            {{ t.name }}{{ t.compatibility.compatibility_preset ? ' — compatibility preset' : '' }}
          </option>
        </optgroup>
      </select>
    </Field>
    <div v-if="template" class="space-y-1.5 rounded-xl bg-low p-4 text-xs md:col-span-2">
      <div class="flex flex-wrap items-center gap-x-1.5 gap-y-1">
        <span><b>{{ template.compatibility.backend_label ?? template.backend }}</b> · OS {{ template.os }}</span>
        <InfoTip v-if="template.compatibility.compatibility_preset" kind="warn" label="Compatibility preset" trigger-class="chip-caveat">
          <template #trigger><Icon name="alert-triangle" :size="14" />Compatibility preset</template>
          compatibility preset — not a real {{ template.os === 'ios' ? 'iOS/WebKit' : 'device' }} runtime
        </InfoTip>
      </div>
      <p v-if="template.data.description" class="text-muted">{{ template.data.description }}</p>
      <p v-if="isNew" class="text-muted">The Browser and Device tabs were filled from this template.</p>
      <template v-else>
        <button type="button" class="btn btn-tonal btn-sm mt-1" @click="applyTemplate(d, template)">
          Replace environment with this template's values
        </button>
        <p class="text-muted">The Privacy tab (GPU identity, noise and its seed, CPU slowdown) is kept.</p>
      </template>
    </div>
    <Field label="Description" path="description" class="md:col-span-2">
      <textarea v-model="d.description" class="input" rows="2" maxlength="4000" />
    </Field>
    <Field label="Notes" path="notes" class="md:col-span-2">
      <textarea v-model="d.notes" class="input" rows="4" maxlength="20000" />
    </Field>
  </div>
</template>
