// The choices of a search picker (`components/SearchPicker.svelte`): a
// group's members to add, a group to join, the holder of temporary access.
// Filtered with the lists' own text search (every word in the label or the
// detail) and ordered by label, so a long list of accounts stays usable.
import { matchesText } from './table-view'

export interface PickerItem {
  id: number
  /** What is shown and searched: a username, a group's name. */
  label: string
  /** Also searched and shown beside it: a display name. */
  detail?: string | null
}

/** At most this many results are listed; typing narrows them. */
export const PICKER_LIMIT = 50

export function sortPickerItems(items: PickerItem[]): PickerItem[] {
  return [...items].sort(
    (a, b) => a.label.localeCompare(b.label, undefined, { sensitivity: 'base' }) || a.id - b.id,
  )
}

export function pickerResults(
  items: PickerItem[],
  query: string,
  limit: number = PICKER_LIMIT,
): { shown: PickerItem[]; total: number } {
  const matching = sortPickerItems(items.filter((item) => matchesText([item.label, item.detail], query)))
  return { shown: matching.slice(0, limit), total: matching.length }
}
