<script setup lang="ts">
import { computed, ref } from 'vue'
import { apiUrl } from '../../../api/client'
import type { Profile, ProfileEditable } from '../../../api/types'
import Icon from '../../../components/Icon.vue'
import InfoTip from '../../../components/InfoTip.vue'
import Section from '../../../components/Section.vue'
import { isActive, useProfiles } from '../../../stores/profiles'
import { useUi } from '../../../stores/ui'
import CookiesDialog from '../CookiesDialog.vue'
import ExportDialog from '../ExportDialog.vue'
import SnapshotsDialog from '../SnapshotsDialog.vue'

const props = defineProps<{ d: ProfileEditable; profile: Profile | null }>()
const store = useProfiles()
const open = ref<'snapshots' | 'export' | 'cookies' | null>(null)
// Live status from the store: cookies are read and written by the running browser.
const running = computed(() => !!props.profile && (store.byId.get(props.profile.id) ?? props.profile).status === 'RUNNING')
const live = computed(() => (props.profile ? (store.byId.get(props.profile.id) ?? props.profile) : null))
const ui = useUi()
async function password(action: 'set' | 'change' | 'remove'): Promise<void> {
  try {
    await store.changePassword(props.profile!.id, action)
  } catch (e) {
    ui.error(e, 'Could not change the password')
  }
}
const cookiesUrl = (format: 'json' | 'netscape') =>
  apiUrl(`${store.path(props.profile!.id, '/cookies')}?format=${format}`).href
</script>

