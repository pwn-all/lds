<script setup lang="ts">
defineProps<{ title: string }>()
const logo = new URL('favicon.svg', document.baseURI).href
</script>

<template>
  <main class="flex min-h-full items-center justify-center bg-bg p-4">
    <div class="card w-full max-w-[400px] rounded-2xl p-8 shadow-e1">
      <div class="mb-6 flex items-center gap-3">
        <img :src="logo" alt="" class="size-8" />
        <div>
          <p class="text-xs text-muted">Local Device Studio</p>
          <h1 class="text-xl font-semibold">{{ title }}</h1>
        </div>
      </div>
      <slot />
    </div>
  </main>
</template>
