// The autosave page's first user gesture. iOS asks for motion sensors only inside one, and queryLocalFonts() needs one
// too. The capture starts at the first tap (its own call to queryLocalFonts() is then inside the gesture), or by itself
// 8 s after load; a tap after that asks for the fonts on its own, and they join the capture when both are there.
export interface GestureState {
  /** the capture has already started (by the 8 s timer) */
  autoStarted: boolean
  /** the "Every installed font" switch */
  lfa: boolean
  /** the browser has Local Font Access */
  supported: boolean
  /** the capture has finished */
  done: boolean
}
export interface GesturePlan {
  /** call queryLocalFonts() now, in this gesture */
  askFonts: boolean
  /** add the fonts to the finished capture and save it again as soon as they arrive */
  addNow: boolean
  /** start the capture now (its queryLocalFonts() call is inside this gesture) */
  start: boolean
}

export function firstGesturePlan(s: GestureState): GesturePlan {
  const askFonts = s.autoStarted && s.lfa && s.supported
  return { askFonts, addNow: askFonts && s.done, start: !s.autoStarted }
}
