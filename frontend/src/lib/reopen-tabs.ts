// The viewer's open tabs, kept across a maintenance: saved when the
// maintenance page shows, reopened once PerchTail is back and the page has
// reloaded, read again from their sources with the rules and permissions of
// then. What is kept is where each tab points, never its content, offsets,
// searches or filters. sessionStorage can be unavailable (private mode,
// blocked storage), as in lib/table-view.ts: then nothing reopens.
import type { Tab } from './viewer-tabs'

export const REOPEN_KEY = 'perchtail.reopenTabs'
export const MAX_AGE_MS = 24 * 60 * 60 * 1000

export interface SavedTab {
  sourceId: number
  path: string
  member: string | null
  follow: boolean
  fromEnd: boolean
  active: boolean
}

export interface SavedTabs {
  userId: number
  savedAt: number
  tabs: SavedTab[]
}

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>

function sessionStore(): Store | null {
  try {
    return typeof sessionStorage === 'undefined' ? null : sessionStorage
  } catch {
    return null
  }
}

/** The tabs, in their order, as they will be reopened. */
export function describeTabs(tabs: Tab[], activeKey: string | null): SavedTab[] {
  return tabs.map((tab) => ({
    sourceId: tab.sourceId,
    path: tab.path,
    member: tab.member,
    follow: tab.following,
    fromEnd: !!tab.endOnly || (tab.startOffset ?? 0) > 0,
    active: tab.key === activeKey,
  }))
}

export function saveOpenTabs(
  userId: number,
  tabs: Tab[],
  activeKey: string | null,
  now = Date.now(),
  store: Store | null = sessionStore(),
): void {
  if (!store) return
  try {
    if (tabs.length === 0) {
      store.removeItem(REOPEN_KEY)
      return
    }
    const saved: SavedTabs = { userId, savedAt: now, tabs: describeTabs(tabs, activeKey) }
    store.setItem(REOPEN_KEY, JSON.stringify(saved))
  } catch {
    // Not kept: the tabs won't reopen, nothing else changes.
  }
}

function isSavedTab(value: unknown): value is SavedTab {
  const tab = value as SavedTab
  return (
    !!tab &&
    typeof tab.sourceId === 'number' &&
    typeof tab.path === 'string' &&
    (tab.member === null || typeof tab.member === 'string') &&
    typeof tab.follow === 'boolean' &&
    typeof tab.fromEnd === 'boolean' &&
    typeof tab.active === 'boolean'
  )
}

/** The saved tabs of `userId`, removed as they are read: whatever happens
 * next, they reopen once. Nothing when there are none, when they belong to
 * another user, or when they are over a day old. */
export function takeOpenTabs(
  userId: number,
  now = Date.now(),
  store: Store | null = sessionStore(),
): SavedTab[] | null {
  if (!store) return null
  let raw: string | null
  try {
    raw = store.getItem(REOPEN_KEY)
    store.removeItem(REOPEN_KEY)
  } catch {
    return null
  }
  if (!raw) return null
  try {
    const saved = JSON.parse(raw) as SavedTabs
    if (saved?.userId !== userId) return null
    if (typeof saved.savedAt !== 'number' || now - saved.savedAt > MAX_AGE_MS || now < saved.savedAt) {
      return null
    }
    if (!Array.isArray(saved.tabs)) return null
    const tabs = saved.tabs.filter(isSavedTab)
    return tabs.length > 0 ? tabs : null
  } catch {
    return null
  }
}

/** On logout, and when another user signs in. */
export function clearOpenTabs(store: Store | null = sessionStore()): void {
  try {
    store?.removeItem(REOPEN_KEY)
  } catch {
    // Nothing to clear.
  }
}

/** Whether saved tabs belong to someone else than `userId` (then they go). */
export function clearIfOtherUser(userId: number, store: Store | null = sessionStore()): void {
  if (!store) return
  try {
    const raw = store.getItem(REOPEN_KEY)
    if (raw && JSON.parse(raw)?.userId !== userId) store.removeItem(REOPEN_KEY)
  } catch {
    clearOpenTabs(store)
  }
}
