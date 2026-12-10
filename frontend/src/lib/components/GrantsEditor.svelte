<script lang="ts">
  // The grants of a role, a group or one user (their own grants): a table of
  // the grants and a form to add one. Each grant added or removed is saved at
  // once, through `grantsPath` (GET and POST) and `grantsPath/{id}` (DELETE).
  import { onMount } from 'svelte'
  import { api, ApiError } from '../api'
  import { ALL_CAPABILITIES, CAPABILITY_HINTS, CAPABILITY_LABELS, SCOPE_TYPE_LABELS } from '../capabilities'
  import { loadScopeLists, scopeChoices, scopeName, type ScopeLists } from '../grants'
  import type { Capability, ScopeType, ScopedGrant } from '../types'

  export let grantsPath: string
  /** No add form and no Remove buttons. */
  export let readonly = false
  export let title = 'Access grants'
  export let hint =
    'Most specific scope wins: a source grant beats a folder grant, which beats a (possibly deeper) parent folder\'s, which beats the customer grant.'
  export let emptyText = 'No grants yet.'
  /** Whether the built-in application-log source is offered (roles only: no
   * group or user grant can reach it). */
  export let includeSystemSources = true
  /** Called after a grant is added or removed. */
  export let onChange: () => void = () => {}

  const SCOPE_TYPES: ScopeType[] = ['customer', 'folder', 'source']

  let grants: ScopedGrant[] = []
  let lists: ScopeLists = { customers: [], folders: [], sources: [] }
  let loading = true
  let error = ''

  let newScopeType: ScopeType = 'customer'
  let newScopeId: number | null = null
  let newCaps = new Set<Capability>()

  $: options = scopeChoices(lists, newScopeType, { includeSystem: includeSystemSources })

  function toggle(cap: Capability) {
    const next = new Set(newCaps)
    if (next.has(cap)) next.delete(cap)
    else next.add(cap)
    newCaps = next
  }

  /** A grant being prepared but not added yet. */
  export function isDirty(): boolean {
    return newScopeId !== null || newCaps.size > 0
  }

  async function loadGrants() {
    grants = await api.get<ScopedGrant[]>(grantsPath)
  }

  onMount(async () => {
    try {
      const [, loaded] = await Promise.all([loadGrants(), loadScopeLists()])
      lists = loaded
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to load the grants'
    } finally {
      loading = false
    }
  })

  async function addGrant() {
    if (newScopeId === null || newCaps.size === 0) return
    error = ''
    try {
      await api.post(grantsPath, {
        scope_type: newScopeType,
        scope_id: newScopeId,
        capabilities: ALL_CAPABILITIES.filter((cap) => newCaps.has(cap)),
      })
      newScopeId = null
      newCaps = new Set()
      await loadGrants()
      onChange()
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to add grant'
    }
  }

  async function removeGrant(grant: ScopedGrant) {
    error = ''
    try {
      await api.delete(`${grantsPath}/${grant.id}`)
      grants = grants.filter((g) => g.id !== grant.id)
      onChange()
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to remove grant'
    }
  }
</script>

