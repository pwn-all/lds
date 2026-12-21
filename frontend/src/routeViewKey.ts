/** Remount a route view when the `:id` of its own route changes: Vue Router reuses the same component otherwise. A
 * layout whose child route takes the `:id` keeps its instance (and what it loaded). `depth`: the view's index in
 * `route.matched`. */
export function routeViewKey(
  route: { params: { id?: unknown }; matched: readonly { path: string }[] },
  depth: number,
): string | undefined {
  const id = route.params.id
  return route.matched[depth]?.path.includes(':id') && typeof id === 'string' && id ? id : undefined
}
