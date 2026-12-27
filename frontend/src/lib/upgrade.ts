// The one-click server upgrade (backend app/upgrade.py, app/api/upgrade.py):
// the answers of /system/upgrade, and what the Updates card and the
// progress show for them.

import type { InstallMethod } from './types'

export type UpgradeStep =
  | 'checking'
  | 'downloading'
  | 'backing_up'
  | 'stopping'
  | 'starting'
  | 'health_check'
  | 'rolling_back'

export type UpgradeResult = 'succeeded' | 'rolled_back' | 'failed' | 'cancelled'

export interface UpgradeAttempt {
  attempt_id: string
  version: string
  step: UpgradeStep
  done: boolean
  result: UpgradeResult | null
  reason: string | null
}

export interface UpgradeLastResult {
  result: 'succeeded' | 'rolled_back' | 'failed'
  at: string
  from_version: string | null
  to_version: string | null
  reason: string | null
}

export interface UpgradeStatus {
  running_version: string
  configured: boolean
  enabled: boolean
  locked: boolean
  reachable: boolean
  updater_version: string | null
  updater_out_of_date: boolean
  backend_mismatch: boolean
  install_method: InstallMethod
  attempt: UpgradeAttempt | null
  last_result: UpgradeLastResult | null
}

export interface UpgradeCheck {
  id: string
  ok: boolean
  text: string
}

export interface UpgradePrecheck {
  version: string
  ok: boolean
  checks: UpgradeCheck[]
  active_sessions: number
  database_size_bytes: number | null
}

/** What the Updates card offers: `ready` shows Upgrade now; the others say
 * why not, next to the steps by hand. */
export type Availability =
  | 'no_updater'
  | 'locked'
  | 'switched_off'
  | 'unreachable'
  | 'out_of_date'
  | 'ready'

export function availability(status: UpgradeStatus): Availability {
  if (!status.configured) return 'no_updater'
  if (status.locked) return 'locked'
  if (!status.enabled) return 'switched_off'
  if (!status.reachable || status.backend_mismatch) return 'unreachable'
  if (status.updater_out_of_date) return 'out_of_date'
  return 'ready'
}

export const AVAILABILITY_TEXT: Record<Exclude<Availability, 'ready'>, string> = {
  no_updater: 'Upgrade now needs an updater: see One-click upgrade in the upgrade guide.',
  locked: 'Turned off by the ONE_CLICK_UPGRADE setting on the server.',
  switched_off: 'The one-click upgrade is turned off.',
  unreachable: "The updater doesn't answer: Upgrade now is unavailable.",
  out_of_date: 'Updater out of date: upgrade it by hand to use Upgrade now.',
}

export const STEPS: Array<{ id: UpgradeStep; label: (version: string) => string }> = [
  { id: 'checking', label: () => 'Checking the release' },
  { id: 'downloading', label: () => 'Downloading' },
  { id: 'backing_up', label: () => 'Backing up' },
  { id: 'stopping', label: () => 'Stopping PerchTail' },
  { id: 'starting', label: (version) => `Starting ${version}` },
  { id: 'health_check', label: () => 'Health check' },
]

export type StepState = 'pending' | 'running' | 'done' | 'failed'

/** Each step's state for an attempt. Rolling back adds its own line. */
export function stepStates(attempt: UpgradeAttempt): Array<{ id: UpgradeStep; label: string; state: StepState }> {
  const order = STEPS.map((step) => step.id)
  const rolling = attempt.step === 'rolling_back' || attempt.result === 'rolled_back'
  const current = rolling ? order.indexOf('health_check') : order.indexOf(attempt.step)
  const rows = STEPS.map((step, index) => {
    let state: StepState = 'pending'
    if (attempt.result === 'succeeded') state = 'done'
    else if (index < current) state = 'done'
    else if (index === current) {
      if (rolling || attempt.done) state = 'failed'
      else state = 'running'
    }
    return { id: step.id, label: step.label(attempt.version), state }
  })
  if (rolling) {
    rows.push({
      id: 'rolling_back',
      label: 'Rolling back',
      state: attempt.done ? 'done' : 'running',
    })
  }
  return rows
}

/** Cancel is offered only before PerchTail is stopped. */
export function canCancel(attempt: UpgradeAttempt): boolean {
  return !attempt.done && ['checking', 'downloading', 'backing_up'].includes(attempt.step)
}

export function resultText(attempt: UpgradeAttempt, runningVersion: string): string {
  const reason = attempt.reason ?? 'unknown'
  switch (attempt.result) {
    case 'succeeded':
      return `Upgraded to ${attempt.version}.`
    case 'rolled_back':
      return `The upgrade failed and PerchTail is back on ${runningVersion}: ${reason}.`
    case 'cancelled':
      return 'The upgrade was cancelled before anything changed.'
    case 'failed':
      return `The upgrade failed before anything changed: ${reason}.`
    default:
      return ''
  }
}

export const RESTARTING_TEXT = 'PerchTail is restarting…'
// Shown when the server doesn't come back; part of the bundle, as there is
// no server to ask by then.
export function didNotComeBackText(installMethod: InstallMethod): string {
  const log =
    installMethod === 'kubernetes'
      ? 'kubectl logs -l app.kubernetes.io/name=perchtail-updater'
      : 'docker compose logs perchtail-updater'
  return `PerchTail didn't come back. Check the updater's log (${log}) and see Rolling back in the upgrade guide.`
}
export const ROLLING_BACK_GUIDE = '#/help/upgrade/rolling-back'
// How long the progress waits for the server before saying it didn't come
// back: the updater's own limit, 15 minutes by default, and a margin.
export const SERVER_GONE_MS = 20 * 60 * 1000

export function formatBytes(value: number | null): string {
  if (value === null) return 'unknown'
  const units = ['bytes', 'KB', 'MB', 'GB', 'TB']
  let size = value
  let unit = 0
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024
    unit += 1
  }
  return unit === 0 ? `${size} bytes` : `${size.toFixed(1)} ${units[unit]}`
}
