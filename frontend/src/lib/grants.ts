// Shared by the grant editors (roles, groups, a user's own grants) and the
// temporary access pages: the customers, folders and sources a grant can be
// on, their names, and the times the API sends and takes.
import { api } from './api'
import { ALL_CAPABILITIES, SCOPE_TYPE_LABELS } from './capabilities'
import { parseUtc } from './credential-age'
import type { Capability, Customer, Folder, ScopeType, Source } from './types'

export interface ScopeLists {
  customers: Customer[]
  folders: Folder[]
  sources: Source[]
}

export interface ScopeChoice {
  id: number
  label: string
}

/** What the caller may list; a list they can't read is empty. */
export async function loadScopeLists(): Promise<ScopeLists> {
  const [customers, folders, sources] = await Promise.all([
    api.get<Customer[]>('/customers').catch(() => [] as Customer[]),
    api.get<Folder[]>('/folders').catch(() => [] as Folder[]),
    api.get<Source[]>('/sources').catch(() => [] as Source[]),
  ])
  return { customers, folders, sources }
}

/** The scope's name, or its readable type and id when it isn't in the lists
 * (deleted, or out of the caller's reach). */
export function scopeName(lists: ScopeLists, scopeType: ScopeType, scopeId: number): string {
  const fallback = `${SCOPE_TYPE_LABELS[scopeType]} #${scopeId}`
  if (scopeType === 'customer') return lists.customers.find((c) => c.id === scopeId)?.name ?? fallback
  if (scopeType === 'folder') return lists.folders.find((f) => f.id === scopeId)?.name ?? fallback
  return lists.sources.find((s) => s.id === scopeId)?.name ?? fallback
}

/** The targets offered for a scope type. The built-in application-log
 * source is left out unless `includeSystem`: no group, own or temporary grant
 * can reach it. */
export function scopeChoices(
  lists: ScopeLists,
  scopeType: ScopeType,
  { includeSystem = true }: { includeSystem?: boolean } = {},
): ScopeChoice[] {
  if (scopeType === 'customer') return lists.customers.map((c) => ({ id: c.id, label: c.name }))
  if (scopeType === 'folder') return lists.folders.map((f) => ({ id: f.id, label: f.name }))
  return lists.sources
    .filter((s) => includeSystem || !s.is_system)
    .map((s) => ({ id: s.id, label: s.name }))
}

/** Capabilities in the editors' order. */
export function orderedCapabilities(capabilities: Iterable<Capability>): Capability[] {
  const held = new Set(capabilities)
  return ALL_CAPABILITIES.filter((capability) => held.has(capability))
}

/** An API time (UTC, with or without a zone) in the browser's time zone. */
export function formatUtc(iso: string): string {
  return parseUtc(iso).toLocaleString()
}

/** A `datetime-local` value, read in the browser's time zone, as the UTC
 * time the API takes (ending in Z); null when it isn't a time. */
export function localInputToUtc(value: string): string | null {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$/.test(value)) return null
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? null : date.toISOString()
}

/** A time as a `datetime-local` value in the browser's time zone, to the
 * minute. */
export function toLocalInput(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  )
}

/** Why an end can't be given (in the past, or more than `maxHours` ahead),
 * or null when it can. The server decides again. */
export function endProblem(utc: string | null, maxHours: number, now = new Date()): string | null {
  if (utc === null) return 'Enter the date and time it ends.'
  const end = new Date(utc).getTime()
  if (end <= now.getTime()) return 'The end must be in the future.'
  if (end > now.getTime() + maxHours * 3600_000) {
    return `Temporary access can last at most ${maxHours} hours.`
  }
  return null
}
