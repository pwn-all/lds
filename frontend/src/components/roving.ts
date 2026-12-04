import type { Directive } from 'vue'

// v-roving on a table's container: its cut values (TruncText buttons) share one Tab stop, so Tab passes the table in
// one step. Left/Right move to the previous/next value, Up/Down to the same column of the row above/below, Home/End
// to the first/last; the last focused value keeps the stop. Row actions (other buttons) keep their own stops.
const SEL = 'button.trunc'
type Host = HTMLElement & { _rov?: { mo: MutationObserver; cur?: HTMLElement } }

const items = (el: HTMLElement): HTMLElement[] => [...el.querySelectorAll<HTMLElement>(SEL)]

function sync(el: Host, keep?: HTMLElement): void {
  const st = el._rov
  if (!st) return
  const all = items(el)
  if (keep) st.cur = keep
  if (!st.cur || !all.includes(st.cur)) st.cur = all[0]
  for (const b of all) if (b.tabIndex !== (b === st.cur ? 0 : -1)) b.tabIndex = b === st.cur ? 0 : -1
}

// the value in the same column of the nearest row above (-1) or below (+1) that has one
function vertical(all: HTMLElement[], from: HTMLElement, dir: 1 | -1): HTMLElement | undefined {
  const cell = from.closest('td, th') as HTMLTableCellElement | null
  const row = cell?.parentElement as HTMLTableRowElement | null
  if (!cell || !row) return undefined
  const i = all.indexOf(from)
  const rest = dir > 0 ? all.slice(i + 1) : all.slice(0, i).reverse()
  return rest.find((b) => {
    const c = b.closest('td, th') as HTMLTableCellElement | null
    return c && c.parentElement !== row && c.cellIndex === cell.cellIndex
  })
}

function onKey(this: Host, e: KeyboardEvent): void {
  const t = e.target as HTMLElement
  if (!t.matches(SEL)) return
  const all = items(this)
  const i = all.indexOf(t)
  const to = {
    ArrowRight: all[i + 1],
    ArrowLeft: all[i - 1],
    ArrowDown: vertical(all, t, 1),
    ArrowUp: vertical(all, t, -1),
    Home: all[0],
    End: all[all.length - 1],
  }[e.key]
  if (!to) return
  e.preventDefault()
  sync(this, to)
  to.focus()
}

function onFocus(this: Host, e: FocusEvent): void {
  const t = e.target as HTMLElement
  if (t.matches(SEL)) sync(this, t)
}

export const vRoving: Directive<Host> = {
  mounted(el) {
    el._rov = { mo: new MutationObserver(() => sync(el)) }
    el._rov.mo.observe(el, { childList: true, subtree: true })
    el.addEventListener('keydown', onKey)
    el.addEventListener('focusin', onFocus)
    sync(el)
  },
  unmounted(el) {
    el._rov?.mo.disconnect()
    el.removeEventListener('keydown', onKey)
    el.removeEventListener('focusin', onFocus)
  },
}
