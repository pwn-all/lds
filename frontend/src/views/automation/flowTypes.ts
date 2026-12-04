import type { FlowStep, Job } from '../../api/types'

export type AutomationStep =
  | FlowStep
  | { type: 'wasm'; module: string; input?: unknown; optional?: boolean }

export interface AutomationFlow {
  id: string
  name: string
  description: string
  steps: AutomationStep[]
}

export interface ModuleLibrary {
  modules: { name: string; size: number }[]
  unavailable: string | null
}

export interface StepResult {
  row: number
  step: number
  sub: number | null
  type: AutomationStep['type']
  ms: number
  ok: boolean
  skipped?: boolean
  error?: string
  screenshot?: string
  value?: unknown
}

export interface FlowJob extends Job {
  result: { steps?: StepResult[] } | null
  error: (NonNullable<Job['error']> & { details?: { steps?: StepResult[] } }) | null
}
