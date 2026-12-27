<script lang="ts">
  // Settings -> Backups and updates -> Updates, for super admins: the running
  // version, the latest release, and how to upgrade the way this instance
  // was installed. With an updater set up (UPDATER_URL) and the switch on,
  // Upgrade now upgrades the server through it (lib/upgrade.ts); PerchTail
  // itself never gets the Docker socket or write access to the install.
  import { onMount } from 'svelte'
  import { api, ApiError } from '../api'
  import { systemSettings } from '../settings'
  import type { InstallMethod, SystemSettings, UpdateStatus } from '../types'
  import { availability, AVAILABILITY_TEXT, type UpgradeStatus } from '../upgrade'
  import { upgradeGuide, upgradeSteps } from '../upgrade-steps'
  import UpgradeDialog from './UpgradeDialog.svelte'
  import UpgradeProgress from './UpgradeProgress.svelte'

  const INSTALL_LABELS: Record<InstallMethod, string> = {
    docker: 'Docker image',
    kubernetes: 'Kubernetes, Helm chart',
    source: 'installed from source',
  }

  let status: UpdateStatus | null = null
  let error = ''
  let checking = false
  let toggling = false
  let upgrade: UpgradeStatus | null = null
  let switchingOneClick = false
  let dialogOpen = false
  let started = false

  const formatDate = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : null)

  async function load() {
    try {
      status = await api.get<UpdateStatus>('/system/update')
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to load the update status'
    }
    await loadUpgrade()
  }

  async function loadUpgrade() {
    try {
      upgrade = await api.get<UpgradeStatus>('/system/upgrade')
    } catch {
      upgrade = null
    }
  }

  async function toggleOneClick() {
    if (!upgrade) return
    switchingOneClick = true
    error = ''
    try {
      const settings = await api.patch<SystemSettings>('/system-settings', {
        one_click_upgrade_enabled: !upgrade.enabled,
      })
      systemSettings.set(settings)
      await loadUpgrade()
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to change the one-click upgrade'
    } finally {
      switchingOneClick = false
    }
  }

  async function checkNow() {
    checking = true
    error = ''
    try {
      status = await api.post<UpdateStatus>('/system/update/check')
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to check for updates'
    } finally {
      checking = false
    }
  }

  async function toggle() {
    if (!status) return
    toggling = true
    error = ''
    try {
      const settings = await api.patch<SystemSettings>('/system-settings', {
        update_check_enabled: !status.enabled,
      })
      systemSettings.set(settings)
      await load()
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to change the release check'
    } finally {
      toggling = false
    }
  }

  onMount(load)

  $: steps = status?.latest_version
    ? upgradeSteps(status.install_method, status.latest_version, status.latest_digest)
    : ''
  $: unverified =
    status?.install_method === 'kubernetes' && status.update_available && !status.latest_digest
  $: offer = upgrade ? availability(upgrade) : null
  $: running = started || (!!upgrade?.attempt && !upgrade.attempt.done)
  $: guide = status?.latest_version
    ? upgradeGuide(status.install_method, status.latest_version)
    : null
</script>

