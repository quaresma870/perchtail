<script lang="ts">
  import { onDestroy, tick } from 'svelte'
  import { push, replace } from 'svelte-spa-router'
  import {
    HELP_SEARCH_MIN_CHARS,
    fetchHelpSection,
    firstHelpSection,
    helpIndex,
    helpRoute,
    loadHelpIndex,
    prepareHelpHtml,
    searchHelp,
    splitHelpId,
    type HelpSearchResult,
    type HelpSection,
  } from '../lib/help'

  // Help (#/help, #/help/<doc>, #/help/<doc>/<anchor>): the public guides as
  // the server filters them for the user's role (GET /help). The index on
  // the left, the search on top, one section at a time. A section the server
  // doesn't answer (missing or not for this role, the same 404) is "not
  // available"; nothing here decides who sees what.
  export let params: { doc?: string; anchor?: string } = {}

  const SEARCH_DELAY_MS = 250

  let section: HelpSection | null = null
  let missing = false
  let failed = false
  let loading = false
  let emptyHelp = false
  let request = 0
  let title: HTMLHeadingElement
  let content: HTMLDivElement
  // Documents whose sections are listed in the index.
  let expanded = new Set<string>()
  // Below 800 px the index sits above the page, closed until asked for.
  let indexOpen = false

  let query = ''
  let results: HelpSearchResult[] = []
  let searched = ''
  let searching = false
  let searchTimer: ReturnType<typeof setTimeout> | undefined
  let searchRequest = 0
  // The next navigation came from the search: the focus stays where it is.
  let fromSearch = false
  // The results drop down under the box like any drop-down list: they close
  // on a choice, Escape, a click outside or an empty box, and open again
  // when the box gets the focus or a click while it still has text.
  let listOpen = false
  let searchBox: HTMLDivElement
  let searchInput: HTMLInputElement
  $: hasQuery = query.trim().length >= HELP_SEARCH_MIN_CHARS

  loadHelpIndex()

  $: wanted = params.doc ? (params.anchor ? `${params.doc}/${params.anchor}` : params.doc) : null
  $: open(wanted)

  async function open(id: string | null) {
    const mine = ++request
    if (id === null) {
      const index = await loadHelpIndex()
      if (mine !== request) return
      const first = firstHelpSection(index)
      emptyHelp = first === null
      if (first) replace(helpRoute(first))
      return
    }
    emptyHelp = false
    loading = true
    missing = false
    failed = false
    const keepFocus = fromSearch
    fromSearch = false
    try {
      const answer = await fetchHelpSection(id)
      if (mine !== request) return
      section = answer
      missing = answer === null
      if (answer) expanded = new Set([...expanded, answer.document.id])
    } catch {
      if (mine !== request) return
      section = null
      failed = true
    } finally {
      if (mine === request) loading = false
    }
    await tick()
    if (mine !== request) return
    prepareHelpHtml(content)
    indexOpen = false
    placeView(id, keepFocus)
  }

  /** Scrolls to the heading asked for and gives it the focus, unless the
   * navigation came from the search. */
  function placeView(id: string, keepFocus: boolean) {
    const { anchor } = splitHelpId(id)
    if (!section || !anchor) {
      content?.closest('.help-main')?.scrollTo({ top: 0 })
      return
    }
    const target = section.anchor
      ? content?.querySelector<HTMLElement>(`[id="${CSS.escape(section.anchor)}"]`)
      : title
    if (!target) return
    if (target !== title) target.setAttribute('tabindex', '-1')
    target.scrollIntoView({ block: 'start' })
    if (!keepFocus) target.focus({ preventScroll: true })
  }

  function toggle(doc: string) {
    const next = new Set(expanded)
    if (next.has(doc)) next.delete(doc)
    else next.add(doc)
    expanded = next
  }

  function onQueryInput() {
    clearTimeout(searchTimer)
    const q = query.trim()
    if (q.length < HELP_SEARCH_MIN_CHARS) {
      searchRequest++
      results = []
      searched = ''
      searching = false
      listOpen = false
      return
    }
    listOpen = true
    searching = true
    searchTimer = setTimeout(() => runSearch(q), SEARCH_DELAY_MS)
  }

  async function runSearch(q: string) {
    const mine = ++searchRequest
    try {
      const found = await searchHelp(q)
      if (mine !== searchRequest) return
      results = found
    } catch {
      if (mine !== searchRequest) return
      results = []
    }
    searched = q
    searching = false
  }

  function onQueryKeydown(event: KeyboardEvent) {
    if (event.key === 'Enter' && results.length > 0) {
      event.preventDefault()
      openResult(results[0])
    } else if (event.key === 'Escape' && listOpen) {
      // Closes the list; the text stays (a search box would clear it).
      event.preventDefault()
      listOpen = false
    }
  }

  function onListKeydown(event: KeyboardEvent) {
    if (event.key !== 'Escape') return
    event.preventDefault()
    // The focus first: the box getting it would open the list again.
    searchInput?.focus()
    listOpen = false
  }

  function reopenList() {
    if (hasQuery) listOpen = true
  }

  function onWindowPointerDown(event: PointerEvent) {
    if (listOpen && !searchBox?.contains(event.target as Node)) listOpen = false
  }

  function openResult(result: HelpSearchResult) {
    listOpen = false
    fromSearch = true
    push(helpRoute(result.id))
  }

  onDestroy(() => clearTimeout(searchTimer))
