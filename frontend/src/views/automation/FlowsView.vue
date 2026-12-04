<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '../../api/client'
import EmptyState from '../../components/EmptyState.vue'
import Field from '../../components/Field.vue'
import FilePicker from '../../components/FilePicker.vue'
import Icon from '../../components/Icon.vue'
import PageHeader from '../../components/PageHeader.vue'
import Section from '../../components/Section.vue'
import { useUi } from '../../stores/ui'
import FlowRunPanel from './FlowRunPanel.vue'
import FlowStepEditor from './FlowStepEditor.vue'
import type { AutomationFlow, AutomationStep, ModuleLibrary } from './flowTypes'

const ui = useUi()
const route = useRoute()
const flows = ref<AutomationFlow[]>([])
const library = ref<ModuleLibrary>()
const moduleNames = computed(() => library.value?.modules.map((m) => m.name) ?? [])
const file = ref<File>()
const moduleInput = ref<InstanceType<typeof FilePicker>>()
const busy = ref(false)
const moduleBusy = ref(false)
const ready = ref(false)
const saved = ref<AutomationFlow>()
const name = ref('')
const description = ref('')
const steps = ref<{ key: number; data: AutomationStep }[]>([])
let stepKey = 0
const draft = computed(() => ({
  name: name.value.trim(),
  description: description.value,
  steps: steps.value.map(({ data }) => data),
}))
const dirty = computed(() => {
  if (!saved.value) return Boolean(name.value || description.value || steps.value.length)
  const flow = saved.value
  return JSON.stringify(draft.value) !== JSON.stringify({
    name: flow.name.trim(), description: flow.description, steps: flow.steps,
  })
})

function loadDraft(flow?: AutomationFlow): void {
  saved.value = flow
  name.value = flow?.name ?? ''
  description.value = flow?.description ?? ''
  steps.value = (flow?.steps ?? []).map((data) => ({ key: stepKey++, data: JSON.parse(JSON.stringify(data)) }))
}

async function select(flow?: AutomationFlow): Promise<void> {
  if (busy.value) return
  if (dirty.value && !await ui.confirm({ title: 'Discard unsaved changes?', message: 'Changes to this draft will be lost.', danger: true })) return
  loadDraft(flow)
}

function move(index: number, delta: number): void {
  const [row] = steps.value.splice(index, 1)
  if (row) steps.value.splice(index + delta, 0, row)
}

async function save(): Promise<void> {
  if (busy.value || !draft.value.name) return
  busy.value = true
  const id = saved.value?.id
  try {
    const result = await api<AutomationFlow>(id ? `automation/flows/${id}` : 'automation/flows', {
      method: id ? 'PUT' : 'POST',
      body: draft.value,
    })
    flows.value = [...flows.value.filter((f) => f.id !== result.id), result].sort((a, b) => a.name.localeCompare(b.name))
    loadDraft(result)
    ui.toast({ kind: 'success', title: 'Flow saved' })
  } catch (e) {
    ui.error(e, 'Could not save the flow')
  } finally {
    busy.value = false
  }
}

async function remove(): Promise<void> {
  const flow = saved.value
  if (!flow || busy.value || !await ui.confirm({ title: 'Delete flow?', message: flow.name, danger: true })) return
  busy.value = true
  try {
    await api(`automation/flows/${flow.id}`, { method: 'DELETE' })
    flows.value = flows.value.filter((f) => f.id !== flow.id)
    loadDraft()
  } catch (e) {
    ui.error(e, 'Could not delete the flow')
  } finally {
    busy.value = false
  }
}

async function changeModule(method: 'POST' | 'DELETE', module?: string): Promise<void> {
  if (moduleBusy.value) return
  if (method === 'DELETE' && !await ui.confirm({ title: 'Delete module?', message: module ?? '', danger: true })) return
  moduleBusy.value = true
  try {
    const body = new FormData()
    if (method === 'POST' && file.value) body.set('file', file.value)
    await api(module ? `automation/modules/${encodeURIComponent(module)}` : 'automation/modules', {
      method, body: method === 'POST' ? body : undefined,
    })
    library.value = await api<ModuleLibrary>('automation/modules')
    file.value = undefined
    moduleInput.value?.clear()
  } catch (e) {
    ui.error(e, 'Could not change the module library')
  } finally {
    moduleBusy.value = false
  }
}

onMounted(async () => {
  const [flowResult, moduleResult] = await Promise.allSettled([
    api<AutomationFlow[]>('automation/flows'),
    api<ModuleLibrary>('automation/modules'),
  ])
  if (flowResult.status === 'fulfilled') {
    flows.value = flowResult.value
    loadDraft(flows.value.find((f) => f.id === route.query.flow) ?? flows.value[0])
    ready.value = true
  } else ui.error(flowResult.reason, 'Could not load flows')
  if (moduleResult.status === 'fulfilled') library.value = moduleResult.value
  else ui.error(moduleResult.reason, 'Could not load modules')
})
</script>

