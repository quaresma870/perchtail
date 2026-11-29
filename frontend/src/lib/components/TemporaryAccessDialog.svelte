<script lang="ts">
  // "Grant temporary access" (#247): to a user or a group, on a customer,
  // folder or source, with capabilities, until a time picked in the
  // browser's time zone and sent in UTC, and a reason.
  import { createEventDispatcher, onMount } from 'svelte'
  import { api, ApiError } from '../api'
  import { ALL_CAPABILITIES, CAPABILITY_HINTS, CAPABILITY_LABELS, SCOPE_TYPE_LABELS } from '../capabilities'
  import {
    endProblem,
    loadScopeLists,
    localInputToUtc,
    orderedCapabilities,
    scopeChoices,
    toLocalInput,
    type ScopeLists,
  } from '../grants'
  import type { AppUser, Capability, ScopeType, TemporaryAccess, UserGroup } from '../types'
  import Modal from './Modal.svelte'
  import SearchPicker from './SearchPicker.svelte'

  /** The longest temporary access allowed, in hours. */
  export let maxHours: number
  /** Given to this user only (from the user's access): no holder to pick. */
  export let fixedUser: { id: number; username: string } | null = null

  const dispatch = createEventDispatcher<{ close: void; created: TemporaryAccess }>()
  const SCOPE_TYPES: ScopeType[] = ['customer', 'folder', 'source']
  const MAX_REASON = 500

  let holderType: 'user' | 'group' = 'user'
  let holderId: number | null = fixedUser?.id ?? null
  let users: AppUser[] = []
  let groups: UserGroup[] = []
  let lists: ScopeLists = { customers: [], folders: [], sources: [] }
  let scopeType: ScopeType = 'customer'
  let scopeId: number | null = null
  let caps = new Set<Capability>(['view'])
  let endsAt = toLocalInput(new Date(Date.now() + Math.min(24, maxHours) * 3600_000))
  let reason = ''
  let saving = false
  let error = ''

  $: options = scopeChoices(lists, scopeType, { includeSystem: false })
  $: holders =
    holderType === 'user'
      ? users.filter((u) => u.active).map((u) => ({ id: u.id, label: u.username, detail: u.display_name }))
      : groups.map((g) => ({ id: g.id, label: g.name }))
  $: maxInput = toLocalInput(new Date(Date.now() + maxHours * 3600_000))

  onMount(async () => {
    lists = await loadScopeLists()
    if (!fixedUser) {
      ;[users, groups] = await Promise.all([
        api.get<AppUser[]>('/users').catch(() => [] as AppUser[]),
        api.get<UserGroup[]>('/groups').catch(() => [] as UserGroup[]),
      ])
    }
  })

  function toggle(cap: Capability) {
    const next = new Set(caps)
    if (next.has(cap)) next.delete(cap)
    else next.add(cap)
    caps = next
  }

  async function submit() {
    error = ''
    const expiresAt = localInputToUtc(endsAt)
    const problem =
      (holderId === null ? `Pick the ${holderType} it is given to.` : null) ??
      (scopeId === null ? 'Pick the customer, folder or source.' : null) ??
      (caps.size === 0 ? 'Pick at least one capability.' : null) ??
      endProblem(expiresAt, maxHours) ??
      (reason.trim() === '' ? 'Give the reason.' : null)
    if (problem) {
      error = problem
      return
    }
    saving = true
    try {
      const created = await api.post<TemporaryAccess>('/temporary-access', {
        user_id: holderType === 'user' ? holderId : null,
        group_id: holderType === 'group' ? holderId : null,
        scope_type: scopeType,
        scope_id: scopeId,
        capabilities: orderedCapabilities(caps),
        expires_at: expiresAt,
        reason: reason.trim(),
      })
      dispatch('created', created)
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to grant temporary access'
    } finally {
      saving = false
    }
  }
</script>

<Modal title="Grant temporary access" wide on:close={() => dispatch('close')}>
  <form id="temporary-access-form" class="form" on:submit|preventDefault={submit}>
    {#if fixedUser}
      <p class="hint">To <strong>{fixedUser.username}</strong>.</p>
    {:else}
      <fieldset class="row">
        <legend>Given to</legend>
        <label class="inline">
          <input type="radio" value="user" bind:group={holderType} on:change={() => (holderId = null)} /> A user
        </label>
        <label class="inline">
          <input type="radio" value="group" bind:group={holderType} on:change={() => (holderId = null)} /> A group
        </label>
      </fieldset>
      {#key holderType}
        <SearchPicker label={holderType === 'user' ? 'User' : 'Group'} items={holders} bind:value={holderId} />
      {/key}
    {/if}
    <div class="row">
      <label>
        Scope
        <select class="input" bind:value={scopeType} on:change={() => (scopeId = null)}>
          {#each SCOPE_TYPES as type}
            <option value={type}>{SCOPE_TYPE_LABELS[type]}</option>
          {/each}
        </select>
      </label>
      <label class="grow">
        Target
        <select class="input" bind:value={scopeId}>
          <option value={null}>— pick —</option>
          {#each options as opt (opt.id)}
            <option value={opt.id}>{opt.label}</option>
          {/each}
        </select>
      </label>
    </div>
    <fieldset class="caps">
      <legend>Capabilities</legend>
      {#each ALL_CAPABILITIES as cap}
        <label class="chip" class:chip-active={caps.has(cap)} title={CAPABILITY_HINTS[cap]}>
          <input type="checkbox" checked={caps.has(cap)} on:change={() => toggle(cap)} />
          {CAPABILITY_LABELS[cap]}
        </label>
      {/each}
    </fieldset>
    <label>
      Ends (your time zone)
      <input class="input" type="datetime-local" bind:value={endsAt} max={maxInput} required />
    </label>
    <p class="hint">At most {maxHours} hours from now. It gives nothing more once it ends.</p>
    <label>
      Reason
      <textarea class="input" rows="2" maxlength={MAX_REASON} bind:value={reason} required></textarea>
    </label>
    <p class="hint">An incident or ticket number, for example. Recorded in the audit log and shown to the user.</p>
    {#if error}
      <p class="error" role="alert">{error}</p>
    {/if}
  </form>
  <svelte:fragment slot="footer">
    <button class="btn btn-ghost" type="button" on:click={() => dispatch('close')}>Cancel</button>
    <button class="btn btn-primary" type="submit" form="temporary-access-form" disabled={saving}>
      {saving ? 'Granting…' : 'Grant'}
    </button>
  </svelte:fragment>
</Modal>

<style>
  .form {
    display: flex;
    flex-direction: column;
    gap: 0.7rem;
  }
  label {
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
    font-size: 0.85rem;
    color: var(--text-muted);
  }
  label.inline {
    flex-direction: row;
    align-items: center;
    gap: 0.4rem;
    color: var(--text);
  }
  .row {
    display: flex;
    gap: 0.8rem;
    flex-wrap: wrap;
    align-items: flex-end;
  }
  .grow {
    flex: 1 1 14rem;
  }
  fieldset {
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    padding: 0.6rem 0.8rem;
    margin: 0;
  }
  legend {
    font-size: 0.8rem;
    color: var(--text-muted);
    padding: 0 0.3rem;
  }
  .caps {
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
  textarea {
    font-family: inherit;
    resize: vertical;
  }
  .hint {
    font-size: 0.78rem;
    color: var(--text-faint);
    margin: 0;
  }
  .error {
    color: var(--danger);
    margin: 0;
    font-size: 0.85rem;
  }
</style>