<div class="grants card">
  <h2>{title}</h2>
  {#if hint}
    <p class="hint">{hint}</p>
  {/if}
  {#if error}
    <p class="error" role="alert">{error}</p>
  {/if}
  {#if loading}
    <p class="hint">Loading grants…</p>
  {:else}
    <table>
      <thead>
        <tr>
          <th>Scope</th>
          <th>Target</th>
          <th>Capabilities</th>
          <th><span class="visually-hidden">Actions</span></th>
        </tr>
      </thead>
      <tbody>
        {#each grants as grant (grant.id)}
          <tr>
            <td><span class="badge badge-muted">{SCOPE_TYPE_LABELS[grant.scope_type]}</span></td>
            <td class="target">{scopeName(lists, grant.scope_type, grant.scope_id)}</td>
            <td class="cap-list">
              {#each grant.capabilities as cap}
                <span class="badge badge-accent" title={CAPABILITY_HINTS[cap]}>{CAPABILITY_LABELS[cap]}</span>
              {/each}
              {#if grant.capabilities.length === 0}—{/if}
            </td>
            <td>
              {#if !readonly}
                <button class="btn btn-danger btn-sm" on:click={() => removeGrant(grant)}>Remove</button>
              {/if}
            </td>
          </tr>
        {/each}
        {#if grants.length === 0}
          <tr>
            <td colspan="4" class="empty">{emptyText}</td>
          </tr>
        {/if}
      </tbody>
    </table>

    {#if !readonly}
      <form class="add-grant" on:submit|preventDefault={addGrant}>
        <select
          class="input"
          aria-label="Grant scope type"
          bind:value={newScopeType}
          on:change={() => (newScopeId = null)}
        >
          {#each SCOPE_TYPES as scopeType}
            <option value={scopeType}>{SCOPE_TYPE_LABELS[scopeType]}</option>
          {/each}
        </select>
        <select class="input" aria-label="Grant target" bind:value={newScopeId}>
          <option value={null}>— pick —</option>
          {#each options as opt (opt.id)}
            <option value={opt.id}>{opt.label}</option>
          {/each}
        </select>
        <div class="cap-checks">
          {#each ALL_CAPABILITIES as cap}
            <label class="chip" class:chip-active={newCaps.has(cap)} title={CAPABILITY_HINTS[cap]}>
              <input
                type="checkbox"
                aria-label={`Grant ${CAPABILITY_LABELS[cap]}`}
                checked={newCaps.has(cap)}
                on:change={() => toggle(cap)}
              />
              {CAPABILITY_LABELS[cap]}
            </label>
          {/each}
        </div>
        <button class="btn btn-primary" type="submit">Add grant</button>
      </form>
    {/if}
  {/if}
</div>

<style>
  .grants {
    padding: 1.5rem;
  }
  h2 {
    font-size: 1rem;
    margin: 0 0 0.4rem;
    color: var(--text);
  }
  table {
    width: 100%;
    border-collapse: collapse;
    margin: 0.75rem 0;
  }
  th,
  td {
    text-align: left;
    padding: 0.5rem 0.6rem;
    font-size: 0.85rem;
    border-bottom: 1px solid var(--border-soft);
  }
  th {
    color: var(--text-faint);
    font-size: 0.7rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    font-weight: 600;
  }
  .target {
    color: var(--text);
    font-weight: 500;
  }
  .cap-list {
    display: flex;
    gap: 0.3rem;
    flex-wrap: wrap;
  }
  .badge-accent {
    background: var(--accent-soft);
    color: var(--accent-hover);
  }
  .badge-muted {
    background: var(--muted-badge-bg);
    color: var(--muted-badge-text);
  }
  .add-grant {
    display: flex;
    gap: 0.6rem;
    align-items: center;
    flex-wrap: wrap;
  }
  .add-grant select {
    flex: 0 0 160px;
  }
  .cap-checks {
    display: flex;
    gap: 0.4rem;
    flex-wrap: wrap;
  }
  .chip {
    display: inline-flex;
    flex-direction: row;
    align-items: center;
    gap: 0.3rem;
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 0.25rem 0.65rem;
    font-size: 0.75rem;
    color: var(--text-muted);
    cursor: pointer;
  }
  .chip input {
    accent-color: var(--accent);
  }
  .chip-active {
    border-color: var(--accent-border);
    background: var(--accent-soft);
    color: var(--accent-hover);
  }
  .empty {
    text-align: center;
    color: var(--text-faint);
    padding: 1.5rem 0;
  }
  .hint {
    font-size: 0.78rem;
    color: var(--text-faint);
    margin: 0;
  }
  .error {
    color: var(--danger);
    margin: 0.4rem 0 0;
  }
  .visually-hidden {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
    white-space: nowrap;
  }
  button[type='submit'] {
    padding: 0.6rem 1.2rem;
  }
</style>
