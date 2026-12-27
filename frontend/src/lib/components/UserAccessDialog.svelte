<script lang="ts">
  // A user's access, from Settings -> Users: their role, their
  // groups, their own grants, their temporary access, and "Why can this user
  // see…?" for one source. Every change is saved at once; the server checks
  // each one against the admin's own authority.
  import { createEventDispatcher, onMount } from 'svelte'
  import { api, ApiError } from '../api'
  import { viaText } from '../access-report'
  import { OUTSIDE_AUTHORITY_ROLE } from '../sso-mappings'
  import { currentUser } from '../auth'
  import { CAPABILITY_HINTS, CAPABILITY_LABELS, SCOPE_TYPE_LABELS } from '../capabilities'
  import { confirmAction } from '../confirm'
  import { formatUtc } from '../grants'
  import type {
    AppUser,
    Source,
    SourceAccessExplanation,
    SystemSettings,
    TemporaryAccess,
    UserGroup,
  } from '../types'
  import GrantsEditor from './GrantsEditor.svelte'
  import Modal from './Modal.svelte'
  import SearchPicker from './SearchPicker.svelte'
  import TemporaryAccessDialog from './TemporaryAccessDialog.svelte'

  export let user: AppUser
  /** The role's name, or null when it is beyond the admin's authority. */
  export let roleName: string | null

  const dispatch = createEventDispatcher<{ close: void }>()

  let groups: UserGroup[] = []
  let allGroups: UserGroup[] = []
  let newGroupId: number | null = null
  let groupsError = ''

  let temporary: TemporaryAccess[] = []
  let temporaryError = ''
  let temporaryEnabled = false
  let maxHours = 168
  let granting = false

  let sources: Source[] = []
  let explainSourceId: number | null = null
  let explanation: SourceAccessExplanation | null = null
  let explainError = ''
  let explaining = false

  let loading = true
  let error = ''

  // Changing one's own groups, grants or temporary access would change one's
  // own access: the server refuses it short of a super admin.
  $: own = !!$currentUser && $currentUser.id === user.id && !$currentUser.is_super_admin
  $: groupIds = new Set(groups.map((g) => g.id))
  $: addableGroups = allGroups.filter((g) => !groupIds.has(g.id))

  async function loadGroups() {
    groups = await api.get<UserGroup[]>(`/users/${user.id}/groups`)
  }

  async function loadTemporary() {
    const all = await api.get<TemporaryAccess[]>('/temporary-access')
    // Given to the user, or to one of their groups (read from `groups`, as
    // `groupIds` only follows it at the next update).
    const inGroups = new Set(groups.map((g) => g.id))
    temporary = all.filter(
      (grant) => grant.user_id === user.id || (grant.group_id !== null && inGroups.has(grant.group_id)),
    )
  }

  onMount(async () => {
    try {
      await loadGroups()
      const [listed, settings, reached] = await Promise.all([
        api.get<UserGroup[]>('/groups').catch(() => [] as UserGroup[]),
        api.get<SystemSettings>('/system-settings'),
        api.get<Source[]>('/sources').catch(() => [] as Source[]),
        loadTemporary(),
      ])
      allGroups = listed
      temporaryEnabled = settings.temporary_access_enabled
      maxHours = settings.temporary_access_max_hours
      sources = reached
    } catch (err) {
      error = err instanceof ApiError ? err.detail : "Failed to load the user's access"
    } finally {
      loading = false
    }
  })

  async function addToGroup() {
    if (newGroupId === null) return
    groupsError = ''
    try {
      await api.put(`/groups/${newGroupId}/members/${user.id}`, {})
      newGroupId = null
      await loadGroups()
      await loadTemporary()
    } catch (err) {
      groupsError = err instanceof ApiError ? err.detail : 'Failed to add to the group'
    }
  }

  async function removeFromGroup(group: UserGroup) {
    groupsError = ''
    try {
      await api.delete(`/groups/${group.id}/members/${user.id}`)
      await loadGroups()
      await loadTemporary()
    } catch (err) {
      groupsError = err instanceof ApiError ? err.detail : 'Failed to remove from the group'
    }
  }

  const holderText = (grant: TemporaryAccess) =>
    grant.group_id !== null ? `Group ${grant.holder_name ?? `#${grant.group_id}`}` : 'This user'
  const scopeText = (grant: TemporaryAccess) =>
    `${SCOPE_TYPE_LABELS[grant.scope_type]} ${grant.scope_name ?? `#${grant.scope_id}`}`

  async function revoke(grant: TemporaryAccess) {
    const ok = await confirmAction({
      title: 'Revoke temporary access',
      message: `End this temporary access to ${scopeText(grant)} now?`,
      confirmLabel: 'Revoke',
      danger: true,
    })
    if (!ok) return
    temporaryError = ''
    try {
      await api.delete(`/temporary-access/${grant.id}`)
      await loadTemporary()
    } catch (err) {
      temporaryError = err instanceof ApiError ? err.detail : 'Failed to revoke temporary access'
    }
  }

  async function created() {
    granting = false
    temporaryError = ''
    await loadTemporary().catch(() => {})
  }

  async function explain() {
    if (explainSourceId === null) return
    explaining = true
    explainError = ''
    explanation = null
    try {
      explanation = await api.get<SourceAccessExplanation>(
        `/users/${user.id}/access/sources/${explainSourceId}`,
      )
    } catch (err) {
      explainError = err instanceof ApiError ? err.detail : 'Failed to explain the access'
    } finally {
      explaining = false
    }
  }
