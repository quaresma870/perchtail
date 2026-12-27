<script lang="ts">
  // "Upgrade to <version>", opened by Upgrade now on the Updates card: the
  // release and upgrade notes, the prechecks, what the upgrade does to the
  // signed-in users and the database, and the password and authentication
  // code. Start upgrade asks the server, which asks the updater.
  import { createEventDispatcher, onMount } from 'svelte'
  import { api, ApiError } from '../api'
  import { formatBytes, type UpgradePrecheck } from '../upgrade'
  import Modal from './Modal.svelte'

  export let version: string
  export let releaseUrl: string | null = null

  const dispatch = createEventDispatcher<{ close: void; started: { attempt_id: string } }>()

  let precheck: PrecheckState = { loading: true }
  let notesRead = false
  let password = ''
  let code = ''
  let starting = false
  let error = ''

  type PrecheckState = { loading: true } | { loading: false; result: UpgradePrecheck | null }

  $: notesAnchor = `upgrading-to-${version.replaceAll('.', '')}`
  $: upgradeNotes = `https://github.com/quaresma870/perchtail/blob/v${version}/docs/upgrade.md#${notesAnchor}`
  $: result = precheck.loading ? null : precheck.result
  $: ready = !!result?.ok && notesRead && password.length > 0 && !starting

  async function load() {
    try {
      precheck = {
        loading: false,
        result: await api.post<UpgradePrecheck>('/system/upgrade/precheck', { version }),
      }
    } catch (err) {
      precheck = { loading: false, result: null }
      error = err instanceof ApiError ? err.detail : 'The prechecks failed to run'
    }
  }

  async function start() {
    starting = true
    error = ''
    try {
      const accepted = await api.post<{ attempt_id: string }>('/system/upgrade', {
        version,
        password,
        code,
      })
      dispatch('started', accepted)
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'The upgrade could not start'
      password = ''
      code = ''
      await load()
    } finally {
      starting = false
    }
  }

  onMount(load)
</script>

<Modal title="Upgrade to {version}" wide on:close={() => dispatch('close')}>
  <form id="upgrade-form" class="upgrade-form" on:submit|preventDefault={start}>
    <p class="hint">
      Read the notes first:
      {#if releaseUrl}
        <a href={releaseUrl} target="_blank" rel="noopener noreferrer">release notes</a> ·
      {/if}
      <a href={upgradeNotes} target="_blank" rel="noopener noreferrer">Upgrading to {version}</a>
    </p>
    <label class="check">
      <input type="checkbox" bind:checked={notesRead} />
      I have read the upgrade notes
    </label>

    <h3 class="subtitle">Prechecks</h3>
    {#if precheck.loading}
      <p class="hint">Checking…</p>
    {:else if result}
      <ul class="checks" data-testid="upgrade-prechecks">
        {#each result.checks as check (check.id)}
          <li class:failed={!check.ok} data-check={check.id}>
            <span aria-hidden="true">{check.ok ? '✓' : '✗'}</span>
            <span class="visually-hidden">{check.ok ? 'Passed:' : 'Failed:'}</span>
            {check.text}
          </li>
        {/each}
      </ul>
    {/if}

    <p class="hint">
      The new version may migrate the database. Once it has, the previous version refuses it; going back
      means restoring the backup made now.
    </p>
    <p class="hint">
      Signed-in users are sent to a maintenance page within 10 seconds and their open tabs reopen afterwards.
      {#if result}
        Sessions active now: {result.active_sessions}. Database size: {formatBytes(result.database_size_bytes)}.
      {/if}
    </p>

    <label>
      Current password
      <input type="password" autocomplete="current-password" bind:value={password} required />
    </label>
    <label>
      Authentication code
      <input type="text" inputmode="numeric" autocomplete="one-time-code" bind:value={code} />
    </label>
    {#if error}
      <p class="error" role="alert">{error}</p>
    {/if}
  </form>
  <svelte:fragment slot="footer">
    <button type="button" class="btn btn-ghost" on:click={() => dispatch('close')}>Cancel</button>
    <button type="submit" form="upgrade-form" class="btn btn-primary" disabled={!ready}>
      {starting ? 'Starting…' : 'Start upgrade'}
    </button>
  </svelte:fragment>
</Modal>

<style>
  .upgrade-form {
    display: flex;
    flex-direction: column;
    gap: 0.7rem;
  }
  .subtitle {
    font-size: 0.88rem;
    margin: 0.3rem 0 0;
  }
  .hint {
    font-size: 0.85rem;
    color: var(--text-muted);
    margin: 0;
    line-height: 1.5;
  }
  .check {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    font-size: 0.88rem;
  }
  .checks {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
    font-size: 0.85rem;
  }
  .checks .failed {
    color: var(--danger);
  }
  label {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
    font-size: 0.85rem;
  }
  .check {
    flex-direction: row;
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
