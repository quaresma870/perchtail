/** The viewer's keyboard shortcuts and tab ordering: which key does what,
 * and when a key is left alone. Pure, so the Viewer and the editor only
 * run what these functions decide. */

type Keys = Pick<KeyboardEvent, 'key' | 'shiftKey' | 'ctrlKey' | 'altKey' | 'metaKey'> & { code?: string }

export type EditorShortcut = 'next-bookmark' | 'previous-bookmark' | 'toggle-bookmark'

/** A key in the editor (its scroller or content): F2 and Shift+F2 step to
 * the next and previous bookmark, Ctrl+F2 (Cmd+F2 on macOS) toggles the
 * bookmark of the cursor's line. Without bookmarks F2 and Shift+F2 do
 * nothing (null), so the key isn't taken from the browser. */
export function editorShortcut(event: Keys, bookmarks: number): EditorShortcut | null {
  if (event.key !== 'F2' || event.altKey) return null
  const mod = event.ctrlKey || event.metaKey
  if (mod) return event.shiftKey ? null : 'toggle-bookmark'
  if (bookmarks === 0) return null
  return event.shiftKey ? 'previous-bookmark' : 'next-bookmark'
}

export type TabShortcut = 'close' | 'previous' | 'next' | 'move-left' | 'move-right'

/** A key anywhere on the Viewer page: Alt+W closes the active tab,
 * Alt+PageUp / Alt+PageDown show the previous / next tab and
 * Alt+Shift+PageUp / Alt+Shift+PageDown move the active tab one place.
 * Ctrl+W and Ctrl+Tab stay the browser's. */
export function tabShortcut(event: Keys): TabShortcut | null {
  if (!event.altKey || event.ctrlKey || event.metaKey) return null
  // On macOS, Alt+W types a character: the key's code still says W.
  if (!event.shiftKey && (event.code === 'KeyW' || event.key.toLowerCase() === 'w')) return 'close'
  if (event.key === 'PageUp') return event.shiftKey ? 'move-left' : 'previous'
  if (event.key === 'PageDown') return event.shiftKey ? 'move-right' : 'next'
  return null
}

interface Closest {
  closest(selector: string): unknown
}

/** Whether the tab shortcuts leave a key alone: the focus is in a text
 * field, a list box or an open dialog. */
export function ignoresTabShortcuts(target: EventTarget | null): boolean {
  const closest = (target as Partial<Closest> | null)?.closest
  if (typeof closest !== 'function') return false
  const element = target as unknown as Closest
  return (
    element.closest('input, textarea, select') !== null ||
    element.closest('dialog[open], [role="dialog"], [role="alertdialog"]') !== null
  )
}

interface Keyed {
  key: string
}

/** The key of the tab `step` places from the active one, going round at
 * either end; null with fewer than two tabs or no active one. */
export function adjacentTabKey(tabs: Keyed[], activeKey: string | null, step: 1 | -1): string | null {
  const index = tabs.findIndex((t) => t.key === activeKey)
  if (index < 0 || tabs.length < 2) return null
  return tabs[(index + step + tabs.length) % tabs.length].key
}

/** The tabs with `key` moved one place left (-1) or right (1); the same
 * array when it is already at that end or isn't there. */
export function moveTabBy<T extends Keyed>(tabs: T[], key: string | null, step: 1 | -1): T[] {
  const from = tabs.findIndex((t) => t.key === key)
  const to = from + step
  if (from < 0 || to < 0 || to >= tabs.length) return tabs
  const next = [...tabs]
  ;[next[from], next[to]] = [next[to], next[from]]
  return next
}

/** The tabs with `fromKey` dropped before or after `overKey`; the same
 * array when that changes nothing. */
export function dropTab<T extends Keyed>(tabs: T[], fromKey: string, overKey: string, side: 'before' | 'after'): T[] {
  const moving = tabs.find((t) => t.key === fromKey)
  if (!moving || fromKey === overKey || !tabs.some((t) => t.key === overKey)) return tabs
  const rest = tabs.filter((t) => t.key !== fromKey)
  const over = rest.findIndex((t) => t.key === overKey)
  const at = side === 'before' ? over : over + 1
  const next = [...rest.slice(0, at), moving, ...rest.slice(at)]
  return next.every((t, i) => t === tabs[i]) ? tabs : next
}

/** Which side of a tab a drag is over: its left half is before it. */
export function dropSide(clientX: number, left: number, width: number): 'before' | 'after' {
  return clientX < left + width / 2 ? 'before' : 'after'
}