</script>

<Modal title="Access of {user.username}" wide on:close={() => dispatch('close')}>
  {#if loading}
    <p class="hint">Loading…</p>
  {:else if error}
    <!-- Only the server's answer: sections drawn from what was never read
         would say the user holds nothing. -->
    <p class="error" role="alert">{error}</p>
  {:else}
    {#if own}
      <p class="hint">This is your own account: only a super admin changes your groups, grants and temporary access.</p>
    {/if}

    <section>
      <h3>Role</h3>
      <p class="value">{roleName ?? OUTSIDE_AUTHORITY_ROLE}</p>
      <p class="hint">Global capabilities come from the role alone. The role is changed on the Users list.</p>
    </section>

    <section>
      <h3>Groups</h3>
      {#if groupsError}
        <p class="error" role="alert">{groupsError}</p>
      {/if}
      {#if groups.length === 0}
        <p class="hint">In no group.</p>
      {:else}
        <ul class="plain">
          {#each groups as group (group.id)}
            <li>
              <span class="value">{group.name}</span>
              {#if group.idp_group}<span class="badge badge-muted">IdP: {group.idp_group}</span>{/if}
              {#if !own}
                <button
                  class="btn btn-ghost btn-sm"
                  aria-label="Remove {user.username} from {group.name}"
                  on:click={() => removeFromGroup(group)}>Remove</button
                >
              {/if}
            </li>
          {/each}
        </ul>
      {/if}
      {#if !own && addableGroups.length > 0}
        <form class="inline-form picker-form" on:submit|preventDefault={addToGroup}>
          <SearchPicker
            label="Group to add {user.username} to"
            items={addableGroups.map((g) => ({ id: g.id, label: g.name }))}
            bind:value={newGroupId}
          />
          <button class="btn btn-primary btn-sm" type="submit" disabled={newGroupId === null}>Add to group</button>
        </form>
      {/if}
    </section>

    <GrantsEditor
      grantsPath={`/users/${user.id}/grants`}
      title="Own grants"
      readonly={own}
      includeSystemSources={false}
      hint="Grants given to this user alone, added to what their role and groups give."
      emptyText="No grants of their own."
    />

    <section>
      <div class="section-head">
        <h3>Temporary access</h3>
        {#if temporaryEnabled && !own && user.active}
          <button class="btn btn-ghost btn-sm" on:click={() => (granting = true)}>+ Grant temporary access</button>
        {/if}
      </div>
      {#if temporaryError}
        <p class="error" role="alert">{temporaryError}</p>
      {/if}
      {#if temporary.length === 0}
        <p class="hint">No temporary access.</p>
      {:else}
        <table>
          <thead>
            <tr>
              <th>Given to</th>
              <th>Scope</th>
              <th>Capabilities</th>
              <th>Ends</th>
              <th>Reason</th>
              <th><span class="visually-hidden">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {#each temporary as grant (grant.id)}
              <tr>
                <td>{holderText(grant)}</td>
                <td>{scopeText(grant)}</td>
                <td class="caps">
                  {#each grant.capabilities as cap}
                    <span class="badge badge-accent" title={CAPABILITY_HINTS[cap]}>{CAPABILITY_LABELS[cap]}</span>
                  {/each}
                </td>
                <td class="nowrap">{formatUtc(grant.expires_at)}</td>
                <td class="reason">{grant.reason}</td>
                <td>
                  {#if !own}
                    <button class="btn btn-danger btn-sm" on:click={() => revoke(grant)}>Revoke</button>
                  {/if}
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      {/if}
      {#if !temporaryEnabled}
        <p class="hint">Giving temporary access is turned off (Settings → Sign-in security).</p>
      {/if}
    </section>

    <section>
      <h3>Why can this user see…?</h3>
      <form class="inline-form" on:submit|preventDefault={explain}>
        <select class="input" aria-label="Source to explain" bind:value={explainSourceId}>
          <option value={null}>— pick a source —</option>
          {#each sources as source (source.id)}
            <option value={source.id}>{source.name}</option>
          {/each}
        </select>
        <button class="btn btn-ghost btn-sm" type="submit" disabled={explainSourceId === null || explaining}>
          {explaining ? 'Explaining…' : 'Explain'}
        </button>
      </form>
      {#if explainError}
        <p class="error" role="alert">{explainError}</p>
      {/if}
      {#if explanation}
        <div class="explanation" data-testid="access-explanation">
          {#if explanation.capabilities.length === 0}
            <p class="value">{user.username} holds nothing on {explanation.source.source_name}.</p>
          {:else}
            <p class="value">On {explanation.source.source_name}:</p>
            <ul class="plain">
              {#each explanation.capabilities as row (row.capability)}
                <li>
                  <span class="badge badge-accent" title={CAPABILITY_HINTS[row.capability]}
                    >{CAPABILITY_LABELS[row.capability]}</span
                  >
                  <span class="via">{row.via.map((via) => viaText(via, formatUtc)).join('; ')}</span>
                </li>
              {/each}
            </ul>
          {/if}
        </div>
      {/if}
    </section>
  {/if}
  <svelte:fragment slot="footer">
    <button class="btn btn-primary" type="button" on:click={() => dispatch('close')}>Done</button>
  </svelte:fragment>
</Modal>

{#if granting}
  <TemporaryAccessDialog
    {maxHours}
    fixedUser={{ id: user.id, username: user.username }}
    on:close={() => (granting = false)}
    on:created={created}
  />
{/if}

<style>
  section {
    display: flex;
    flex-direction: column;
    gap: 0.45rem;
  }
  h3 {
    font-size: 0.92rem;
    margin: 0.3rem 0 0;
    color: var(--text);
  }
  .section-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1rem;
  }
  .value {
    color: var(--text);
    font-size: 0.88rem;
    margin: 0;
  }
  ul.plain {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
  }
  ul.plain li {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    flex-wrap: wrap;
    font-size: 0.86rem;
  }
  .inline-form {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    flex-wrap: wrap;
  }
  .inline-form select {
    flex: 0 1 260px;
  }
  .inline-form.picker-form {
    align-items: flex-start;
  }
  .inline-form.picker-form > button {
    margin-top: 1.55rem;
  }
  table {
    width: 100%;
    border-collapse: collapse;
  }
  th,
  td {
    text-align: left;
    padding: 0.4rem 0.5rem;
    font-size: 0.82rem;
    border-bottom: 1px solid var(--border-soft);
    vertical-align: top;
  }
  th {
    color: var(--text-faint);
    font-size: 0.68rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    font-weight: 600;
  }
  .caps {
    display: flex;
    flex-wrap: wrap;
    gap: 0.25rem;
  }
  .nowrap {
    white-space: nowrap;
  }
  .reason {
    overflow-wrap: anywhere;
  }
  .badge-accent {
    background: var(--accent-soft);
    color: var(--accent-hover);
  }
  .badge-muted {
    background: var(--muted-badge-bg);
    color: var(--muted-badge-text);
  }
  .via {
    color: var(--text-muted);
  }
  .explanation {
    display: flex;
    flex-direction: column;
    gap: 0.4rem;
  }
  .hint {
    font-size: 0.8rem;
    color: var(--text-faint);
    margin: 0;
  }
  .error {
    color: var(--danger);
    margin: 0;
    font-size: 0.85rem;
  }
  .visually-hidden {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
    white-space: nowrap;
  }
</style>
