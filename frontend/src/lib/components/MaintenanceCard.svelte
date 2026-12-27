<script lang="ts">
  // Settings -> Backups and updates -> Maintenance, for super admins, and on
  // the maintenance page for the session that turned it on in Settings: the
  // state, turning it on or off, and a backup while it is on. Each change
  // asks for the password and the authentication code again. With
  // `onlyIfAllowed` (the maintenance page), the card stays hidden when the
  // server refuses this session.
  import { createEventDispatcher, onMount } from 'svelte'
  import { api, ApiError } from '../api'
  import { maintenanceActive } from '../maintenance'

  export let onlyIfAllowed = false

  interface MaintenanceAdmin {
    active: boolean
    via: 'settings' | 'cli' | 'upgrade' | null
    since: string | null
    upgrade_in_progress: boolean
  }

  const dispatch = createEventDispatcher<{ ended: void }>()

  let status: MaintenanceAdmin | null = null
  let error = ''
  let asking: 'on' | 'off' | 'backup' | null = null
  let password = ''
  let code = ''
  let working = false
  let backupFile = ''
  let refused = false

  const OFF_ON_THE_SERVER = 'python -m app.maintenance off'

  const VIA_LABELS: Record<string, string> = {
    settings: 'turned on in Settings',
    cli: 'turned on with python -m app.maintenance',
    upgrade: 'an upgrade is in progress',
  }

  async function load() {
    try {
      status = await api.get<MaintenanceAdmin>('/system/maintenance/admin')
    } catch (err) {
      if (onlyIfAllowed) {
        refused = true
        return
      }
      error = err instanceof ApiError ? err.detail : 'Failed to load the maintenance mode'
    }
  }

  function ask(what: 'on' | 'off' | 'backup') {
    asking = what
    password = ''
    code = ''
    error = ''
  }

  function cancel() {
    asking = null
    password = ''
    code = ''
  }

  async function confirm() {
    if (!asking) return
    working = true
    error = ''
    try {
      if (asking === 'backup') {
        const made = await api.post<{ file: string }>('/system/maintenance/backup', { password, code })
        backupFile = made.file
      } else {
        status = await api.put<MaintenanceAdmin>('/system/maintenance', {
          active: asking === 'on',
          password,
          code,
        })
        if (status.active) {
          maintenanceActive.set(true)
        } else {
          dispatch('ended')
        }
      }
      cancel()
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'The change failed'
    } finally {
      working = false
    }
  }

  onMount(load)

  $: manual = !!status?.active && status.via !== 'upgrade' && !status.upgrade_in_progress
  const formatDate = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : 'unknown')
</script>

{#if !refused}
<section class="card maintenance-card" aria-labelledby="maintenance-title">
  <div class="setting-row column">
    <div>
      <h2 class="setting-name" id="maintenance-title">Maintenance mode</h2>
      <p class="hint">
        While it is on, every signed-in user is sent to a maintenance page within 10 seconds,
        scheduled jobs pause, and nobody can sign in. Only the session that turned it on here keeps
        working, to back up and turn it off. Turn it on before an upgrade by hand, and off once the
        new version answers.
      </p>
    </div>

    {#if status}
      <p class="state" data-testid="maintenance-state">
        {#if status.active}
          <strong>On</strong> — {VIA_LABELS[status.via ?? ''] ?? 'on'}{#if status.since}, since
            {formatDate(status.since)}{/if}.
        {:else if status.upgrade_in_progress}
          <strong>Off</strong>, but an upgrade is in progress.
        {:else}
          <strong>Off.</strong>
        {/if}
      </p>
      {#if manual && status.via === 'settings'}
        <p class="hint" data-testid="maintenance-session-warning">
          If this session ends, turn maintenance off on the server with <code>{OFF_ON_THE_SERVER}</code>.
        </p>
      {/if}
    {/if}

    {#if backupFile}
      <p class="hint ok" role="status">Backup written: <code>{backupFile}</code></p>
    {/if}
    {#if error}
      <p class="error" role="alert">{error}</p>
    {/if}

    {#if status && asking}
      <form class="reconfirm" on:submit|preventDefault={confirm}>
        <p class="hint">
          {#if asking === 'on'}
            Turn maintenance mode on: signed-in users lose what they were doing. If this session ends,
            turn maintenance off on the server with <code>{OFF_ON_THE_SERVER}</code>.
          {:else if asking === 'off'}
            Turn maintenance mode off.
          {:else}
            Make an encrypted backup now, in BACKUP_DIR.
          {/if}
        </p>
        <label>
          Current password
          <input class="input" type="password" bind:value={password} autocomplete="current-password" required />
        </label>
        <label>
          Authentication code
          <input
            class="input"
            type="text"
            bind:value={code}
            autocomplete="one-time-code"
            inputmode="numeric"
            required
          />
        </label>
        <div class="actions">
          <button class="btn btn-primary" type="submit" disabled={working}>
            {#if working}Working…{:else if asking === 'on'}Turn on{:else if asking === 'off'}Turn off{:else}Back up now{/if}
          </button>
          <button class="btn btn-ghost" type="button" on:click={cancel} disabled={working}>Cancel</button>
        </div>
      </form>
    {:else if status}
      <div class="actions">
        {#if !status.active && !status.upgrade_in_progress}
          <button class="btn btn-ghost" type="button" on:click={() => ask('on')}>Turn on…</button>
        {:else if manual}
          <button class="btn btn-primary" type="button" on:click={() => ask('off')}>Turn off…</button>
          <button class="btn btn-ghost" type="button" on:click={() => ask('backup')}>Back up now…</button>
        {/if}
      </div>
    {/if}
  </div>
</section>
{/if}

<style>
  .card {
    display: flex;
    flex-direction: column;
  }
  .setting-row {
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
    padding: 1.1rem 1.5rem;
  }
  .setting-name {
    font-size: 0.92rem;
    font-weight: 600;
    color: var(--text);
    margin: 0 0 0.25rem;
  }
  .hint {
    font-size: 0.85rem;
    color: var(--text-faint);
    margin: 0;
    line-height: 1.5;
  }
  .state {
    margin: 0;
    font-size: 0.88rem;
    color: var(--text);
  }
  .ok {
    color: var(--success, var(--text-muted));
  }
  .error {
    color: var(--danger);
    margin: 0;
  }
  .reconfirm {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
    max-width: 22rem;
  }
  .reconfirm label {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
    font-size: 0.85rem;
    color: var(--text-muted);
  }
  .actions {
    display: flex;
    gap: 0.5rem;
  }
</style>
