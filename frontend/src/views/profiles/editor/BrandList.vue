<script setup lang="ts">
import type { Brand } from '../../../api/types'
import Icon from '../../../components/Icon.vue'

// null (or absent in a stored profile): the build's own list (Chromium and the GREASE entry of its version; LDS patch feature ch_build_grease)
const model = defineModel<Brand[] | null>({ required: true })
defineProps<{ label: string }>()
</script>

<template>
  <fieldset class="min-w-0">
    <legend class="label mb-1">{{ label }}</legend>
    <label class="opt-label mb-1 text-xs">
      <input type="checkbox" :checked="!model" @change="model = ($event.target as HTMLInputElement).checked ? null : []" />
      The build's own (Chromium and the GREASE brand of its version)
    </label>
    <template v-if="model">
      <div v-for="(b, i) in model" :key="i" class="mb-1 flex items-center gap-1">
        <input v-model="b.brand" class="input" :aria-label="`${label} ${i + 1} brand`" placeholder="Brand" />
        <input v-model="b.version" class="input w-32 shrink-0 font-mono" :aria-label="`${label} ${i + 1} version`" placeholder="{major}" />
        <button type="button" class="btn btn-icon btn-sm" :aria-label="`Remove ${label} ${i + 1}`" data-tip="Remove" @click="model.splice(i, 1)">
          <Icon name="x" />
        </button>
      </div>
      <button type="button" class="btn btn-text btn-sm" @click="model.push({ brand: '', version: '' })"><Icon name="plus" />Add brand</button>
    </template>
  </fieldset>
</template>
