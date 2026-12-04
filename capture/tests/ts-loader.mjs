// node --import ./tests/ts-loader.mjs: the app's TypeScript modules run in Node's test runner, transpiled by the
// TypeScript compiler (no type check: `npm run typecheck` does that), with Vite's extensionless relative imports.
import { register } from 'node:module'

register('./ts-hooks.mjs', import.meta.url)
