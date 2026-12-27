import type { SystemEventName } from './types'

// PerchTail's own events, as Settings -> Notifications -> System events shows
// them, in the server's order (app/notifications/events.py, EVENTS).
export const SYSTEM_EVENTS: { event: SystemEventName; label: string; hint: string }[] = [
  {
    event: 'source.unreachable',
    label: 'Source unreachable',
    hint: 'A source failed 3 background checks in a row. Reminded daily.',
  },
  {
    event: 'agent.disconnected',
    label: 'Agent disconnected',
    hint: 'An agent has been disconnected for more than 10 minutes. Reminded daily.',
  },
  {
    event: 'backup.failed',
    label: 'Backup failed',
    hint: 'A scheduled backup failed. Reminded daily.',
  },
  {
    event: 'audit.chain_broken',
    label: 'Audit chain broken',
    hint: 'The audit log integrity check found a break. Reminded weekly.',
  },
  {
    event: 'update.available',
    label: 'New version available',
    hint: 'A newer PerchTail was released. Once per version.',
  },
  {
    event: 'security.weak_key',
    label: 'Weak encryption key',
    hint: 'PerchTail started with a weak CREDENTIAL_ENCRYPTION_KEY. Reminded monthly.',
  },
]

/** The most addresses a system email channel has (the server checks it too). */
export const MAX_SYSTEM_ADDRESSES = 20

/** The addresses typed one per line: trimmed, empty lines left out,
 * repeats (in any case) kept once, in the order typed. */
export function parseAddresses(text: string): string[] {
  const seen = new Set<string>()
  const kept: string[] = []
  for (const line of text.split(/\r?\n/)) {
    const address = line.trim()
    if (!address || seen.has(address.toLowerCase())) continue
    seen.add(address.toLowerCase())
    kept.push(address)
  }
  return kept
}

/** Why the typed addresses can't be saved, or null when they can. */
export function addressesProblem(addresses: string[]): string | null {
  if (addresses.length === 0) return 'Type at least one email address.'
  if (addresses.length > MAX_SYSTEM_ADDRESSES)
    return `A system email channel has at most ${MAX_SYSTEM_ADDRESSES} addresses.`
  const bad = addresses.find((a) => !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(a))
  return bad ? `"${bad}" isn't an email address.` : null
}

/** Whether two subscription lists differ, whatever their order. */
export function subscriptionsChanged(saved: string[], chosen: string[]): boolean {
  if (saved.length !== chosen.length) return true
  const set = new Set(saved)
  return chosen.some((event) => !set.has(event))
}
