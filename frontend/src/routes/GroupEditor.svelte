<script lang="ts">
  // A group (#246): name, description and identity provider group, saved
  // with one button; then its members and its grants, each change saved at
  // once. Name, description and grants need manage_roles (whoever opens this
  // page); the identity provider group also manage_sso; members manage_users.
  import { createEventDispatcher, onMount, tick } from 'svelte'
  import { push } from 'svelte-spa-router'
  import { api, ApiError } from '../lib/api'
  import { currentUser } from '../lib/auth'
  import GrantsEditor from '../lib/components/GrantsEditor.svelte'
  import SearchPicker from '../lib/components/SearchPicker.svelte'
  import { confirmAction } from '../lib/confirm'
  import type { AppUser, GroupMember, UserGroup } from '../lib/types'

  export let params: { id?: string } = {}
  const dispatch = createEventDispatcher<{ saved: { id: number }; cancel: void }>()

  const isNew = !params.id
  const groupId = params.id ? Number(params.id) : null

  let name = ''
  let description = ''
  let idpGroup = ''
  // As saved: Remove members added by SSO is offered once it is cleared.
  let savedIdpGroup: string | null = null
  let loading = !isNew
  let saving = false
  let error = ''

  let members: GroupMember[] = []
  let users: AppUser[] = []
  let newMemberId: number | null = null
  let membersError = ''
  let membersStatus = ''

  let grantsEditor: GrantsEditor | null = null

  const holds = (cap: 'manage_sso' | 'manage_users') =>
    !!$currentUser && ($currentUser.is_super_admin || $currentUser.global_capabilities.includes(cap))
  $: canSetIdpGroup = holds('manage_sso')
  $: canManageMembers = holds('manage_users')
  $: ssoMembers = members.filter((m) => m.source === 'idp')
  $: candidates = users
    .filter((u) => u.active && !members.some((m) => m.id === u.id))
    .map((u) => ({ id: u.id, label: u.username, detail: u.display_name }))

  async function loadGroup() {
    if (groupId === null) return
    const group = await api.get<UserGroup>(`/groups/${groupId}`)
    name = group.name
    description = group.description ?? ''
    idpGroup = group.idp_group ?? ''
    savedIdpGroup = group.idp_group
  }

  async function loadMembers() {
    if (groupId === null) return
    members = await api.get<GroupMember[]>(`/groups/${groupId}/members`)
  }

  onMount(async () => {
    savedState = formState()
    try {
      await Promise.all([loadGroup(), loadMembers()])
      // The users to add, for whoever manages members.
      if (!isNew && canManageMembers) users = await api.get<AppUser[]>('/users').catch(() => [])
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to load group'
    } finally {
      loading = false
      await tick()
      savedState = formState()
    }
  })

  let savedState = ''
  function formState(): string {
    return JSON.stringify([name, description, idpGroup])
  }
  export function isDirty(): boolean {
    return (
      !loading &&
      (formState() !== savedState || newMemberId !== null || (grantsEditor?.isDirty() ?? false))
    )
  }

  async function handleSubmit() {
    error = ''
    saving = true
    try {
      const payload: Record<string, unknown> = { name, description }
      // Sent only by whoever may change it: the server refuses it otherwise.
      if (canSetIdpGroup) payload.idp_group = idpGroup
      if (isNew) {
        const created = await api.post<UserGroup>('/groups', payload)
        savedState = formState()
        // On to the new group, to add its members and grants.
        push(`/settings/groups/${created.id}`)
      } else {
        await api.patch(`/groups/${groupId}`, payload)
        await loadGroup()
        savedState = formState()
        if (groupId !== null) dispatch('saved', { id: groupId })
      }
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to save group'
    } finally {
      saving = false
    }
  }

  async function addMember() {
    if (groupId === null || newMemberId === null) return
    membersError = ''
    membersStatus = ''
    try {
      await api.put(`/groups/${groupId}/members/${newMemberId}`, {})
      newMemberId = null
      await loadMembers()
    } catch (err) {
      membersError = err instanceof ApiError ? err.detail : 'Failed to add the member'
    }
  }

  async function removeMember(member: GroupMember) {
    if (groupId === null) return
    membersError = ''
    membersStatus = ''
    try {
      await api.delete(`/groups/${groupId}/members/${member.id}`)
      await loadMembers()
    } catch (err) {
      membersError = err instanceof ApiError ? err.detail : 'Failed to remove the member'
    }
  }

  async function removeSsoMembers() {
    if (groupId === null) return
    const ok = await confirmAction({
      title: 'Remove members added by SSO',
      message: `Remove the ${ssoMembers.length === 1 ? 'member' : `${ssoMembers.length} members`} SSO sign-ins added to "${name}"? They lose what the group gives at once. Members added by hand stay.`,
      confirmLabel: 'Remove',
      danger: true,
    })
    if (!ok) return
    membersError = ''
    membersStatus = ''
    try {
      const { removed } = await api.post<{ removed: number }>(`/groups/${groupId}/remove-sso-members`)
      membersStatus = removed === 1 ? '1 member removed.' : `${removed} members removed.`
      await loadMembers()
    } catch (err) {
      membersError = err instanceof ApiError ? err.detail : 'Failed to remove the members added by SSO'
    }
  }
