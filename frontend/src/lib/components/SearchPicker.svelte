<script lang="ts" context="module">
  let nextId = 0
</script>

<script lang="ts">
  // Picks one item of a possibly long list (a user, a group) by typing part
  // of its name: an ARIA combobox with its list of results below it, in the
  // page's flow. Arrow keys move through the results, Enter or a click picks
  // one, Escape closes the list. Typing again clears the pick.
  import { createEventDispatcher } from 'svelte'
  import { PICKER_LIMIT, pickerResults, type PickerItem } from '../search-picker'

  export let items: PickerItem[]
  /** The picked item's id, or null. Set to null to clear the field. */
  export let value: number | null = null
  /** The field's visible label, also its accessible name. */
  export let label: string
  export let placeholder = 'Type to search'

  const dispatch = createEventDispatcher<{ change: number | null }>()
  const base = `search-picker-${nextId++}`
  const inputId = `${base}-input`
  const listId = `${base}-list`
  const optionId = (index: number) => `${base}-option-${index}`

  let query = ''
  let open = false
  let active = -1
  // The label shown for the current pick, to tell a pick from typing.
  let pickedLabel: string | null = null

  $: ({ shown, total } = pickerResults(items, pickedLabel !== null && query === pickedLabel ? '' : query))
  $: if (active >= shown.length) active = shown.length - 1
  $: syncFromValue(value, items)

  function syncFromValue(current: number | null, all: PickerItem[]) {
    if (current === null) {
      if (pickedLabel !== null) {
        pickedLabel = null
        query = ''
      }
      return
    }
    const item = all.find((i) => i.id === current)
    if (item && pickedLabel !== item.label) {
      pickedLabel = item.label
      query = item.label
    }
  }

  function choose(item: PickerItem) {
    value = item.id
    pickedLabel = item.label
    query = item.label
    open = false
    active = -1
    dispatch('change', item.id)
  }

  function onInput() {
    if (value !== null) {
      value = null
      pickedLabel = null
      dispatch('change', null)
    }
    open = true
    active = shown.length > 0 ? 0 : -1
  }

  function onKeydown(event: KeyboardEvent) {
    switch (event.key) {
      case 'ArrowDown':
        event.preventDefault()
        if (!open) {
          open = true
          active = shown.length > 0 ? 0 : -1
        } else if (shown.length > 0) {
          active = Math.min(active + 1, shown.length - 1)
        }
        break
      case 'ArrowUp':
        event.preventDefault()
        if (open && shown.length > 0) active = Math.max(active - 1, 0)
        break
      case 'Home':
        if (open && shown.length > 0) {
          event.preventDefault()
          active = 0
        }
        break
      case 'End':
        if (open && shown.length > 0) {
          event.preventDefault()
          active = shown.length - 1
        }
        break
      case 'Enter':
        // Picks the highlighted result instead of submitting the form.
        if (open && active >= 0 && shown[active]) {
          event.preventDefault()
          choose(shown[active])
        }
        break
      case 'Escape':
        // Closes the list only, not the popup around it.
        if (open) {
          event.preventDefault()
          event.stopPropagation()
          open = false
          active = -1
        }
        break
    }
  }
</script>

<div class="picker">
  <label for={inputId}>{label}</label>
  <input
    id={inputId}
    class="input"
    type="text"
    role="combobox"
    autocomplete="off"
    spellcheck="false"
    aria-autocomplete="list"
    aria-expanded={open && shown.length > 0}
    aria-controls={listId}
    aria-activedescendant={open && active >= 0 ? optionId(active) : undefined}
    {placeholder}
    bind:value={query}
    on:input={onInput}
    on:focus={() => (open = true)}
    on:click={() => (open = true)}
    on:blur={() => {
      open = false
      active = -1
    }}
    on:keydown={onKeydown}
  />
  <ul id={listId} role="listbox" aria-label="{label}: results" hidden={!open || shown.length === 0}>
    {#each shown as item, index (item.id)}
      <li
        id={optionId(index)}
        role="option"
        tabindex="-1"
        aria-selected={item.id === value}
        class:active={index === active}
        class:picked={item.id === value}
        on:mousedown|preventDefault={() => choose(item)}
      >
        <span class="item-label">{item.label}</span>
        {#if item.detail}<span class="item-detail">{item.detail}</span>{/if}
      </li>
    {/each}
  </ul>
  {#if open && shown.length === 0}
    <p class="hint" role="status">{items.length === 0 ? 'Nothing to pick.' : 'No match.'}</p>
  {:else if open && total > shown.length}
    <p class="hint">Showing {shown.length} of {total}: type to narrow.</p>
  {/if}
</div>

<style>
  .picker {
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
    flex: 0 1 320px;
    min-width: 0;
  }
  label {
    font-size: 0.85rem;
    color: var(--text-muted);
  }
  ul {
    list-style: none;
    margin: 0;
    padding: 0.2rem 0;
    max-height: 14rem;
    overflow-y: auto;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--bg-elevated);
  }
  ul[hidden] {
    display: none;
  }
  li {
    display: flex;
    gap: 0.5rem;
    align-items: baseline;
    padding: 0.3rem 0.6rem;
    font-size: 0.85rem;
    color: var(--text);
    cursor: pointer;
  }
  li.active {
    background: var(--accent-soft);
    color: var(--accent-hover);
  }
  li.picked .item-label {
    font-weight: 600;
  }
  li.picked .item-label::after {
    content: ' ✓';
  }
  .item-detail {
    color: var(--text-faint);
    font-size: 0.8rem;
  }
  li.active .item-detail {
    color: inherit;
  }
  .hint {
    font-size: 0.78rem;
    color: var(--text-faint);
    margin: 0;
  }
</style>