<template>
  <div class="space-y-5">
    <p v-if="d.runtime === 'android_avd'" class="note text-xs">
      Android VM profiles keep their data in the device; the settings below apply to browser profiles.
    </p>
    <div class="space-y-4">
      <fieldset aria-labelledby="st-3pc" data-tip-host>
        <div class="field-head">
          <span id="st-3pc" class="label">Third-party cookies</span>
          <InfoTip label="Third-party cookies">
            <dl>
              <dt>Block</dt>
              <dd>
                Cookies of other sites embedded in a page (iframes, images, scripts) are neither sent nor stored,
                as in Brave, Safari or Tor Browser. Default for new profiles. This also turns on Chromium's bounce tracking
                mitigation: a site you only pass through in a redirect, without interacting, loses its cookies and storage
                1–2 hours later. Chromium pref (Native).
              </dd>
              <dt>Allow</dt>
              <dd>Chromium's default, as in Chrome.</dd>
            </dl>
          </InfoTip>
        </div>
        <div class="seg">
          <label><input v-model="d.storage.third_party_cookies" type="radio" name="third-party-cookies" value="block" /><span>Block</span></label>
          <label><input v-model="d.storage.third_party_cookies" type="radio" name="third-party-cookies" value="allow" /><span>Allow</span></label>
        </div>
      </fieldset>
      <fieldset aria-labelledby="st-pw-store" data-tip-host>
        <div class="field-head">
          <span id="st-pw-store" class="label">Password store for saved passwords and cookies encryption</span>
          <InfoTip label="Password store">
            <dl>
              <dt>basic</dt>
              <dd>Chromium's built-in store. The profile stays portable: export/import and clones keep working on another machine.</dd>
              <dt>os_keyring</dt>
              <dd>Encrypted with the OS keyring of this user. Better protection on this host, but <b>not portable</b>: saved passwords and cookies cannot be decrypted after moving the profile.</dd>
            </dl>
          </InfoTip>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <div class="seg">
            <label><input v-model="d.storage.password_store" type="radio" name="password-store" value="basic" /><span>basic</span></label>
            <label><input v-model="d.storage.password_store" type="radio" name="password-store" value="os_keyring" /><span>os_keyring</span></label>
          </div>
          <span v-if="d.storage.password_store === 'os_keyring'" class="chip-caveat"><Icon name="alert-triangle" :size="14" />not portable</span>
        </div>
      </fieldset>
    </div>
    <div>
      <p class="label">Site data</p>
      <div class="opt" data-tip-host>
        <label class="opt-label"><input v-model="d.storage.ephemeral" type="checkbox" class="switch" /> Do not keep site data</label>
        <InfoTip label="Do not keep site data">
          Every start begins with an empty browser profile, and everything sites stored
          (cookies, storage, cache, history) is deleted when it stops. The environment, noise seed and network stay the
          same. Browser data stored before stays untouched and is used again when you turn this off.
        </InfoTip>
        <InfoTip kind="warn" label="Do not keep site data">
          While this is on, snapshots, restore and exports or clones with browser data are refused.
        </InfoTip>
      </div>
    </div>

    <Section v-if="d.runtime !== 'android_avd'" hid="h-storage-password" title="Password" :level="3">
      <template v-if="live" #help>
        <template v-if="live.data_encrypted">
          <InfoTip label="Password">
            The browser data and the profile's home (cookies, saved logins, site storage, client certificates) are
            encrypted while the profile is closed (scrypt + X25519 + AES-256-GCM) and opened with the password at every
            start.
          </InfoTip>
          <InfoTip kind="warn" label="Password">
            Snapshots, restore, and exports or clones with browser data are refused until the password is removed.
          </InfoTip>
        </template>
        <template v-else>
          <InfoTip kind="warn" label="Password">
            No password: the browser data is protected only by the file permissions of this machine.
          </InfoTip>
          <InfoTip label="Password">
            With a password it
            is encrypted while the profile is closed; starting the profile then asks for it.
          </InfoTip>
        </template>
      </template>
      <p v-if="!live" class="text-muted">Save the profile first.</p>
      <template v-else>
        <div class="flex flex-wrap items-center gap-2">
          <button type="button" class="btn" :disabled="isActive(live)" @click="password(live.data_encrypted ? 'change' : 'set')">
            {{ live.data_encrypted ? 'Change password…' : 'Set password…' }}
          </button>
          <button v-if="live.data_encrypted" type="button" class="btn btn-text danger" :disabled="isActive(live)" @click="password('remove')">Remove password…</button>
          <span v-if="isActive(live)" class="hint mt-0">Stop the profile to change its password.</span>
        </div>
      </template>
    </Section>

    <Section hid="h-storage-cookies" title="Cookies" :level="3">
      <p v-if="!profile" class="text-muted">Save the profile first.</p>
      <template v-else>
        <!-- the disabled reason and a security caveat before an export: always visible -->
        <p class="mb-3 text-xs text-muted">
          Export and import go through the running browser (start the profile first).
          <span class="text-warn">The files are not encrypted: anyone who has one can use these sessions.</span>
        </p>
        <div class="flex flex-wrap gap-2">
          <a class="btn" :aria-disabled="!running" :href="running ? cookiesUrl('json') : undefined" download><Icon name="download" />Export JSON</a>
          <a class="btn" :aria-disabled="!running" :href="running ? cookiesUrl('netscape') : undefined" download><Icon name="download" />Export cookies.txt</a>
          <button type="button" class="btn" @click="open = 'cookies'"><Icon name="upload" />Import cookies…</button>
        </div>
      </template>
    </Section>

    <Section hid="h-storage-snapshots" title="Snapshots and packages" :level="3">
      <p v-if="!profile" class="text-muted">Save the profile first.</p>
      <div v-else class="flex gap-2">
        <button type="button" class="btn" @click="open = 'snapshots'"><Icon name="history" />Snapshots…</button>
        <button type="button" class="btn" @click="open = 'export'"><Icon name="download" />Export package…</button>
      </div>
    </Section>
    <SnapshotsDialog v-if="profile && open === 'snapshots'" :profile="profile" @close="open = null" />
    <ExportDialog v-if="profile && open === 'export'" :profile="profile" @close="open = null" />
    <CookiesDialog v-if="profile && open === 'cookies'" :profile="profile" @close="open = null" />
  </div>
</template>

