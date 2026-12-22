import { readFile } from 'node:fs/promises'
import ts from 'typescript'

export async function resolve(specifier, context, next) {
  try {
    return await next(specifier, context)
  } catch (e) {
    if (!specifier.startsWith('.') || /\.[cm]?[jt]s$/.test(specifier)) throw e
    return next(`${specifier}.ts`, context).catch(() => next(`${specifier}/index.ts`, context))
  }
}

export async function load(url, context, next) {
  // a JSON import without Vite: as a module whose default export is the data
  if (url.endsWith('.json')) return { format: 'module', source: `export default ${await readFile(new URL(url), 'utf8')}`, shortCircuit: true }
  // Vite's ?raw: the file's text
  if (url.endsWith('?raw')) return { format: 'module', source: `export default ${JSON.stringify(await readFile(new URL(url.slice(0, -4)), 'utf8'))}`, shortCircuit: true }
  if (!url.endsWith('.ts')) return next(url, context)
  const source = await readFile(new URL(url), 'utf8')
  const { outputText } = ts.transpileModule(source, {
    fileName: url,
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, verbatimModuleSyntax: true },
  })
  return { format: 'module', source: outputText, shortCircuit: true }
}
