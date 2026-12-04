<script setup lang="ts">
import { watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ConfirmHost from './components/ConfirmHost.vue'
import Toasts from './components/Toasts.vue'
import { useAuth } from './stores/auth'

const auth = useAuth()
const route = useRoute()
const router = useRouter()

// Session lost (401 from the API, or the event socket refused): back to the login page.
watch(
  () => auth.user,
  (user) => {
    if (!user && auth.loaded && !route.meta.public) {
      void router.push({ name: 'login', query: { next: route.fullPath } })
    }
  },
)
</script>

<template>
  <RouterView />
  <Toasts />
  <ConfirmHost />
</template>
