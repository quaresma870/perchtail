import { describe, expect, it } from 'vitest'
import {
  endProblem,
  localInputToUtc,
  orderedCapabilities,
  scopeChoices,
  scopeName,
  toLocalInput,
  type ScopeLists,
} from './grants'
import type { Source } from './types'

const source = (id: number, name: string, isSystem = false) =>
  ({ id, name, is_system: isSystem }) as unknown as Source

const lists: ScopeLists = {
  customers: [{ id: 1, name: 'Acme' }],
  folders: [{ id: 2, name: 'Web', customer_id: 1, parent_folder_id: null }],
  sources: [source(3, 'web-01'), source(4, 'PerchTail application logs', true)],
}

describe('scopeName', () => {
  it('names a scope from the lists', () => {
    expect(scopeName(lists, 'customer', 1)).toBe('Acme')
    expect(scopeName(lists, 'folder', 2)).toBe('Web')
    expect(scopeName(lists, 'source', 3)).toBe('web-01')
  })

  it('falls back to the readable type and id for a scope not listed', () => {
    expect(scopeName(lists, 'customer', 9)).toBe('Customer #9')
    expect(scopeName(lists, 'source', 9)).toBe('Source #9')
  })
})

describe('scopeChoices', () => {
  it('offers the system source only when asked to', () => {
    expect(scopeChoices(lists, 'source').map((c) => c.id)).toEqual([3, 4])
    expect(scopeChoices(lists, 'source', { includeSystem: false }).map((c) => c.id)).toEqual([3])
  })

  it('offers the customers and folders by name', () => {
    expect(scopeChoices(lists, 'customer')).toEqual([{ id: 1, label: 'Acme' }])
    expect(scopeChoices(lists, 'folder')).toEqual([{ id: 2, label: 'Web' }])
  })
})

describe('orderedCapabilities', () => {
  it("keeps the editors' order", () => {
    expect(orderedCapabilities(['run_now', 'view', 'download'])).toEqual(['view', 'download', 'run_now'])
  })
})

describe('local times and UTC', () => {
  it('sends a datetime-local value as the same instant in UTC', () => {
    const local = new Date(2026, 11, 1, 10, 30)
    expect(localInputToUtc('2026-12-01T10:30')).toBe(local.toISOString())
    expect(localInputToUtc('2026-12-01T10:30')?.endsWith('Z')).toBe(true)
  })

  it('refuses what is not a time', () => {
    expect(localInputToUtc('')).toBeNull()
    expect(localInputToUtc('tomorrow')).toBeNull()
  })

  it('round-trips a local time to the minute', () => {
    const date = new Date(2026, 0, 5, 7, 4)
    expect(toLocalInput(date)).toBe('2026-01-05T07:04')
    expect(localInputToUtc(toLocalInput(date))).toBe(date.toISOString())
  })
})

describe('endProblem', () => {
  const now = new Date('2026-12-01T10:00:00Z')

  it('accepts an end in the future within the longest allowed', () => {
    expect(endProblem('2026-12-01T12:00:00Z', 168, now)).toBeNull()
    expect(endProblem('2026-12-08T10:00:00Z', 168, now)).toBeNull()
  })

  it('refuses no end, one in the past and one too far ahead', () => {
    expect(endProblem(null, 168, now)).toMatch(/Enter/)
    expect(endProblem('2026-12-01T10:00:00Z', 168, now)).toMatch(/future/)
    expect(endProblem('2026-12-08T10:01:00Z', 168, now)).toBe('Temporary access can last at most 168 hours.')
  })
})