</script>

<div class="editor">
  {#if loading}
    <p class="hint">Loading…</p>
  {:else}
    {#if error}
      <p class="error" role="alert">{error}</p>
    {/if}

    <form class="card form" on:submit|preventDefault={handleSubmit}>
      <label>
        Name
        <input class="input" bind:value={name} maxlength="200" required />
      </label>
      <label>
        Description (optional)
        <input class="input" bind:value={description} maxlength="1000" />
      </label>
      {#if canSetIdpGroup}
        <label>
          Identity provider group (optional)
          <input class="input" bind:value={idpGroup} maxlength="1000" autocomplete="off" />
        </label>
        <p class="hint">
          Exactly as the SSO group claim sends it. Each SSO sign-in then adds the user to this group
          when the claim names it, and removes a membership it added when it no longer does. Leave it
          empty for a group filled by hand only.
        </p>
      {/if}
      <div class="save-row">
        <button class="btn btn-primary" type="submit" disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
        <button class="btn btn-ghost" type="button" on:click={() => dispatch('cancel')}>Cancel</button>
      </div>
    </form>

    {#if !isNew && groupId !== null}
      <section class="card members">
        <h2>Members</h2>
        {#if membersError}
          <p class="error" role="alert">{membersError}</p>
        {/if}
        {#if membersStatus}
          <p class="hint" role="status">{membersStatus}</p>
        {/if}
        <table>
          <thead>
            <tr>
              <th>User</th>
              <th>Added</th>
              <th><span class="visually-hidden">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {#each members as member (member.id)}
              <tr>
                <td>
                  <span class="member-name">{member.username}</span>
                  {#if member.display_name}<span class="sub">{member.display_name}</span>{/if}
                  {#if !member.active}<span class="badge badge-muted">inactive</span>{/if}
                </td>
                <td>
                  {#if member.source === 'idp'}
                    <span class="badge badge-accent">By SSO</span>
                  {:else}
                    <span class="badge badge-muted">By hand</span>
                  {/if}
                </td>
                <td>
                  {#if canManageMembers && member.source === 'manual'}
                    <button class="btn btn-danger btn-sm" on:click={() => removeMember(member)}
                      >Remove</button
                    >
                  {/if}
                </td>
              </tr>
            {/each}
            {#if members.length === 0}
              <tr><td colspan="3" class="empty">No members yet.</td></tr>
            {/if}
          </tbody>
        </table>
        {#if ssoMembers.length > 0}
          <p class="hint">
            A member added by SSO can't be removed by hand: their next sign-in would add them back.
            Remove them from the group at the identity provider, or clear this group's identity
            provider group and then remove them all at once.
          </p>
        {/if}
        {#if canManageMembers && ssoMembers.length > 0 && !savedIdpGroup}
          <button class="btn btn-ghost remove-sso" type="button" on:click={removeSsoMembers}>
            Remove members added by SSO
          </button>
        {/if}
        {#if canManageMembers}
          <form class="add-member" on:submit|preventDefault={addMember}>
            <SearchPicker label="User to add" items={candidates} bind:value={newMemberId} />
            <button class="btn btn-primary" type="submit" disabled={newMemberId === null}>Add member</button>
          </form>
        {/if}
      </section>

      <GrantsEditor
        bind:this={grantsEditor}
        grantsPath={`/groups/${groupId}/grants`}
        includeSystemSources={false}
        hint="Within the group, the most specific scope wins, as for a role. What the group gives is added to what each member's role and other groups give; it never takes anything away."
        emptyText="No grants yet — this group gives nothing."
      />
    {/if}
  {/if}
</div>

<style>
  .editor {
    display: flex;
    flex-direction: column;
    gap: 1.25rem;
  }
  .form {
    display: flex;
    flex-direction: column;
    gap: 0.9rem;
    padding: 1.5rem;
  }
  label {
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
    font-size: 0.85rem;
    color: var(--text-muted);
  }
  .save-row {
    display: flex;
    gap: 0.5rem;
  }
  .members {
    padding: 1.5rem;
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
  }
  h2 {
    font-size: 1rem;
    margin: 0;
    color: var(--text);
  }
  table {
    width: 100%;
    border-collapse: collapse;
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
  .member-name {
    color: var(--text);
    font-weight: 500;
    margin-right: 0.4rem;
  }
  .sub {
    color: var(--text-faint);
    margin-right: 0.4rem;
  }
  .badge-accent {
    background: var(--accent-soft);
    color: var(--accent-hover);
  }
  .badge-muted {
    background: var(--muted-badge-bg);
    color: var(--muted-badge-text);
  }
  .add-member {
    display: flex;
    gap: 0.6rem;
    align-items: flex-start;
    flex-wrap: wrap;
  }
  .add-member > button {
    margin-top: 1.55rem;
  }
  .remove-sso {
    align-self: flex-start;
  }
  .empty {
    text-align: center;
    color: var(--text-faint);
    padding: 1rem 0;
  }
  .hint {
    font-size: 0.78rem;
    color: var(--text-faint);
    margin: 0;
  }
  .error {
    color: var(--danger);
    margin: 0;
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
