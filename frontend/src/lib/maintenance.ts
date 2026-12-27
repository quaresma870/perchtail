// Whether PerchTail is in maintenance mode (backend app/maintenance.py).
// Set by the background question (lib/maintenance-watch.ts) and by any
// request answered 503 `maintenance`; App.svelte then shows the
// maintenance page instead of the current one.
import { writable } from 'svelte/store'

export const maintenanceActive = writable(false)

export const MAINTENANCE_ERROR = 'maintenance'

/** Whether a response is PerchTail's own maintenance answer: a 503 that it
 * marks as its own (X-PerchTail) with error_code `maintenance`. A proxy's
 * 503 is not. */
export async function isMaintenanceAnswer(response: Response): Promise<boolean> {
  if (response.status !== 503 || !response.headers?.has('x-perchtail')) return false
  try {
    const body = await response.clone().json()
    return body?.detail?.error_code === MAINTENANCE_ERROR
  } catch {
    return false
  }
}

/** Called for every response the app gets (lib/server-status.ts). */
export function noteResponse(response: Response): void {
  if (response.status !== 503) return
  void isMaintenanceAnswer(response).then((maintenance) => {
    if (maintenance) maintenanceActive.set(true)
  })
}