<div class="card updates">
  <div class="setting-row">
    <div>
      <div class="setting-name">Updates</div>
      <p class="hint">
        Once a day, PerchTail asks GitHub which release is the latest. Nothing about this
        installation is sent. Turn it off here, or with <code>UPDATE_CHECK=false</code> for
        installations without internet access.
      </p>
    </div>
    {#if status}
      <label class="switch" title={status.disabled_by_env ? 'Turned off by UPDATE_CHECK=false' : ''}>
        <input
          type="checkbox"
          aria-label="Check for new releases"
          checked={status.enabled}
          disabled={toggling || status.disabled_by_env}
          on:change={toggle}
        />
        <span class="switch-track"></span>
      </label>
    {/if}
  </div>

  <div class="setting-row column">
  {#if error}
    <p class="error">{error}</p>
  {/if}

  {#if status}
    <dl class="facts">
      <dt>Running</dt>
      <dd>
        <strong>{status.running_version}</strong>
        ({INSTALL_LABELS[status.install_method] ?? INSTALL_LABELS.source})
      </dd>
      <dt>Latest release</dt>
      <dd>
        {#if status.latest_version}
          {status.latest_version}
          {#if status.latest_published_at}· {formatDate(status.latest_published_at)}{/if}
          {#if status.latest_url}
            · <a href={status.latest_url} target="_blank" rel="noopener noreferrer">release notes</a>
          {/if}
        {:else}
          not known yet
        {/if}
      </dd>
      <dt>Last check</dt>
      <dd>
        {#if status.disabled_by_env}
          off (<code>UPDATE_CHECK=false</code>)
        {:else if !status.enabled}
          off
        {:else if status.last_error}
          <span class="warn">couldn't check: {status.last_error}</span>
          {#if status.last_success_at}(last success {formatDate(status.last_success_at)}){/if}
        {:else if status.last_checked_at}
          {formatDate(status.last_checked_at)}
        {:else}
          not yet
        {/if}
      </dd>
    </dl>

    {#if running}
      <UpgradeProgress on:ended={loadUpgrade} />
    {:else if status.update_available}
      <div class="notice" role="status">
        <strong>Version {status.latest_version} is available.</strong> Read its release notes first:
        they say when an upgrade needs more than this (a migration, upgrading the push agents).
        {#if offer === 'ready' && status.install_method !== 'source'}
          <div class="upgrade-now">
            <button type="button" class="btn btn-primary" on:click={() => (dialogOpen = true)}>
              Upgrade now
            </button>
            <span class="hint">Or upgrade by hand:</span>
          </div>
        {:else if offer && offer !== 'ready'}
          <p class="hint unavailable" data-testid="one-click-unavailable">{AVAILABILITY_TEXT[offer]}</p>
        {/if}
        <pre class="steps">{steps}</pre>
        {#if unverified}
          <p class="hint warn" data-testid="release-unverified">
            Couldn't verify the release from here: check it as in
            <a
              href="https://github.com/quaresma870/perchtail/blob/v{status.latest_version}/docs/verifying-releases.md"
              target="_blank"
              rel="noopener noreferrer">Verifying releases</a
            >.
          </p>
        {:else if status.install_method === 'kubernetes' && status.latest_digest}
          <p class="hint" data-testid="release-verified">
            The image digest was checked against the release's signature ({status.latest_verified_with}
            key).
          </p>
        {/if}
        {#if guide}
          <p class="hint">
            The whole procedure, with rolling back:
            <a href={guide} target="_blank" rel="noopener noreferrer">Upgrading on Kubernetes</a>.
          </p>
        {/if}
      </div>
    {:else if status.latest_version}
      <p class="hint ok">✓ This is the latest release.</p>
    {/if}

    {#if upgrade?.last_result}
      <p class="hint" data-testid="upgrade-last-result">
        Last one-click upgrade, {formatDate(upgrade.last_result.at)}:
        {#if upgrade.last_result.result === 'succeeded'}
          upgraded to {upgrade.last_result.to_version}.
        {:else if upgrade.last_result.result === 'rolled_back'}
          rolled back to {upgrade.last_result.from_version} ({upgrade.last_result.reason ?? 'unknown'}).
        {:else}
          failed ({upgrade.last_result.reason ?? 'unknown'}).
        {/if}
      </p>
    {/if}

    <button
      type="button"
      class="btn btn-ghost"
      on:click={checkNow}
      disabled={checking || !status.enabled}
    >
      {checking ? 'Checking…' : 'Check now'}
    </button>
  {/if}
  </div>

  {#if upgrade?.configured}
    <div class="setting-row">
      <div>
        <div class="setting-name" id="one-click-upgrade-name">One-click upgrade</div>
        <p class="hint">
          Lets a super admin upgrade the server from here, through the updater: maintenance mode, a
          backup, the new version, and a rollback if it doesn't start.
          {#if upgrade.locked}
            <span data-testid="one-click-locked">Turned off by the ONE_CLICK_UPGRADE setting on the server.</span>
          {/if}
        </p>
      </div>
      <label class="switch" title={upgrade.locked ? 'Turned off by ONE_CLICK_UPGRADE=off' : ''}>
        <input
          type="checkbox"
          aria-labelledby="one-click-upgrade-name"
          checked={upgrade.enabled && !upgrade.locked}
          disabled={switchingOneClick || upgrade.locked}
          on:change={toggleOneClick}
        />
        <span class="switch-track"></span>
      </label>
    </div>
  {/if}
</div>

{#if dialogOpen && status?.latest_version}
  <UpgradeDialog
    version={status.latest_version}
    releaseUrl={status.latest_url}
    on:close={() => (dialogOpen = false)}
    on:started={() => {
      dialogOpen = false
      started = true
    }}
  />
{/if}

<style>
  .upgrade-now {
    display: flex;
    align-items: center;
    gap: 0.75rem;
    margin-top: 0.6rem;
  }
  /* The setting-row look of the system settings pages (app.css,
     .settings-blocks), kept here so the card looks the same anywhere. */
  .card {
    display: flex;
    flex-direction: column;
  }
  .setting-row {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 1.5rem;
    padding: 1.1rem 1.5rem;
    border-bottom: 1px solid var(--border-soft);
  }
  .setting-row:last-child {
    border-bottom: none;
  }
  .setting-row.column {
    flex-direction: column;
    gap: 0.75rem;
  }
  .setting-row .switch {
    flex: 0 0 auto;
    margin-top: 0.1rem;
  }
  .setting-name {
    font-size: 0.92rem;
    font-weight: 600;
    color: var(--text);
    margin-bottom: 0.25rem;
  }
  .hint.unavailable {
    color: var(--text-muted);
  }
  .hint {
    font-size: 0.85rem;
    color: var(--text-faint);
    margin: 0;
    line-height: 1.5;
  }
  .error {
    color: var(--danger);
    margin: 0;
  }
  .facts {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: 0.35rem 1rem;
    margin: 0;
    font-size: 0.88rem;
  }
  .facts dt {
    color: var(--text-faint);
  }
  .facts dd {
    margin: 0;
    color: var(--text);
  }
  .warn {
    color: var(--warning);
  }
  .ok {
    color: var(--success, var(--text-muted));
  }
  .notice {
    padding: 0.75rem 1rem;
    border-radius: 8px;
    background: var(--warning-soft);
    font-size: 0.86rem;
    line-height: 1.5;
  }
  .steps {
    margin: 0.6rem 0 0;
    padding: 0.6rem 0.8rem;
    border-radius: 6px;
    background: var(--bg);
    font-family: var(--font-mono);
    font-size: 0.78rem;
    white-space: pre-wrap;
    overflow-x: auto;
  }
</style>
