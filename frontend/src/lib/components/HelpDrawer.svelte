<script lang="ts">
  import { tick } from 'svelte'
  import { currentHash } from '../hash'
  import {
    closeHelp,
    fetchHelpSection,
    helpDrawer,
    helpIdFromHref,
    helpRoute,
    prepareHelpHtml,
    showHelpInPanel,
    type HelpSection,
  } from '../help'

  // The help panel on the right (lib/help.ts, openHelp): one section of the
  // in-app help, over the page. Mounted once in App.svelte. Built on a modal
  // <dialog>, so the browser keeps the focus inside it; Escape and Close
  // give the focus back to whoever opened it. The panel never changes the
  // route, so it can't take the user away from a form being filled in: a
  // link to another section opens that section in the panel, and "Open in
  // Help" opens the Help page in a new browser tab.

  let dialog: HTMLDialogElement
  let body: HTMLDivElement
  let section: HTMLHeadingElement
  let loaded: HelpSection | null = null
  let missing = false
  let failed = false
  let shownId: string | null = null
  let request = 0
  const titleId = 'help-drawer-title'

  $: state = $helpDrawer
  $: if (dialog) sync(state?.id ?? null)

  async function sync(id: string | null) {
    if (id === shownId) return
    shownId = id
    if (id === null) {
      request++
      loaded = null
      missing = false
      failed = false
      if (dialog.open) dialog.close()
      return
    }
    const mine = ++request
    // Already open: a link inside the section, whose title gets the focus
    // once it has loaded.
    const within = dialog.open
    loaded = null
    missing = false
    failed = false
    if (!dialog.open) dialog.showModal()
    // On opening, the title gets the focus at once, so the panel is
    // announced by its name.
    await tick()
    if (!within) section?.focus()
    try {
      const answer = await fetchHelpSection(id)
      if (mine !== request) return
      loaded = answer
      missing = answer === null
    } catch {
      if (mine !== request) return
      failed = true
    }
    await tick()
    prepareHelpHtml(body)
    if (loaded?.anchor) {
      const target = body?.querySelector<HTMLElement>(`[id="${CSS.escape(loaded.anchor)}"]`)
      target?.scrollIntoView({ block: 'start' })
    } else {
      body?.scrollTo({ top: 0 })
    }
    if (within) section?.focus()
  }

  function onCancel(event: Event) {
    event.preventDefault()
    closeHelp()
  }

  // A link to another help section opens it here, without leaving the page.
  // Links out of PerchTail (https, new tab) are left to the browser.
  function onBodyClick(event: MouseEvent) {
    if (event.defaultPrevented || event.button !== 0) return
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
    const link = (event.target as Element | null)?.closest?.('a')
    if (!link || !body?.contains(link)) return
    const id = helpIdFromHref(link.getAttribute('href'))
    if (id === null) return
    event.preventDefault()
    showHelpInPanel(id)
  }

  // Anything else that changes the route (the browser's Back button, say)
  // leaves the page: the panel goes with it.
  let lastHash = $currentHash
  $: if ($currentHash !== lastHash) {
    lastHash = $currentHash
    if ($helpDrawer) closeHelp(false)
  }
</script>

<dialog
  class="help-drawer"
  bind:this={dialog}
  aria-modal="true"
  aria-labelledby={titleId}
  on:cancel={onCancel}
>
  {#if state}
  <div class="drawer-head">
    <h2 id={titleId} tabindex="-1" bind:this={section}>
      {loaded ? loaded.title : missing || failed ? 'Help' : 'Loading help…'}
    </h2>
    <button class="drawer-close" type="button" aria-label="Close help" on:click={() => closeHelp()}
      >×</button
    >
  </div>
  <!-- svelte-ignore a11y_click_events_have_key_events a11y_no_static_element_interactions -->
  <div class="drawer-body" bind:this={body} on:click={onBodyClick}>
    {#if loaded}
      <p class="drawer-doc">{loaded.document.title}</p>
      <!-- The only place, with Help.svelte, that inserts HTML: the section's
           html, rendered by the server from the shipped guides with embedded
           HTML escaped (app/help.py, html=False; backend/tests/test_help.py
           ::test_images_and_embedded_html). -->
      <div class="help-html">{@html loaded.html}</div>
    {:else if missing}
      <p>This help section isn't available.</p>
    {:else if failed}
      <p class="error">Couldn't load this help section.</p>
    {:else}
      <p class="hint">Loading…</p>
    {/if}
  </div>
  <div class="drawer-foot">
    {#if !missing}
      <a class="btn btn-ghost" href={'#' + helpRoute(state.id)} target="_blank" rel="noopener"
        >Open in Help</a
      >
    {/if}
    <button type="button" class="btn btn-ghost" on:click={() => closeHelp()}>Close</button>
  </div>
  {/if}
</dialog>

<style>
  .help-drawer {
    position: fixed;
    inset: 0 0 0 auto;
    width: min(34rem, 100vw);
    max-width: 100vw;
    height: 100vh;
    height: 100dvh;
    max-height: none;
    margin: 0;
    padding: 0;
    border: none;
    border-left: 1px solid var(--border);
    background: var(--bg-elevated);
    color: var(--text);
    box-shadow: -18px 0 48px rgba(0, 0, 0, 0.45);
  }
  .help-drawer[open] {
    display: flex;
    flex-direction: column;
  }
  .help-drawer::backdrop {
    background: rgba(5, 7, 12, 0.55);
  }
  .drawer-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1rem;
    padding: 1rem 1.25rem 0.6rem;
    border-bottom: 1px solid var(--border-soft);
  }
  h2 {
    margin: 0;
    font-size: 1.1rem;
  }
  h2:focus {
    outline: none;
  }
  h2:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }
  .drawer-close {
    border: none;
    background: none;
    color: var(--text-muted);
    font-size: 1.3rem;
    line-height: 1;
    cursor: pointer;
    padding: 0.2rem 0.4rem;
    border-radius: var(--radius-sm);
  }
  .drawer-close:hover {
    color: var(--text);
    background: var(--bg-hover);
  }
  .drawer-close:focus-visible {
    outline: 2px solid var(--accent);
  }
  .drawer-body {
    flex: 1 1 auto;
    overflow: auto;
    padding: 0.75rem 1.25rem 1.25rem;
  }
  .drawer-doc {
    margin: 0 0 0.25rem;
    color: var(--text-muted);
    font-size: 0.8rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  /* The section's own heading is the panel's title. */
  .help-html > :global(:is(h1, h2):first-child) {
    display: none;
  }
  .drawer-foot {
    display: flex;
    justify-content: flex-end;
    gap: 0.5rem;
    padding: 0.75rem 1.25rem;
    border-top: 1px solid var(--border-soft);
  }
  .drawer-foot a {
    text-decoration: none;
  }
  .error {
    color: var(--danger);
  }
  .hint {
    color: var(--text-muted);
  }
</style>
