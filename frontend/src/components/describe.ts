// Field help (§3.3, §3.12): a host ([data-tip-host]: a Field or an .opt row) lists its descriptions ([data-desc]: the
// hint, the error, eager help and caveat bodies) in the aria-describedby of its first control. Tokens are appended, never
// replaced. A (?) body longer than LONG is left out: it would be re-read on every visit to the field; its (?) button,
// next to the label, reads it on demand. Caveats are always read.
export const CONTROL = 'input, select, textarea, output'
const LONG = 200

function short(d: Element): boolean {
  return d.closest('.tip-pop')?.getAttribute('data-kind') !== 'help' || (d.textContent ?? '').trim().length <= LONG
}

export function describe(host: Element | null | undefined, ctl = host?.querySelector(CONTROL)): void {
  if (!host || !ctl) return
  const ids = new Set((ctl.getAttribute('aria-describedby') ?? '').split(/\s+/).filter(Boolean))
  const before = ids.size
  host.querySelectorAll('[data-desc]').forEach((d) => d.id && short(d) && ids.add(d.id))
  if (ids.size !== before) ctl.setAttribute('aria-describedby', [...ids].join(' '))
}
