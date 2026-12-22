// The autosave page's saves of one capture: after the three runs, complete, and once more with fonts allowed late. They
// share a capture id; the server stores each stage once and links it to the one before, so that an answer lost on the
// way neither loses a capture nor doubles it.
import { submissionBody } from './export'
import type { CaptureResult } from './session'

export type Stage = 'runs' | 'complete' | 'fonts'
/** One capture's saves: its own object, so that a second capture on the same page never touches the first one's. */
export interface Kept {
  capture: string
  /** the server's id of the last save it confirmed */
  last: string
  /** the stage being saved now: an earlier one that answers late says nothing any more */
  stage: Stage | ''
  /** the complete capture is on the server */
  complete: boolean
}
export const newKept = (): Kept => ({
  capture: [...crypto.getRandomValues(new Uint8Array(16))].map((v) => v.toString(16).padStart(2, '0')).join(''),
  last: '', stage: '', complete: false,
})

const KEEP_OPEN = 'please keep this page open'
export const SAVED: Record<Stage, string> = {
  runs: `The three runs are saved. The hardware detail is still being measured: ${KEEP_OPEN}.`,
  complete: 'Saved on the server. You can close this page.',
  fonts: 'Saved on the server, with the fonts. You can close this page.',
}
const UPLOAD_MS = 300000 // 4 MiB at 14 KiB/s, what the server waits for too: a slow phone link gets there
const HOLD_MS = 30000 // how long the hardware detail waits for the save before it, which goes on by itself

/** One POST with a deadline over the whole exchange: the HTTP status, or 0 without an answer. */
async function post(body: string, kept: Kept, stage: Stage): Promise<[number, string]> {
  const stop = new AbortController()
  const timer = setTimeout(() => stop.abort(), UPLOAD_MS)
  try {
    const res = await fetch('./api/autosave', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body, credentials: 'omit', signal: stop.signal })
    const id = res.status === 201 ? String(((await res.json()) as { id?: string }).id ?? '') : ''
    if (id && kept.stage === stage) kept.last = id // an earlier stage that answers late is not the last
    return [res.status, `HTTP ${res.status}`]
  } catch (e) {
    return [0, stop.signal.aborted ? 'no answer from the server' : e instanceof Error ? e.message : String(e)]
  } finally {
    clearTimeout(timer)
  }
}

/** Save one stage. It never rejects: the capture goes on whatever happens here. `say` shows the person how it stands;
 *  `more` tells whether another stage follows (fonts allowed late). */
export async function keep(r: CaptureResult, stage: Stage, kept: Kept, say: (text: string) => void, more: () => boolean = () => false): Promise<void> {
  kept.stage = stage
  const tell = (text: string) => kept.stage === stage && say(text)
  const upload = async () => {
    try {
      const body = submissionBody(r, { capture: kept.capture, stage, ...(kept.last ? { replaces: kept.last } : {}) })
      for (let left = stage === 'runs' ? 1 : 4; left > 0; left--) {
        const [status, why] = await post(body, kept, stage)
        if (status === 201 && stage !== 'runs') kept.complete = true
        if (status === 201) return tell(stage === 'complete' && more() ? `Saved on the server. The list of fonts is being added: ${KEEP_OPEN}.` : SAVED[stage])
        const again = left > 1 && (status === 0 || status === 408 || status >= 500) // another refusal would be the same
        tell(again ? `Not saved yet (${why}): trying again, ${KEEP_OPEN}.` : stage === 'runs' ? `The three runs are not saved yet (${why}): ${KEEP_OPEN}.` : `Not saved: ${why}.`)
        if (!again) return
        await new Promise((next) => setTimeout(next, 3000))
      }
    } catch (e) {
      tell(`Not saved: ${e instanceof Error ? e.message : String(e)}`)
    }
  }
  if (stage !== 'runs') return void (await upload())
  let timer: ReturnType<typeof setTimeout> | undefined
  await Promise.race([upload(), new Promise((go) => (timer = setTimeout(go, HOLD_MS)))])
  clearTimeout(timer)
}
