<script setup lang="ts">
import { storeToRefs } from 'pinia'
import { STOCK_SOURCES, type BrowserBuild, type ProfileEditable, type ValidationReport as Report } from '../../../api/types'
import Field from '../../../components/Field.vue'
import Icon from '../../../components/Icon.vue'
import ListInput from '../../../components/ListInput.vue'
import NumInput from '../../../components/NumInput.vue'
import { useCatalog } from '../../../stores/catalog'
import ValidationReport from './ValidationReport.vue'

defineProps<{ d: ProfileEditable; report: Partial<Report> | null; canValidate: boolean; validating: boolean }>()
const emit = defineEmits<{ validate: [] }>()
const { builds, defaultBuild } = storeToRefs(useCatalog())
const stock = (b: BrowserBuild) => STOCK_SOURCES.includes(b.source) // its binary is there: not "missing"
</script>

<template>
  <div class="space-y-5">
    <div class="grid gap-4 md:grid-cols-2">
      <Field label="Start URLs" path="start_urls" hint="One per line; http(s) or about:blank">
        <ListInput v-model="d.start_urls" multiline placeholder="https://example.com" />
      </Field>
      <div class="grid content-start gap-4">
        <Field label="Browser build" path="browser_build_id">
          <select v-model="d.browser_build_id" class="input">
            <option :value="null">Default ({{ defaultBuild?.version ?? 'no verified LDS build' }})</option>
            <option v-for="b in builds" :key="b.id" :value="b.id" :disabled="!b.available">
              {{ b.name }} {{ b.version }}{{ b.lds_patch ? (b.lds_patch.unverified ? ' · LDS build not verified, does not start' : ' · LDS build') : ' · not an LDS build, does not start' }}{{ b.available || stock(b) ? '' : ' (missing)' }}
            </option>
          </select>
        </Field>
        <Field label="Scheduler priority" path="priority" hint="-100 … 100, higher starts first">
          <input v-model.number="d.priority" class="input" type="number" min="-100" max="100" :step="1" required />
        </Field>
      </div>
      <Field
        label="CPU cores (affinity)"
        path="resource_limits.cpu_cores"
        help="The logical CPUs the browser runs on (Linux, Windows; at least 3). Empty: as many as hardwareConcurrency where that is below this host's count, so Web Workers find the cores the page is told about; else all of them"
      >
        <NumInput v-model="d.resource_limits.cpu_cores" :min="1" :max="256" :step="1" placeholder="as hardwareConcurrency" />
      </Field>
      <Field label="RAM limit (MiB)" path="resource_limits.ram_mb">
        <div class="relative">
          <NumInput v-model="d.resource_limits.ram_mb" :min="128" :step="128" placeholder="no limit" class="pr-12" />
          <span class="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 text-xs text-muted" aria-hidden="true">MiB</span>
        </div>
      </Field>
    </div>

    <ValidationReport :report="report">
      <template #actions>
        <button class="btn btn-tonal btn-sm" type="button" :disabled="!canValidate || validating" @click="emit('validate')">
          <Icon name="refresh-cw" :size="14" />{{ validating ? 'Validating…' : 'Re-validate saved profile' }}
        </button>
      </template>
    </ValidationReport>
  </div>
</template>
