import type { IconName } from './icons'

export interface MenuItem {
  label: string
  action: () => void
  danger?: boolean
  disabled?: boolean
  icon?: IconName
  // a divider before the item
  separator?: boolean
  // a second line; for a disabled item, the reason ("Start the profile first")
  hint?: string
}
