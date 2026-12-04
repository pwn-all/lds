<script setup lang="ts">
import { PERMISSION_NAMES, type PermissionSetting, type ProfileEditable } from '../../../api/types'
import InfoTip from '../../../components/InfoTip.vue'
import Section from '../../../components/Section.vue'

const props = defineProps<{ d: ProfileEditable }>()
const CHOICES: (PermissionSetting | 'unset')[] = ['unset', 'granted', 'denied', 'prompt']

function set(name: string, v: PermissionSetting | 'unset'): void {
  const next = { ...props.d.permissions }
  if (v === 'unset') delete next[name]
  else next[name] = v
  props.d.permissions = next
}
</script>

<template>
  <Section hid="h-permissions" title="Site permissions" :level="3">
    <template #help>
      <InfoTip label="Site permissions">
        Written into the profile's Chromium content settings (every site) before it starts; a choice made for one site inside the
        browser stays and takes precedence (new and ephemeral profiles have none). Unset: the browser's own setting (usually prompt). Chromium has no setting for clipboard-write
        and screen-wake-lock (always granted) and no prompt for background-sync and payment-handler: the validation warns.
      </InfoTip>
    </template>
    <table class="tbl tbl-dense">
      <thead>
        <tr><th>Permission</th><th v-for="c in CHOICES" :key="c" class="w-20 text-center">{{ c }}</th></tr>
      </thead>
      <tbody>
        <tr v-for="name in PERMISSION_NAMES" :key="name" class="h-9">
          <th scope="row" class="!static !h-9 !bg-transparent font-mono !font-normal !text-fg">{{ name }}</th>
          <td v-for="c in CHOICES" :key="c" class="text-center">
            <input
              type="radio"
              :name="`perm-${name}`"
              :aria-label="`${name}: ${c}`"
              :checked="(d.permissions[name] ?? 'unset') === c"
              @change="set(name, c)"
            />
          </td>
        </tr>
      </tbody>
    </table>
  </Section>
</template>
