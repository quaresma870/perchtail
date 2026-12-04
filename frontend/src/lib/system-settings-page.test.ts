import { describe, expect, it } from 'vitest'
import { LIMIT_FIELDS, NAME_INDEX_MINUTES } from './system-settings-page'

describe('the ranges of the limit and index fields', () => {
  it('match what the server accepts', () => {
    const ranges = Object.fromEntries(
      LIMIT_FIELDS.map((field) => [field.key, [field.min, field.max]]),
    )
    expect(ranges).toMatchObject({
      concurrency_global: [1, 32],
      concurrency_per_source: [1, 16],
      concurrency_user_transfers: [1, 8],
    })
    expect(NAME_INDEX_MINUTES).toEqual({ min: 15, max: 1440 })
  })
})
