import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  clampHelpPanelWidth,
  clearHelpPanelWidth,
  defaultHelpPanelWidth,
  helpPanelWidth,
  loadHelpPanelWidth,
  maxHelpPanelWidth,
  minHelpPanelWidth,
  saveHelpPanelWidth,
} from './help-panel-width'

const REM = 16
const KEY = 'perchtail.helpPanelWidth'

describe('limits', () => {
  it('is at least 28rem and at most 90% of the window', () => {
    expect(minHelpPanelWidth(REM)).toBe(448)
    expect(maxHelpPanelWidth(1460, REM)).toBe(1314)
    expect(clampHelpPanelWidth(100, 1460, REM)).toBe(448)
    expect(clampHelpPanelWidth(5000, 1460, REM)).toBe(1314)
    expect(clampHelpPanelWidth(800.4, 1460, REM)).toBe(800)
  })

  it('keeps the minimum when 90% of the window is narrower', () => {
    expect(maxHelpPanelWidth(480, REM)).toBe(448)
    expect(clampHelpPanelWidth(600, 480, REM)).toBe(448)
  })

  it('follows the size of a rem', () => {
    expect(minHelpPanelWidth(20)).toBe(560)
  })
})

describe('default width', () => {
  it('is clamp(36rem, 50vw, 60rem)', () => {
    expect(defaultHelpPanelWidth(1460, REM)).toBe(730)
    expect(defaultHelpPanelWidth(1000, REM)).toBe(576)
    expect(defaultHelpPanelWidth(2560, REM)).toBe(960)
  })

  it('is never wider than the window', () => {
    expect(defaultHelpPanelWidth(500, REM)).toBe(500)
  })
})

describe('remembered width', () => {
  afterEach(() => {
    localStorage.clear()
    vi.restoreAllMocks()
  })

  it('round-trips a saved width', () => {
    saveHelpPanelWidth(901.6)
    expect(localStorage.getItem(KEY)).toBe('902')
    expect(loadHelpPanelWidth()).toBe(902)
    expect(helpPanelWidth(loadHelpPanelWidth(), 1460, REM)).toBe(902)
  })

  it('uses the default when nothing, or nothing valid, is saved', () => {
    expect(loadHelpPanelWidth()).toBeNull()
    expect(helpPanelWidth(null, 1460, REM)).toBe(730)
    for (const invalid of ['abc', '', ' ', '-20', '0', 'NaN', 'Infinity']) {
      localStorage.setItem(KEY, invalid)
      expect(loadHelpPanelWidth(), invalid).toBeNull()
    }
  })

  it('limits a saved width that no longer fits the window, without forgetting it', () => {
    saveHelpPanelWidth(1300)
    expect(helpPanelWidth(loadHelpPanelWidth(), 1000, REM)).toBe(900)
    expect(localStorage.getItem(KEY)).toBe('1300')
    expect(helpPanelWidth(loadHelpPanelWidth(), 1460, REM)).toBe(1300)
  })

  it('goes back to the default when reset', () => {
    saveHelpPanelWidth(1000)
    clearHelpPanelWidth()
    expect(localStorage.getItem(KEY)).toBeNull()
    expect(helpPanelWidth(loadHelpPanelWidth(), 1460, REM)).toBe(730)
  })

  it('copes with storage that is blocked', () => {
    const blocked = () => {
      throw new DOMException('blocked', 'SecurityError')
    }
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(blocked)
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(blocked)
    vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(blocked)
    expect(() => saveHelpPanelWidth(900)).not.toThrow()
    expect(() => clearHelpPanelWidth()).not.toThrow()
    expect(loadHelpPanelWidth()).toBeNull()
    expect(helpPanelWidth(loadHelpPanelWidth(), 1460, REM)).toBe(730)
  })
})
