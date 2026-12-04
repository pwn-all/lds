import { inject, provide, type InjectionKey, type Ref } from 'vue'
import type { ApiError } from '../api/client'

// 422 validation errors of the enclosing form, keyed by dotted field path, and the paths of its mounted Fields.
interface FormErrors {
  errors: Ref<Record<string, string>>
  paths: string[]
}
const KEY: InjectionKey<FormErrors> = Symbol('fieldErrors')

/** Whether the Field at `path` shows the error filed under `key`. */
export const shows = (path: string, key: string): boolean => key === path || key.startsWith(path + '.')

/** Provides the form's errors to its Fields. The returned setter files a 422 by field path and puts under '' every
 * message no mounted Field shows (a model-level check, a value without its own input), so none is dropped. */
export function provideFieldErrors(errors: Ref<Record<string, string>>): (e: ApiError) => void {
  const paths: string[] = []
  provide(KEY, { errors, paths })
  return (e) => {
    const all = e.fieldErrors
    const loose = Object.entries(all).filter(([k]) => !paths.some((p) => shows(p, k)))
    if (loose.length || !Object.keys(all).length) all[''] = loose.map(([k, m]) => (k ? `${k}: ${m}` : m)).join('; ') || e.message
    errors.value = all
  }
}

export function useFieldErrors(): FormErrors | undefined {
  return inject(KEY, undefined)
}
