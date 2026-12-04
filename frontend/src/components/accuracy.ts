import type { Accuracy } from '../../../capture/src/core/types'

// [chip label, meaning] (backend lds/services/accuracy.py)
export const ACCURACY_LABELS: Record<Accuracy, [string, string]> = {
  bit_exact: ['bit-exact', "bit-exact: the device's own value, for any input"],
  class: ['class', "class: as devices of this platform, architecture and GPU family show it, not necessarily this device's own"],
  plausible: ['plausible', "plausible: consistent and realistic, not the device's own value"],
}