<template>
  <div class="page space-y-4">
    <PageHeader title="Automation">
      <button v-if="ready" class="btn btn-primary" type="button" :disabled="busy" @click="select()"><Icon name="plus" />New flow</button>
    </PageHeader>
    <!-- saved flows with Run flow and WASM modules under them, the editor beside them (wide enough for three fields a row) -->
    <div v-if="ready" class="grid items-start gap-4 lg:grid-cols-[15rem_minmax(0,1fr)] xl:grid-cols-[20rem_minmax(0,1fr)]">
      <Section hid="h-saved-flows" title="Saved flows" card>
        <ul v-if="flows.length" class="-mx-2 -mb-2 flex flex-col gap-0.5">
          <li v-for="flow in flows" :key="flow.id">
            <button class="flex min-h-10 w-full items-center rounded-full px-3 text-left break-all" type="button" :disabled="busy"
              :class="saved?.id === flow.id ? 'bg-accent-soft font-semibold text-on-accent-soft' : 'hover:bg-raised'"
              :aria-pressed="saved?.id === flow.id" @click="select(flow)">{{ flow.name }}</button>
          </li>
        </ul>
        <EmptyState v-else title="No saved flows." icon="workflow" />
      </Section>

      <section class="card p-4 lg:row-span-2" aria-label="Flow editor">
        <form @submit.prevent="save">
          <fieldset :disabled="busy" class="min-w-0 space-y-4">
            <label class="block"><span class="label">Flow name</span>
              <input v-model="name" class="input" maxlength="128" required />
            </label>
            <label class="block"><span class="label">Description</span>
              <textarea v-model="description" class="input" maxlength="2000" rows="2" />
            </label>
            <ol v-if="steps.length" class="divide-y divide-line border-y border-line">
              <li v-for="(step, index) in steps" :key="step.key" class="@container py-4">
                <div class="mb-3 flex items-center gap-1">
                  <h3 class="mr-auto font-semibold">Step {{ index + 1 }}</h3>
                  <button class="btn btn-icon btn-sm" type="button" :disabled="index === 0" :aria-label="`Move step ${index + 1} up`"
                    :data-tip="`Move step ${index + 1} up`" @click="move(index, -1)"><Icon name="chevron-down" class="rotate-180" /></button>
                  <button class="btn btn-icon btn-sm" type="button" :disabled="index === steps.length - 1" :aria-label="`Move step ${index + 1} down`"
                    :data-tip="`Move step ${index + 1} down`" @click="move(index, 1)"><Icon name="chevron-down" /></button>
                  <button class="btn btn-icon btn-sm" type="button" :aria-label="`Remove step ${index + 1}`"
                    :data-tip="`Remove step ${index + 1}`" @click="steps.splice(index, 1)"><Icon name="trash-2" /></button>
                </div>
                <FlowStepEditor v-model="step.data" :modules="moduleNames" />
              </li>
            </ol>
            <div class="flex flex-wrap items-center gap-2">
              <button class="btn btn-text" type="button" :disabled="steps.length >= 1000" @click="steps.push({ key: stepKey++, data: { type: 'goto' } })">
                <Icon name="plus" />Add step
              </button>
              <span class="flex-1" />
              <button v-if="saved" class="btn btn-text danger" type="button" @click="remove">Delete flow</button>
              <button class="btn btn-primary" type="submit" :disabled="!draft.name || !dirty">Save flow</button>
            </div>
          </fieldset>
        </form>
      </section>

      <div class="space-y-4 lg:col-start-1 lg:row-start-2">
        <FlowRunPanel v-if="saved" :key="saved.id" :flow="saved" :profile-id="String(route.query.profile ?? '')" :dirty="dirty || busy" />
        <Section v-if="library" hid="h-wasm" title="WASM modules" card>
          <div class="space-y-3">
            <p v-if="library.unavailable" class="text-muted">{{ library.unavailable }}</p>
            <form v-else class="flex flex-wrap items-end gap-2" @submit.prevent="changeModule('POST')">
              <Field label="Module file (.wasm)" class="flex-1">
                <FilePicker ref="moduleInput" accept=".wasm,application/wasm" @change="file = ($event.target as HTMLInputElement).files?.[0]" />
              </Field>
              <button class="btn btn-tonal" type="submit" :disabled="moduleBusy || !file"><Icon name="upload" />Upload module</button>
            </form>
          </div>
          <table v-if="library.modules.length" class="tbl -mx-4 mt-3 -mb-4 w-[calc(100%+2rem)]">
            <thead><tr><th>Name</th><th class="w-0"><span class="sr-only">Actions</span></th></tr></thead>
            <tbody>
              <tr v-for="module in library.modules" :key="module.name">
                <td class="font-mono text-xs break-all">{{ module.name }}</td>
                <td><button class="btn btn-text btn-sm danger" type="button" :disabled="moduleBusy" :aria-label="`Delete ${module.name}`"
                  @click="changeModule('DELETE', module.name)">Delete</button></td>
              </tr>
            </tbody>
          </table>
        </Section>
      </div>
    </div>
  </div>
</template>
