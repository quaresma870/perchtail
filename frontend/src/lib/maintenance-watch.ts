// Asks PerchTail in the background whether it is in maintenance mode, so a
// signed-in user who isn't doing anything is sent to the maintenance page
// within 10 seconds, and the maintenance page knows when to reload.
//
// - Every 10 s while maintenance is off, every 5 s while it is on.
// - `GET /system/maintenance` is public and touches no session, and the
//   request is marked as background (X-PerchTail-Background), so it neither
//   keeps a session alive nor counts as use.
// - Once maintenance is known to be on, a network error or a 502/503/504 that
//   isn't PerchTail's own answer (a proxy's, while the container is swapped)
//   counts as "still in maintenance".
// - `{"active": false}` after maintenance was on ends it: `onEnd` reloads the
//   page, which loads the frontend of the version that runs now.
import { get } from 'svelte/store'
import { BACKGROUND_HEADERS } from './api'
import { isMaintenanceAnswer, maintenanceActive } from './maintenance'

export const QUIET_INTERVAL_MS = 10_000
export const ACTIVE_INTERVAL_MS = 5_000
export const MAINTENANCE_URL = '/system/maintenance'

type Fetch = (input: string, init?: RequestInit) => Promise<Response>

/** true or false from PerchTail, or null when it didn't answer (a network
 * error, a proxy's error page, anything else). */
export async function askMaintenance(fetchFn: Fetch): Promise<boolean | null> {
  try {
    const response = await fetchFn(MAINTENANCE_URL, {
      headers: BACKGROUND_HEADERS,
      cache: 'no-store',
      credentials: 'same-origin',
    })
    if (response.ok) {
      const body = await response.json()
      return body?.active === true
    }
    if (await isMaintenanceAnswer(response)) return true
    return null
  } catch {
    return null
  }
}

export interface WatchOptions {
  onEnd: () => void
  fetchFn?: Fetch
  setTimer?: (fn: () => void, ms: number) => unknown
  clearTimer?: (handle: unknown) => void
}

/** Starts asking; returns the function that stops it. The first question
 * goes at once. */
export function startMaintenanceWatch(options: WatchOptions): () => void {
  const fetchFn = options.fetchFn ?? ((input, init) => fetch(input, init))
  const setTimer = options.setTimer ?? ((fn, ms) => setTimeout(fn, ms))
  const clearTimer = options.clearTimer ?? ((handle) => clearTimeout(handle as number))
  let stopped = false
  let timer: unknown = null

  const schedule = () => {
    if (stopped) return
    timer = setTimer(tick, get(maintenanceActive) ? ACTIVE_INTERVAL_MS : QUIET_INTERVAL_MS)
  }

  async function tick() {
    timer = null
    if (stopped) return
    const wasActive = get(maintenanceActive)
    const answer = await askMaintenance(fetchFn)
    if (stopped) return
    if (answer === true) {
      maintenanceActive.set(true)
    } else if (answer === false && wasActive) {
      maintenanceActive.set(false)
      options.onEnd()
      return
    }
    // null: unchanged -- still in maintenance when it was known to be on.
    schedule()
  }

  void tick()
  return () => {
    stopped = true
    if (timer !== null) clearTimer(timer)
  }
}