</script>

<svelte:window on:pointerdown={onWindowPointerDown} />

<div class="help-page">
  <aside class="help-index" class:open={indexOpen}>
    <button
      type="button"
      class="btn btn-ghost index-toggle"
      aria-expanded={indexOpen}
      aria-controls="help-contents"
      on:click={() => (indexOpen = !indexOpen)}>Contents</button
    >
    <nav id="help-contents" aria-label="Help contents">
      {#if $helpIndex}
        {#each $helpIndex.groups as group, g (group.label)}
          <p class="group-label" id={`help-group-${g}`}>{group.label}</p>
          <ul class="documents" aria-labelledby={`help-group-${g}`}>
            {#each group.documents as document (document.id)}
              {@const isOpen = expanded.has(document.id)}
              <li>
                <button
                  type="button"
                  class="document"
                  aria-expanded={isOpen}
                  aria-controls={`help-doc-${document.id}`}
                  on:click={() => toggle(document.id)}
                >
                  <svg class="chevron" class:open={isOpen} viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
                    <path d="M6 4l4 4-4 4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                  {document.title}
                </button>
                {#if isOpen}
                  <ul class="sections" id={`help-doc-${document.id}`}>
                    {#each document.sections as item (item.id)}
                      <li>
                        <a
                          href={'#' + helpRoute(item.id)}
                          aria-current={section?.id === item.id ? 'page' : undefined}>{item.title}</a
                        >
                      </li>
                    {/each}
                  </ul>
                {/if}
              </li>
            {/each}
          </ul>
        {/each}
      {:else}
        <p class="hint">Loading…</p>
      {/if}
    </nav>
  </aside>

  <div class="help-main">
    <div class="help-search" role="search" bind:this={searchBox}>
      <input
        bind:this={searchInput}
        type="search"
        class="input"
        placeholder="Search help"
        aria-label="Search help"
        aria-describedby="help-search-status"
        maxlength="100"
        bind:value={query}
        on:input={onQueryInput}
        on:keydown={onQueryKeydown}
        on:focus={reopenList}
        on:click={reopenList}
      />
      <p id="help-search-status" class="search-status" role="status">
        {#if !listOpen}
          <!-- Nothing while the list is closed. -->
        {:else if searching}
          Searching…
        {:else if searched && results.length === 0}
          Nothing found for “{searched}”.
        {:else if searched}
          {results.length} {results.length === 1 ? 'section' : 'sections'} found.
        {/if}
      </p>
      {#if listOpen && results.length > 0 && hasQuery}
        <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
        <ul class="results" aria-label="Search results" on:keydown={onListKeydown}>
          {#each results as result (result.id)}
            <li>
              <a href={'#' + helpRoute(result.id)} on:click|preventDefault={() => openResult(result)}>
                <span class="result-title">{result.title}</span>
                <span class="result-doc">{result.document_title}</span>
                <span class="result-snippet">{result.snippet}</span>
              </a>
            </li>
          {/each}
        </ul>
      {/if}
    </div>

    <article class="help-article" aria-busy={loading}>
      {#if emptyHelp}
        <h1>Help</h1>
        <p>No help is available.</p>
      {:else if missing}
        <h1>Help</h1>
        <p>This help section isn't available.</p>
        <p><a href="#/help">Go to the start of Help</a></p>
      {:else if failed}
        <h1>Help</h1>
        <p class="error">Couldn't load this help section. Try again later.</p>
      {:else if section}
        <p class="help-doc">{section.document.title}</p>
        <h1 tabindex="-1" bind:this={title}>{section.title}</h1>
        <!-- The only place, with HelpDrawer.svelte, that inserts HTML: the
             section's html, rendered by the server from the shipped guides
             with embedded HTML escaped (app/help.py, html=False;
             backend/tests/test_help.py::test_images_and_embedded_html). -->
        <div class="help-html" bind:this={content}>{@html section.html}</div>
        {#if section.previous || section.next}
          <nav class="pager" aria-label="Previous and next sections">
            {#if section.previous}
              <a class="prev" href={'#' + helpRoute(section.previous.id)}>
                <span class="pager-label">Previous</span>
                <span>{section.previous.title}</span>
              </a>
            {/if}
            {#if section.next}
              <a class="next" href={'#' + helpRoute(section.next.id)}>
                <span class="pager-label">Next</span>
                <span>{section.next.title}</span>
              </a>
            {/if}
          </nav>
        {/if}
      {:else}
        <h1>Help</h1>
        <p class="hint">Loading…</p>
      {/if}
    </article>
  </div>
</div>

<style>
  .help-page {
    display: flex;
    flex: 1 1 auto;
    min-height: 0;
  }
  .help-index {
    flex: 0 0 17rem;
    width: 17rem;
    overflow: auto;
    border-right: 1px solid var(--border-soft);
    background: var(--bg-elevated);
    padding: 1rem 0.75rem 1.5rem;
  }
  .index-toggle {
    display: none;
  }
  .group-label {
    margin: 1rem 0.5rem 0.3rem;
    color: var(--text-muted);
    font-size: 0.72rem;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
  }
  .group-label:first-child {
    margin-top: 0;
  }
  ul {
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .document {
    display: flex;
    align-items: center;
    gap: 0.35rem;
    width: 100%;
    padding: 0.35rem 0.5rem;
    border: none;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text);
    font-size: 0.86rem;
    font-weight: 500;
    text-align: left;
    cursor: pointer;
  }
  .document:hover {
    background: var(--bg-hover);
  }
  .document:focus-visible,
  .sections a:focus-visible,
  .results a:focus-visible,
  .pager a:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: -2px;
  }
  .chevron {
    flex: none;
    color: var(--text-muted);
    transition: transform 0.15s;
  }
  .chevron.open {
    transform: rotate(90deg);
  }
  .sections {
    margin: 0.1rem 0 0.4rem 1.2rem;
    border-left: 1px solid var(--border-soft);
  }
  .sections a {
    display: block;
    padding: 0.25rem 0.6rem;
    border-radius: var(--radius-sm);
    color: var(--text-muted);
    font-size: 0.83rem;
    text-decoration: none;
  }
  .sections a:hover {
    background: var(--bg-hover);
    color: var(--text);
  }
  .sections a[aria-current='page'] {
    background: var(--accent-soft);
    color: var(--text);
    font-weight: 600;
  }
  .help-main {
    flex: 1 1 auto;
    min-width: 0;
    overflow: auto;
    padding: 1.25rem 2rem 2.5rem;
  }
  /* A box of a fixed width (less on a narrow screen); its results drop down
     at the same width. */
  .help-search {
    width: min(36rem, 100%);
    margin-bottom: 1rem;
  }
  .help-search input {
    width: 100%;
  }
  .search-status {
    margin: 0.3rem 0 0;
    min-height: 1.2em;
    color: var(--text-muted);
    font-size: 0.8rem;
  }
  .search-status:empty {
    min-height: 0;
  }
  .results {
    margin-top: 0.4rem;
    max-height: 22rem;
    overflow: auto;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--bg-elevated);
  }
  .results li + li {
    border-top: 1px solid var(--border-soft);
  }
  .results a {
    display: grid;
    grid-template-columns: 1fr auto;
    gap: 0.1rem 0.75rem;
    padding: 0.5rem 0.75rem;
    color: var(--text);
    text-decoration: none;
  }
  .results a:hover {
    background: var(--bg-hover);
  }
  .result-title {
    font-weight: 600;
  }
  .result-doc {
    color: var(--text-muted);
    font-size: 0.78rem;
  }
  .result-snippet {
    grid-column: 1 / -1;
    color: var(--text-muted);
    font-size: 0.82rem;
  }
  /* The article uses all the room right of the index; a table too wide
     for it scrolls sideways (app.css, .help-html table). */
  .help-article {
    min-width: 0;
  }
  .help-doc {
    margin: 0;
    color: var(--text-muted);
    font-size: 0.8rem;
    letter-spacing: 0.04em;
    text-transform: uppercase;
  }
  h1 {
    margin: 0.2rem 0 0.75rem;
    font-size: 1.5rem;
  }
  h1:focus {
    outline: none;
  }
  h1:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }
  /* The section's own heading is the page's title above. */
  .help-html > :global(:is(h1, h2):first-child) {
    display: none;
  }
  .pager {
    display: flex;
    justify-content: space-between;
    gap: 1rem;
    margin-top: 2rem;
    padding-top: 1rem;
    border-top: 1px solid var(--border-soft);
  }
  .pager a {
    display: flex;
    flex-direction: column;
    max-width: 48%;
    padding: 0.5rem 0.75rem;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    color: var(--text);
    text-decoration: none;
  }
  .pager a:hover {
    border-color: var(--accent-border);
  }
  .pager .next {
    margin-left: auto;
    text-align: right;
  }
  .pager-label {
    color: var(--text-muted);
    font-size: 0.75rem;
  }
  .hint {
    color: var(--text-muted);
  }
  .error {
    color: var(--danger);
  }

  @media (max-width: 799.98px) {
    .help-page {
      flex-direction: column;
      overflow: auto;
    }
    .help-index {
      flex: none;
      width: auto;
      overflow: visible;
      border-right: none;
      border-bottom: 1px solid var(--border-soft);
      padding: 0.6rem 1rem;
    }
    .index-toggle {
      display: inline-flex;
    }
    .help-index nav {
      display: none;
      margin-top: 0.6rem;
    }
    .help-index.open nav {
      display: block;
    }
    .help-main {
      overflow: visible;
      padding: 1rem;
    }
  }
</style>
