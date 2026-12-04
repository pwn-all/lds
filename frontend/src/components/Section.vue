<script setup lang="ts">
// The one section heading (design/SPEC.md §3.7): a region named by its title (the heading holds the title only), tips
// (#help), chips (#badges) and actions after it. Collapsible only where the spec says so; a closed one shows a summary
// of its values and opens for find-in-page (hidden=until-found) and when the caller forces it (an error inside).
import { computed, ref, useId } from 'vue'
import Icon from './Icon.vue'

const props = withDefaults(
  defineProps<{ hid: string; title: string; level?: 2 | 3; card?: boolean; collapsible?: boolean; defaultOpen?: boolean; summary?: string; forceOpen?: boolean }>(),
  { level: 2, defaultOpen: true, summary: undefined },
)
const bid = useId()
const open = ref(props.defaultOpen)
const isOpen = computed(() => !props.collapsible || props.forceOpen || open.value)
</script>

<template>
  <section :aria-labelledby="hid" class="sec" :class="{ card }">
    <header class="sec-head">
      <component :is="level === 3 ? 'h3' : 'h2'" :id="hid">
        <button v-if="collapsible" type="button" :aria-expanded="isOpen" :aria-controls="bid" @click="open = !isOpen">
          <Icon name="chevron-right" class="chev" />{{ title }}
        </button>
        <template v-else>{{ title }}</template>
      </component>
      <slot name="help" />
      <slot name="badges" />
      <span v-if="collapsible && summary" class="sec-summary">{{ summary }}</span>
      <span v-if="$slots.actions" class="sec-actions"><slot name="actions" /></span>
    </header>
    <div :id="bid" :hidden="isOpen ? undefined : 'until-found'" @beforematch="open = true"><slot /></div>
  </section>
</template>
