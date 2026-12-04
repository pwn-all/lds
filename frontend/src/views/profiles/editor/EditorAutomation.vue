<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api, wsUrl } from '../../../api/client'
import type { ProfileEditable } from '../../../api/types'
import CopyButton from '../../../components/CopyButton.vue'
import Field from '../../../components/Field.vue'
import Icon from '../../../components/Icon.vue'
import InfoTip from '../../../components/InfoTip.vue'
import Section from '../../../components/Section.vue'

const props = defineProps<{ d: ProfileEditable; profileId: string | null }>()
const settings = useRouter().resolve({ name: 'settings' }).href
const endpoint = computed(() => `${wsUrl(`profiles/${props.profileId ?? '{id}'}/cdp`)}?token=<API token>`)
const SPEEDS = [0.5, 0.75, 1.25, 1.5, 2]
// lds.runtime.input.motor_summary of the saved profile; the speed chosen here scales it
interface Motor { device: string; speed: number; wpm: number; fitts_b: number; press_ms: number; key_hold_ms: number }
const motor = ref<Motor | null>(null)
const pace = computed(() => {
  const m = motor.value
  if (!m) return null
  const k = (props.d.automation.input_speed ?? 1) / m.speed
  return { device: m.device, wpm: Math.round(m.wpm * k), bits: (k / m.fitts_b).toFixed(1), press: Math.round(m.press_ms),
    hold: Math.round(m.key_hold_ms) }
})
onMounted(async () => {
  if (props.profileId) motor.value = (await api<{ motor: Motor }>(`profiles/${props.profileId}/agent`).catch(() => null))?.motor ?? null
})
const snippet = computed(() => `browser = playwright.chromium.connect_over_cdp(\n    "${endpoint.value}")`)
</script>

<template>
  <div class="space-y-5">
    <div>
      <div class="opt" data-tip-host>
        <label class="opt-label"><input v-model="d.automation.cdp_enabled" type="checkbox" class="switch" /> Enable automation (agent tools and CDP)</label>
        <InfoTip label="Enable automation">
          Chromium opens no debugging port: Playwright connects only through the authenticated LDS relay, which requires a
          full API token and reaches the browser over the profile's private DevTools pipe. Takes
          effect on the next start.
        </InfoTip>
        <!-- what pages see, by state: a visible chip while automation shows (webdriver = true), an (i) while it is off -->
        <InfoTip v-if="!d.automation.cdp_enabled" kind="info" label="navigator.webdriver">
          Automation off: pages see <code>navigator.webdriver = false</code>; LDS's own control channel (live view,
          diagnostics) does not mark the profile as automated (stock --disable-blink-features=AutomationControlled).
        </InfoTip>
        <InfoTip v-else-if="!d.automation.stealth" kind="warn" label="navigator.webdriver" trigger-class="chip-caveat ml-2">
          <template #trigger><Icon name="alert-triangle" :size="14" />webdriver = true</template>
          With automation on, pages see <code>navigator.webdriver = true</code>, as the WebDriver specification requires for
          a browser under automation. Turn it off for manual work in the profile.
        </InfoTip>
      </div>
      <div class="opt ml-[46px]" data-tip-host>
        <label class="opt-label"><input v-model="d.automation.stealth" type="checkbox" class="switch" :disabled="!d.automation.cdp_enabled" /> Stealth mode</label>
        <InfoTip label="Stealth mode">
          <p>
            For testing and agents: pages see <code>navigator.webdriver = false</code>, and Chromium runs no page code
            (getters, Proxy traps, <code>Error.prepareStackTrace</code>) when it describes console messages and errors
            to the client. What the client itself does (exposed functions, scripts it injects, synthetic events) stays
            visible. Needs the LDS Chromium build; recorded in the audit log at every start and shown in
            Diagnostics. Takes effect on the next start.
          </p>
        </InfoTip>
        <InfoTip v-if="d.automation.cdp_enabled && d.automation.stealth" kind="warn" label="Stealth on" trigger-class="chip-caveat ml-2">
          <template #trigger><Icon name="alert-triangle" :size="14" />Stealth on</template>
          Stealth mode: the profile is under automation, but pages are not told so (<code>navigator.webdriver = false</code>).
        </InfoTip>
      </div>
    </div>

    <Section hid="h-playwright" title="Playwright" :level="3">
      <div class="flex items-start gap-1">
        <pre class="min-w-0 flex-1 overflow-x-auto rounded-lg bg-low px-3 py-2 font-mono text-xs">browser = playwright.chromium.connect_over_cdp(
    "{{ endpoint }}")</pre>
        <CopyButton :value="snippet" what="the Playwright snippet" />
      </div>
      <p class="hint">
        Create a full API token for Playwright or an automation token for MCP and the agent SDKs in <a :href="settings" target="_blank" rel="noopener" class="link">Settings → API tokens</a>.
      </p>
    </Section>

    <Section hid="h-agent-input" title="Agent input" :level="3">
      <template #help>
        <InfoTip label="Agent input">
          The agent tools (MCP, REST, SDKs, flows) click, type and scroll as a person on this device would: a mouse or
          trackpad path in Fitts' time, typing rhythm with key holds and Shift, a phone's taps and thumb typing. The motor
          profile is the device class's, drawn from this profile's seed; an action with <code>input: "instant"</code>
          sends its events at once. Takes effect on the next start.
        </InfoTip>
      </template>
      <div class="space-y-2">
        <Field label="Input speed" class="max-w-xs">
          <select v-model="d.automation.input_speed" class="input">
            <option :value="null">The profile's own</option>
            <option v-for="s in SPEEDS" :key="s" :value="s">{{ s }}× {{ s < 1 ? 'slower' : 'faster' }}</option>
          </select>
        </Field>
        <p v-if="pace" class="text-xs">
          Motor profile: {{ pace.device }}, about {{ pace.wpm }} words per minute, pointing at {{ pace.bits }} bit/s
          (Fitts' law), clicks held {{ pace.press }} ms, keys {{ pace.hold }} ms.
        </p>
      </div>
    </Section>
  </div>
</template>

