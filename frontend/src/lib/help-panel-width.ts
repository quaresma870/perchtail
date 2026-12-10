// Width of the help panel (lib/components/HelpDrawer.svelte), dragged by the
// user or set with its handle's keys, and remembered in this browser only,
// like the Find all panel's height (lib/panel-size.ts).

const KEY = 'perchtail.helpPanelWidth'

/** Below this window width the panel takes the whole window and can't be
 * resized (the CSS breakpoint of HelpDrawer.svelte). */
export const RESIZABLE_FROM_PX = 800
/** How far one arrow key press moves the handle. */
export const KEY_STEP_PX = 32

/** The size of 1rem in pixels (16 unless the user changed it). */
export function remPx(): number {
  if (typeof document === 'undefined') return 16
  const size = parseFloat(getComputedStyle(document.documentElement).fontSize)
  return Number.isFinite(size) && size > 0 ? size : 16
}

/** The narrowest the panel can be dragged: 28rem. */
export function minHelpPanelWidth(rem: number): number {
  return Math.round(28 * rem)
}

/** The widest: 90% of the window, and never below the minimum. */
export function maxHelpPanelWidth(viewport: number, rem: number): number {
  return Math.max(minHelpPanelWidth(rem), Math.floor(viewport * 0.9))
}

/** The width it opens with when none is remembered, as the CSS has it:
 * clamp(36rem, 50vw, 60rem), never more than the window. */
export function defaultHelpPanelWidth(viewport: number, rem: number): number {
  const width = Math.min(Math.max(36 * rem, viewport / 2), 60 * rem)
  return Math.round(Math.min(width, viewport))
}

/** `wanted` kept between the minimum and the maximum for this window. */
export function clampHelpPanelWidth(wanted: number, viewport: number, rem: number): number {
  const min = minHelpPanelWidth(rem)
  const max = maxHelpPanelWidth(viewport, rem)
  return Math.round(Math.min(Math.max(wanted, min), max))
}

/** The width remembered in this browser, or null for the default (nothing
 * stored, storage blocked, or a value that isn't a positive number). A
 * remembered width is kept as it is: it is limited to the window when used
 * (clampHelpPanelWidth), not changed in storage. */
export function loadHelpPanelWidth(): number | null {
  try {
    const raw = localStorage.getItem(KEY)
    if (raw === null || raw.trim() === '') return null
    const value = Number(raw)
    return Number.isFinite(value) && value > 0 ? value : null
  } catch {
    return null
  }
}

export function saveHelpPanelWidth(px: number): void {
  try {
    localStorage.setItem(KEY, String(Math.round(px)))
  } catch {
    // Storage blocked: the width just isn't remembered.
  }
}

/** Back to the default width: the remembered one is forgotten. */
export function clearHelpPanelWidth(): void {
  try {
    localStorage.removeItem(KEY)
  } catch {
    // Storage blocked: nothing was remembered.
  }
}

/** The width the panel has in a window `viewport` pixels wide, with
 * `stored` remembered (or null). */
export function helpPanelWidth(stored: number | null, viewport: number, rem: number): number {
  return stored === null
    ? defaultHelpPanelWidth(viewport, rem)
    : clampHelpPanelWidth(stored, viewport, rem)
}
