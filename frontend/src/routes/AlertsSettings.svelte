<script lang="ts">
  import { currentUser } from '../lib/auth'
  import { confirmAction } from '../lib/confirm'
  import SystemSettingsPage from '../lib/components/SystemSettingsPage.svelte'
  import { failureText, saveSystemSettings } from '../lib/system-settings-page'
  import type { SystemSettings } from '../lib/types'

  let saving = false

  // Whether alerts run at all: a super admin's call, both ways (the server
  // refuses anyone else). Off, existing alerts are paused.
  let alertsEnabled = false
  let switchError = ''
  const LOCKED_HINT = 'Only a super admin can change it.'
  $: switchLocked = !$currentUser?.is_super_admin

  // Live alerts (#305).
  let alertsIntervalInput = '60'
  let alertsIntervalSaved = 60
  let alertsIntervalError = ''

  function apply(settings: SystemSettings) {
    alertsEnabled = settings.alerts_enabled
    alertsIntervalSaved = settings.alerts_interval_seconds
    alertsIntervalInput = String(alertsIntervalSaved)
  }

  async function toggleAlerts(event: Event) {
    const input = event.currentTarget as HTMLInputElement
    const turningOn = !alertsEnabled
    if (!turningOn) {
      // Every account's alerts are paused, not only this one's: GET /alerts
      // lists only the caller's own, so no count is given.
      const ok = await confirmAction({
        title: 'Turn off alerts',
        message:
          'Alerts are paused and pending webhook calls are dropped. Turning alerts on again starts each one at the current end of its files.',
        confirmLabel: 'Turn off',
        danger: true,
      })
      if (!ok) {
        input.checked = alertsEnabled
        return
      }
    }
    saving = true
    switchError = ''
    try {
      apply(await saveSystemSettings({ alerts_enabled: turningOn }))
    } catch (err) {
      switchError = failureText(err, 'Failed to turn alerts on or off')
      input.checked = alertsEnabled
    } finally {
      saving = false
    }
  }

  async function saveAlertsInterval() {
    const parsed = Number(alertsIntervalInput)
    if (!Number.isInteger(parsed) || parsed < 15 || parsed > 3600) {
      alertsIntervalError = 'Enter a whole number of seconds from 15 to 3600.'
      return
    }
    saving = true
    alertsIntervalError = ''
    try {
      apply(await saveSystemSettings({ alerts_interval_seconds: parsed }))
    } catch (err) {
      alertsIntervalError = failureText(err, 'Failed to update the alert interval')
    } finally {
      saving = false
    }
  }
</script>

<SystemSettingsPage title="Alerts" {apply}>
  <section class="card">
    <h2 class="section-title">Alerts</h2>
    <div class="setting-row">
      <div>
        <div class="setting-name">Allow alerts</div>
        <p class="hint">
          Lets super admins and roles with Manage alerts call a webhook when new lines match a query.
          Only a super admin can change it.
        </p>
      </div>
      <label class="switch" title={switchLocked ? LOCKED_HINT : undefined}>
        <input
          type="checkbox"
          aria-label="Allow alerts"
          checked={alertsEnabled}
          disabled={saving || switchLocked}
          on:change={toggleAlerts}
        />
        <span class="switch-track"></span>
      </label>
    </div>
    {#if switchError}
      <p class="error" role="alert">{switchError}</p>
    {/if}
    {#if !alertsEnabled}
      <p class="hint" role="status">
        Alerts are turned off. Existing alerts are paused: nothing is read or sent until a super admin
        turns alerts on again.
      </p>
    {:else}
      <div class="setting-row column">
        <div>
          <div class="setting-name">Check alerts every</div>
          <p class="hint">How often each alert reads the lines added to its files since the last check. From 15 seconds to an hour.</p>
        </div>
        {#if alertsIntervalError}
          <p class="error">{alertsIntervalError}</p>
        {/if}
        <div class="interval-row">
          <input
            class="input interval-input"
            type="number"
            min="15"
            max="3600"
            step="1"
            aria-label="Alert check interval in seconds"
            bind:value={alertsIntervalInput}
          />
          <span class="hint">seconds</span>
          <button
            type="button"
            class="btn btn-ghost"
            on:click={saveAlertsInterval}
            disabled={saving || Number(alertsIntervalInput) === alertsIntervalSaved}
          >
            Save
          </button>
        </div>
      </div>
    {/if}
  </section>
</SystemSettingsPage>
