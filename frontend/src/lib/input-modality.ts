// Whether the last thing the user did was with a pointer (mouse, pen,
// touch) or with the keyboard, for menus that move the focus to an item
// when they open: the item is highlighted only for the keyboard. Browsers'
// own :focus-visible can't tell here, as a right-click on an element that
// already showed its focus ring keeps it for the next focused element.

let pointer = false

if (typeof window !== 'undefined') {
  window.addEventListener('pointerdown', () => (pointer = true), true)
  window.addEventListener('keydown', () => (pointer = false), true)
}

export function lastInputWasPointer(): boolean {
  return pointer
}
