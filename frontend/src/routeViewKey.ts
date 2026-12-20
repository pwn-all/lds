/** Remount a route view when its `:id` changes: Vue Router reuses the same component otherwise. */
export function routeViewKey(params: { id?: unknown }): string | undefined {
  return typeof params.id === 'string' && params.id ? params.id : undefined
}
