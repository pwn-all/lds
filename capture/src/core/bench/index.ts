import { AUDIO } from './audio'
import { CPU } from './cpu'
import { GPU } from './gpu'
import type { BenchDef } from './runner'
import { RUNTIME } from './runtime'

export const SUITE: BenchDef[] = [...CPU, ...RUNTIME, ...GPU, ...AUDIO]
export const SUITE_NAMES = SUITE.map((b) => b.name)
