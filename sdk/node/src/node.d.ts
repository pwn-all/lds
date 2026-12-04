// The few Node APIs the client uses, so it compiles without @types/node (no dependencies).
declare const process: { env: Record<string, string | undefined> }
declare module 'node:fs' {
  export function readFileSync(path: string, encoding: 'utf8'): string
}
