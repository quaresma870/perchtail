import { describe, expect, it } from 'vitest'
import { pickerResults, sortPickerItems, type PickerItem } from './search-picker'

const items: PickerItem[] = [
  { id: 3, label: 'mike', detail: 'Mike Ross' },
  { id: 1, label: 'Alice', detail: 'Alice Smith' },
  { id: 2, label: 'bob', detail: null },
  { id: 4, label: 'carol', detail: 'Carol Ross' },
]

describe('search picker', () => {
  it('orders by label, ignoring case', () => {
    expect(sortPickerItems(items).map((i) => i.label)).toEqual(['Alice', 'bob', 'carol', 'mike'])
  })

  it('lists everything, ordered, with no query', () => {
    const { shown, total } = pickerResults(items, '')
    expect(total).toBe(4)
    expect(shown.map((i) => i.id)).toEqual([1, 2, 4, 3])
  })

  it('matches the label and the detail, every word, ignoring case', () => {
    expect(pickerResults(items, 'ross').shown.map((i) => i.label)).toEqual(['carol', 'mike'])
    expect(pickerResults(items, 'ALI').shown.map((i) => i.label)).toEqual(['Alice'])
    expect(pickerResults(items, 'mike ross').shown.map((i) => i.label)).toEqual(['mike'])
    expect(pickerResults(items, 'nobody').total).toBe(0)
  })

  it('shows at most the limit, and says how many match', () => {
    const many = Array.from({ length: 120 }, (_, i) => ({ id: i, label: `user-${String(i).padStart(3, '0')}` }))
    const { shown, total } = pickerResults(many, 'user', 50)
    expect(total).toBe(120)
    expect(shown).toHaveLength(50)
    expect(shown[0].label).toBe('user-000')
  })
})
