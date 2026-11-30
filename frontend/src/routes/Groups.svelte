<script lang="ts">
  // Settings -> Groups (#246): user groups, with their members and grants.
  // Groups and their grants need manage_roles; a delegated admin only gets
  // the groups within their own access.
  import { onMount } from 'svelte'
  import { push } from 'svelte-spa-router'
  import { api, ApiError } from '../lib/api'
  import SettingsLayout from '../lib/components/SettingsLayout.svelte'
  import SettingsHelpButton from '../lib/components/SettingsHelpButton.svelte'
  import { confirmAction } from '../lib/confirm'
  import type { UserGroup } from '../lib/types'

  let groups: UserGroup[] = []
  let loading = true
  let error = ''

  async function load() {
    loading = true
    error = ''
    try {
      groups = await api.get<UserGroup[]>('/groups')
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to load groups'
    } finally {
      loading = false
    }
  }

  async function duplicate(group: UserGroup) {
    try {
      const copy = await api.post<UserGroup>(`/groups/${group.id}/duplicate`, {})
      push(`/settings/groups/${copy.id}`)
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to duplicate group'
    }
  }

  async function remove(group: UserGroup) {
    const ok = await confirmAction({
      title: 'Delete group',
      message: `Delete the group "${group.name}"? Its members lose what it gives, and its temporary access ends. This can't be undone.`,
      confirmLabel: 'Delete',
      danger: true,
    })
    if (!ok) return
    try {
      await api.delete(`/groups/${group.id}`)
      await load()
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to delete group'
    }
  }

  const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

  onMount(load)
</script>

<SettingsLayout>
  <div class="page">
    <div class="header">
      <div class="settings-title"><h1>Groups</h1><SettingsHelpButton /></div>
      <button class="btn btn-primary" on:click={() => push('/settings/groups/new')}>+ New group</button>
    </div>
    <p class="hint intro">
      A user holds everything their role, their groups and their own grants give. A group only adds
      access on customers, folders and sources; global capabilities stay on the role.
    </p>

    {#if loading}
      <p class="hint">Loading…</p>
    {:else if error}
      <p class="error">{error}</p>
    {:else}
      <div class="card">
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Members</th>
              <th>Grants</th>
              <th><span class="visually-hidden">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {#each groups as group (group.id)}
              <tr>
                <td>
                  <span class="group-name">{group.name}</span>
                  {#if group.idp_group}
                    <span class="badge badge-muted" title="Filled by SSO sign-ins from this identity provider group"
                      >IdP: {group.idp_group}</span
                    >
                  {/if}
                  {#if group.description}
                    <div class="sub">{group.description}</div>
                  {/if}
                </td>
                <td class="muted">{count(group.member_count, 'member', 'members')}</td>
                <td class="muted">{count(group.grant_count, 'grant', 'grants')}</td>
                <td>
                  <div class="row-actions">
                    <button class="btn btn-ghost btn-sm" on:click={() => push(`/settings/groups/${group.id}`)}
                      >Edit</button
                    >
                    <button class="btn btn-ghost btn-sm" on:click={() => duplicate(group)}>Duplicate</button>
                    <button class="btn btn-danger btn-sm" on:click={() => remove(group)}>Delete</button>
                  </div>
                </td>
              </tr>
            {/each}
            {#if groups.length === 0}
              <tr>
                <td colspan="4" class="empty">No groups yet.</td>
              </tr>
            {/if}
          </tbody>
        </table>
      </div>
    {/if}
  </div>
</SettingsLayout>

<style>
  .page {
    padding: 1.75rem 2rem;
  }
  .header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 0.75rem;
  }
  h1 {
    font-size: 1.4rem;
    margin: 0;
    color: var(--text);
  }
  .intro {
    margin: 0 0 1.25rem;
    max-width: 52rem;
  }
  table {
    width: 100%;
    border-collapse: collapse;
  }
  th,
  td {
    text-align: left;
    padding: 0.75rem 1rem;
    font-size: 0.88rem;
  }
  th {
    color: var(--text-faint);
    font-weight: 600;
    font-size: 0.72rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    border-bottom: 1px solid var(--border);
  }
  tbody tr {
    border-bottom: 1px solid var(--border-soft);
  }
  tbody tr:last-child {
    border-bottom: none;
  }
  tbody tr:hover {
    background: var(--bg-hover);
  }
  .group-name {
    font-weight: 600;
    color: var(--text);
    margin-right: 0.4rem;
  }
  .sub {
    font-size: 0.78rem;
    color: var(--text-faint);
    margin-top: 0.15rem;
  }
  .badge-muted {
    background: var(--muted-badge-bg);
    color: var(--muted-badge-text);
  }
  .muted {
    color: var(--text-muted);
  }
  .empty {
    text-align: center;
    color: var(--text-muted);
  }
  .error {
    color: var(--danger);
  }
  .hint {
    color: var(--text-faint);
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
