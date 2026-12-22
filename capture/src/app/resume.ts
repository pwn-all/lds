// A tab that dies in the hardware detail (iOS ends one that asks too much of it and opens the page again): the capture,
// each finished measurement and the name of the one in work are kept in this browser's IndexedDB until the capture is
// complete. The page opened again goes on after the measurement that ended it, and the capture says which one it was.
import type { DeepParts, DeepSteps } from '../core/collect/deep'
import type { Observation } from '../core/types'
import type { Kept } from './keep'
import type { CaptureResult } from './session'

const DB = 'lds-capture'
const STORE = 'deep'
const MAX_AGE = 15 * 60000
/** The measurements that go on after the question that ended the page, instead of being given up */
const IN_PARTS = new Set(['capabilities.media_grid'])
const DIED = 'the browser closed the page during this measurement'

export interface Base {
  at: number
  result: CaptureResult
  /** the person allowed the camera */
  camera: boolean
  /** the autosave page's saves of this capture so far */
  kept: Kept | null
}
export interface Pending extends Base {
  /** the hardware detail so far, the measurement that ended the page last, as an error */
  observations: Observation[]
}
/** A measurement is on disk before it runs, and its value after. */
export interface DeepLog extends DeepSteps {
  /** the capture is over: nothing of it stays in the browser */
  clear(): Promise<void>
}

const open = () =>
  new Promise<IDBDatabase>((ok, no) => {
    const r = indexedDB.open(DB, 1)
    r.onupgradeneeded = () => r.result.createObjectStore(STORE)
    r.onsuccess = () => ok(r.result)
    r.onerror = () => no(r.error)
    r.onblocked = () => no(new Error('blocked'))
  })

function write(db: IDBDatabase, change: (s: IDBObjectStore) => void): Promise<void> {
  return new Promise((ok, no) => {
    const t = db.transaction(STORE, 'readwrite')
    t.oncomplete = () => ok()
    t.onabort = t.onerror = () => no(t.error)
    change(t.objectStore(STORE))
  })
}

/** This tab is the one that measures: another tab of the page must not take its unfinished capture for a dead one. The
 *  browser gives the lock back when the tab ends, however it ends. */
function hold(ms: number): Promise<(() => void) | null> {
  if (!navigator.locks) return Promise.resolve(() => {})
  return new Promise((ok) => {
    const stop = new AbortController()
    const timer = setTimeout(() => stop.abort(), ms)
    navigator.locks
      .request(DB, { signal: stop.signal }, () => (clearTimeout(timer), new Promise<void>((letGo) => ok(letGo))))
      .catch(() => ok(null))
  })
}

type Parts = Pick<DeepParts, 'had' | 'died'>

function logOn(db: IDBDatabase, letGo: () => void, parts: Parts = { had: {}, died: [] }): DeepLog {
  const quiet = (p: Promise<void>) => p.catch(() => undefined) // a full or closed store must not stop the capture
  return {
    start: (category, name) => quiet(write(db, (s) => s.put([category, name], 'step'))),
    done: (o) => quiet(write(db, (s) => (s.put(o, `value ${o.category}.${o.name}`), s.delete('step'), s.delete('parts')))),
    parts: {
      ...parts,
      start: (key) => quiet(write(db, (s) => s.put({ had: parts.had, died: parts.died, now: key }, 'parts'))),
      done: (key, value) => {
        parts.had[key] = value
        return quiet(write(db, (s) => s.put({ had: parts.had, died: parts.died, now: null }, 'parts')))
      },
    },
    clear: async () => {
      await quiet(write(db, (s) => s.clear()))
      db.close()
      letGo()
    },
  }
}

/** The log of a new hardware detail, or null where the browser keeps nothing. */
export async function beginLog(base: Omit<Base, 'at'>): Promise<DeepLog | null> {
  try {
    const db = await open()
    const letGo = await hold(500)
    if (!letGo) return (db.close(), null)
    await write(db, (s) => (s.clear(), s.put({ ...base, at: Date.now() }, 'base')))
    return logOn(db, letGo)
  } catch {
    return null
  }
}

/** The capture that a dead tab left behind, with its log, or null. */
export async function pendingLog(): Promise<{ pending: Pending; log: DeepLog } | null> {
  let db: IDBDatabase | null = null
  try {
    db = await open()
    const rows = await new Promise<[IDBValidKey, unknown][]>((ok, no) => {
      const s = db!.transaction(STORE).objectStore(STORE)
      const keys = s.getAllKeys()
      const values = s.getAll()
      values.onsuccess = () => ok(keys.result.map((k, i) => [k, values.result[i]]))
      values.onerror = () => no(values.error)
    })
    const base = rows.find(([k]) => k === 'base')?.[1] as Base | undefined
    const letGo = base ? await hold(3000) : null
    if (!base || !letGo) return (db.close(), null)
    const { had, died, now } = (rows.find(([k]) => k === 'parts')?.[1] ?? { had: {}, died: [], now: null }) as Parts & { now: string | null }
    if (now) died.push(now)
    const log = logOn(db, letGo, { had, died })
    if (Date.now() - base.at > MAX_AGE) return (await log.clear(), null)
    const observations = rows.filter(([k]) => String(k).startsWith('value ')).map(([, v]) => v as Observation)
    const step = rows.find(([k]) => k === 'step')?.[1] as [Observation['category'], string] | undefined
    if (step && IN_PARTS.has(step.join('.')) && now) {
      await write(db, (s) => s.put({ had, died, now: null }, 'parts')) // asked again, without the question that ended the page
    } else if (step) {
      const gone: Observation = { category: step[0], name: step[1], value: null, status: 'error', source: '', method: 'measurement', note: DIED }
      observations.push(gone)
      await log.done(gone) // the next page that dies must not lose this one's name
    }
    return { pending: { ...base, observations }, log }
  } catch {
    db?.close()
    return null
  }
}
