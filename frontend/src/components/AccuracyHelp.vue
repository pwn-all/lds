<script setup lang="ts">
// The meanings of the accuracy chips, once per table with an Accuracy column (in its section head, not in a th). A
// visible "Accuracy" trigger, so it is told apart from the section's own (?); each meaning starts with the chip's label.
import Icon from './Icon.vue'
import InfoTip from './InfoTip.vue'
import { ACCURACY_LABELS } from './accuracy'
</script>

<template>
  <InfoTip label="Accuracy" trigger-class="chip">
    <template #trigger><Icon name="help-circle" :size="14" />Accuracy</template>
    <p v-for="[k, [chip, meaning]] in Object.entries(ACCURACY_LABELS)" :key="k">
      <span class="font-medium">{{ chip }}</span> ({{ meaning.slice(0, meaning.indexOf(':')) }}){{ meaning.slice(meaning.indexOf(':')) }}
    </p>
  </InfoTip>
</template>
