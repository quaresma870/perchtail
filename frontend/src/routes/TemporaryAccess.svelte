<script lang="ts">
  // Settings -> Temporary access (#247): the temporary access that hasn't
  // ended, within the reader's purview, soonest to end first, with Revoke;
  // and Grant temporary access while the feature is on. Needs manage_users.
  import { onMount } from 'svelte'
  import { api, ApiError } from '../lib/api'
  import { currentUser } from '../lib/auth'
  import SettingsLayout from '../lib/components/SettingsLayout.svelte'
  import SettingsHelpButton from '../lib/components/SettingsHelpButton.svelte'
  import TemporaryAccessDialog from '../lib/components/TemporaryAccessDialog.svelte'
  import { CAPABILITY_HINTS, CAPABILITY_LABELS, SCOPE_TYPE_LABELS } from '../lib/capabilities'
  import { confirmAction } from '../lib/confirm'
  import { formatUtc } from '../lib/grants'
  import { canManageSystemSettings } from '../lib/settings-nav'
  import type { SystemSettings, TemporaryAccess } from '../lib/types'

  let grants: TemporaryAccess[] = []
  let enabled = false
  let maxHours = 168
  let loading = true
  let error = ''
  let status = ''
  let granting = false

  // A link to Sign-in security for whoever may open it.
  $: canTurnOn = canManageSystemSettings($currentUser)

  async function load() {
    error = ''
    try {
      const [list, settings] = await Promise.all([
        api.get<TemporaryAccess[]>('/temporary-access'),
        api.get<SystemSettings>('/system-settings'),
      ])
      grants = list
      enabled = settings.temporary_access_enabled
      maxHours = settings.temporary_access_max_hours
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to load temporary access'
    } finally {
      loading = false
    }
  }

  const holderText = (grant: TemporaryAccess) =>
    grant.group_id !== null
      ? `Group ${grant.holder_name ?? `#${grant.group_id}`}`
      : (grant.holder_name ?? `User #${grant.user_id}`)
  const scopeText = (grant: TemporaryAccess) =>
    `${SCOPE_TYPE_LABELS[grant.scope_type]} ${grant.scope_name ?? `#${grant.scope_id}`}`

  async function revoke(grant: TemporaryAccess) {
    const ok = await confirmAction({
      title: 'Revoke temporary access',
      message: `End the temporary access of ${holderText(grant)} to ${scopeText(grant)} now?`,
      confirmLabel: 'Revoke',
      danger: true,
    })
    if (!ok) return
    error = ''
    status = ''
    try {
      await api.delete(`/temporary-access/${grant.id}`)
      status = 'Temporary access revoked.'
      await load()
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to revoke temporary access'
    }
  }

  async function created() {
    granting = false
    status = 'Temporary access given.'
    await load()
  }

  onMount(load)
</script>

<SettingsLayout>
  <div class="page">
    <div class="header">
      <div class="settings-title"><h1>Temporary access</h1><SettingsHelpButton /></div>
      {#if !loading && enabled}
        <button class="btn btn-primary" on:click={() => (granting = true)}>+ Grant temporary access</button>
      {/if}
    </div>
    <p class="hint intro">
      Access to a customer, folder or source for a user or a group, until a set time, with a reason.
      It adds to what they hold and gives nothing more once it ends. Times are in your time zone.
    </p>

    {#if loading}
      <p class="hint">Loading…</p>
    {:else}
      {#if !enabled}
        <p class="notice" role="status">
          Giving temporary access is turned off. A super admin turns it on under
          {#if canTurnOn}<a href="#/settings/sign-in-security">Settings → Sign-in security</a>{:else}Settings →
            Sign-in security{/if}. The temporary access below keeps working until it ends, and can be revoked.
        </p>
      {/if}
      {#if error}
        <p class="error" role="alert">{error}</p>
      {/if}
      {#if status}
        <p class="hint" role="status">{status}</p>
      {/if}
      <div class="card">
        <table>
          <thead>
            <tr>
              <th>Given to</th>
              <th>Scope</th>
              <th>Capabilities</th>
              <th>Ends</th>
              <th>Reason</th>
              <th>Given by</th>
              <th><span class="visually-hidden">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {#each grants as grant (grant.id)}
              <tr>
                <td class="strong">{holderText(grant)}</td>
                <td>{scopeText(grant)}</td>
                <td class="caps">
                  {#each grant.capabilities as cap}
                    <span class="badge badge-accent" title={CAPABILITY_HINTS[cap]}>{CAPABILITY_LABELS[cap]}</span>
                  {/each}
                </td>
                <td class="nowrap">{formatUtc(grant.expires_at)}</td>
                <td class="reason">{grant.reason}</td>
                <td class="muted">{grant.created_by_name ?? '—'}</td>
                <td>
                  <button class="btn btn-danger btn-sm" on:click={() => revoke(grant)}>Revoke</button>
                </td>
              </tr>
            {/each}
            {#if grants.length === 0}
              <tr><td colspan="7" class="empty">No temporary access is running.</td></tr>
            {/if}
          </tbody>
        </table>
      </div>
    {/if}
  </div>
</SettingsLayout>

{#if granting}
  <TemporaryAccessDialog {maxHours} on:close={() => (granting = false)} on:created={created} />
{/if}

<style>
  .page {
    padding: 1.75rem 2rem;
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }
  .header {
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  h1 {
    font-size: 1.4rem;
    margin: 0;
    color: var(--text);
  }
  .intro {
    margin: 0;
    max-width: 52rem;
  }
  .notice {
    margin: 0;
    padding: 0.6rem 0.9rem;
    border-radius: var(--radius-sm);
    background: var(--warning-soft);
    color: var(--text);
    font-size: 0.86rem;
  }
  .notice a {
    color: var(--accent-hover);
  }
  table {
    width: 100%;
    border-collapse: collapse;
  }
  th,
  td {
    text-align: left;
    padding: 0.65rem 0.9rem;
    font-size: 0.86rem;
    vertical-align: top;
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
  .strong {
    color: var(--text);
    font-weight: 600;
  }
  .caps {
    display: flex;
    flex-wrap: wrap;
    gap: 0.3rem;
  }
  .badge-accent {
    background: var(--accent-soft);
    color: var(--accent-hover);
  }
  .nowrap {
    white-space: nowrap;
  }
  .reason {
    max-width: 22rem;
    overflow-wrap: anywhere;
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
    margin: 0;
  }
  .hint {
    color: var(--text-faint);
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
