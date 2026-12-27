<script lang="ts">
  // Settings -> Notifications: where alerts send their matches. Each channel
  // belongs to one user and is used by their alerts; its URL is stored
  // encrypted and never shown again, only its scheme and host. A super admin
  // can see everyone's channels and turn one off or delete it, never read or
  // change its URL.
  //
  // Super admins also get the System events tab: the switch for PerchTail's
  // own events, what is open, and which events each system channel gets.
  // A system channel is made here like any other, with "System channel".
  import { onMount } from 'svelte'
  import { api, ApiError } from '../lib/api'
  import { currentUser } from '../lib/auth'
  import { confirmAction } from '../lib/confirm'
  import SettingsLayout from '../lib/components/SettingsLayout.svelte'
  import SettingsHelpButton from '../lib/components/SettingsHelpButton.svelte'
  import {
    MAX_SYSTEM_ADDRESSES,
    SYSTEM_EVENTS,
    addressesProblem,
    parseAddresses,
    subscriptionsChanged,
  } from '../lib/system-events'
  import type {
    ChannelSubscriptions,
    ChannelTestResult,
    NotificationChannel,
    NotificationRecipient,
    NotificationSetup,
    SystemEventState,
    SystemSettings,
  } from '../lib/types'

  let tab: 'channels' | 'system' = 'channels'
  // The form's system channel: PerchTail's own events only; as email, to
  // free addresses typed one per line, never shown again whole.
  let system = false
  let addressesText = ''
  let addressesMasked: string[] = []

  // The System events tab.
  let systemEnabled: boolean | null = null
  let systemStates: SystemEventState[] = []
  let systemChannels: NotificationChannel[] = []
  let savedSubs: Record<number, string[]> = {}
  let chosenSubs: Record<number, string[]> = {}
  let subsSaving: Record<number, boolean> = {}
  let subsSaved: Record<number, boolean> = {}
  let systemError = ''
  let systemLoading = false
  let switching = false

  let channels: NotificationChannel[] = []
  let loading = true
  let error = ''
  let showAll = false

  // One form for creating and editing (editingId set).
  let showForm = false
  let editingId: number | null = null
  let name = ''
  let kind: 'webhook' | 'email' | 'slack' = 'webhook'
  let url = ''
  let urlMasked = ''
  let recipientIds: number[] = []
  let includeNames = false
  let includeLines = false
  let saving = false
  let formError = ''
  // Who the user may put on an email channel (themselves only, without
  // manage_users).
  let candidates: NotificationRecipient[] = []
  let candidatesLoaded = false
  // The edited channel's recipients as it has them: one no longer among
  // the candidates (deactivated, no email any more, or the owner lost
  // manage_users) is still shown, so it can be taken off.
  let currentRecipients: NotificationRecipient[] = []
  $: formerRecipients = candidatesLoaded
    ? currentRecipients.filter((r) => !candidates.some((c) => c.id === r.id))
    : []
  let testResult: Record<number, 'sending' | ChannelTestResult> = {}
  // Whether email can be sent and messages can link to PerchTail; null
  // until known (or if it can't be asked).
  let setup: NotificationSetup | null = null

  $: contentWarning = system
    ? 'Source names will be sent to Slack and kept there, outside this installation.'
    : `Source names, file paths and matching lines will be sent to ${
        kind === 'slack' ? 'Slack' : 'these recipients'
      } and kept there, outside this installation.`


  $: isSuperAdmin = !!$currentUser?.is_super_admin
  const formatTime = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : 'never')
  // An event's open_since is naive UTC.
  const formatUtc = (iso: string) =>
    new Date(/[zZ]|[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`).toLocaleString()
  const mine = (channel: NotificationChannel) => channel.user_id === $currentUser?.id

  async function load() {
    loading = true
    error = ''
    try {
      channels = await api.get<NotificationChannel[]>(
        `/notifications/channels${showAll && isSuperAdmin ? '?all=true' : ''}`,
      )
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to load the channels'
    } finally {
      loading = false
    }
  }

  async function loadCandidates() {
    candidatesLoaded = false
    try {
      candidates = await api.get<NotificationRecipient[]>('/notifications/recipients')
      candidatesLoaded = true
    } catch {
      candidates = []
    }
  }

  async function loadSetup() {
    try {
      setup = await api.get<NotificationSetup>('/notifications/setup')
    } catch {
      setup = null
    }
  }

  function openCreate() {
    tab = 'channels'
    editingId = null
    system = false
    addressesText = ''
    addressesMasked = []
    name = ''
    kind = 'webhook'
    url = ''
    urlMasked = ''
    recipientIds = []
    currentRecipients = []
    includeNames = false
    includeLines = false
    void loadCandidates()
    formError = ''
    showForm = true
  }

  function openEdit(channel: NotificationChannel) {
    tab = 'channels'
    editingId = channel.id
    system = channel.system
    addressesText = ''
    addressesMasked = channel.addresses_masked
    name = channel.name
    kind = channel.kind === 'email' || channel.kind === 'slack' ? channel.kind : 'webhook'
    url = ''
    urlMasked = channel.url_masked ?? ''
    recipientIds = channel.recipients.map((r) => r.id)
    currentRecipients = channel.recipients
    includeNames = channel.include_names
    includeLines = channel.include_lines
    void loadCandidates()
    formError = ''
    showForm = true
  }

  async function save() {
    formError = ''
    if (kind !== 'email' && url.trim() && !url.trim().startsWith('https://')) {
      formError = 'The URL must start with https://.'
      return
    }
    if (kind === 'slack' && url.trim() && !url.trim().startsWith('https://hooks.slack.com/services/')) {
      formError = 'A Slack Incoming Webhook URL starts with https://hooks.slack.com/services/.'
      return
    }
    const addresses = parseAddresses(addressesText)
    if (system && kind === 'email' && (editingId === null || addresses.length > 0)) {
      const problem = addressesProblem(addresses)
      if (problem) {
        formError = problem
        return
      }
    }
    if (!system && kind === 'email' && recipientIds.length === 0) {
      formError = 'Choose at least one recipient.'
      return
    }
    saving = true
    try {
      const email = kind === 'email'
      if (system) {
        if (editingId === null) {
          await api.post('/notifications/channels', {
            name,
            kind,
            system: true,
            ...(email ? { addresses } : { url: url.trim() }),
            ...(kind === 'slack' ? { include_names: includeNames } : {}),
          })
        } else {
          const payload: Record<string, unknown> = { name }
          // The stored addresses and URL are never shown; new ones replace them.
          if (email && addresses.length > 0) payload.addresses = addresses
          if (!email && url.trim()) payload.url = url.trim()
          if (kind === 'slack') payload.include_names = includeNames
          await api.patch(`/notifications/channels/${editingId}`, payload)
        }
        showForm = false
        await load()
        return
      }
      if (editingId === null) {
        await api.post(
          '/notifications/channels',
          email
            ? { name, kind, recipient_ids: recipientIds, include_names: includeNames, include_lines: includeLines }
            : kind === 'slack'
              ? { name, kind, url: url.trim(), include_names: includeNames, include_lines: includeLines }
              : { name, kind, url: url.trim() },
        )
      } else {
        const payload: Record<string, unknown> = { name }
        if (email) {
          payload.recipient_ids = recipientIds
          payload.include_names = includeNames
          payload.include_lines = includeLines
        } else {
          // The stored URL is never shown; a new one replaces it.
          if (url.trim()) payload.url = url.trim()
          if (kind === 'slack') {
            payload.include_names = includeNames
            payload.include_lines = includeLines
          }
        }
        await api.patch(`/notifications/channels/${editingId}`, payload)
      }
      showForm = false
      await load()
    } catch (err) {
      formError = err instanceof ApiError ? err.detail : 'Failed to save the channel'
    } finally {
      saving = false
    }
  }

  async function toggle(channel: NotificationChannel) {
    try {
      await api.patch(`/notifications/channels/${channel.id}`, { enabled: !channel.enabled })
      await load()
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to change the channel'
    }
  }

  async function remove(channel: NotificationChannel) {
    const ok = await confirmAction({
      title: 'Delete channel',
      message: `Delete the channel "${channel.name}"? This can't be undone.`,
      confirmLabel: 'Delete',
      danger: true,
    })
    if (!ok) return
    try {
      await api.delete(`/notifications/channels/${channel.id}`)
    } catch (err) {
      if (!(err instanceof ApiError) || err.status !== 409) {
        error = err instanceof ApiError ? err.detail : 'Failed to delete the channel'
        return
      }
      const used = channel.alert_ids.length
      const again = await confirmAction({
        title: 'Delete channel used by alerts',
        message: `${used} ${used === 1 ? 'alert uses' : 'alerts use'} this channel. Deleting it takes it off them, and an alert left with no channel is turned off.`,
        confirmLabel: 'Delete anyway',
        danger: true,
      })
      if (!again) return
      try {
        await api.delete(`/notifications/channels/${channel.id}?force=true`)
      } catch (err2) {
        error = err2 instanceof ApiError ? err2.detail : 'Failed to delete the channel'
        return
      }
    }
    if (editingId === channel.id) showForm = false
    await load()
  }

  async function test(channel: NotificationChannel) {
    testResult = { ...testResult, [channel.id]: 'sending' }
    try {
      const result = await api.post<ChannelTestResult>(`/notifications/channels/${channel.id}/test`)
      testResult = { ...testResult, [channel.id]: result }
    } catch (err) {
      const message = err instanceof ApiError ? err.detail : 'Failed to send the test'
      testResult = { ...testResult, [channel.id]: { ok: false, error: message, recipients: [] } }
    }
  }

  async function loadSystem() {
    systemLoading = true
    systemError = ''
    try {
      const [settings, states, everyone] = await Promise.all([
        api.get<SystemSettings>('/system-settings'),
        api.get<SystemEventState[]>('/notifications/system-events'),
        api.get<NotificationChannel[]>('/notifications/channels?all=true'),
      ])
      systemEnabled = settings.system_notifications_enabled
      systemStates = states
      systemChannels = everyone.filter((c) => c.system)
      const subs = await Promise.all(
        systemChannels.map((c) =>
          api.get<ChannelSubscriptions>(`/notifications/channels/${c.id}/subscriptions`),
        ),
      )
      savedSubs = Object.fromEntries(subs.map((s) => [s.channel_id, [...s.events]]))
      chosenSubs = Object.fromEntries(subs.map((s) => [s.channel_id, [...s.events]]))
      subsSaved = {}
    } catch (err) {
      systemError = err instanceof ApiError ? err.detail : 'Failed to load the system events'
    } finally {
      systemLoading = false
    }
  }

  function showTab(next: 'channels' | 'system') {
    tab = next
    if (next === 'system') {
      showForm = false
      void loadSystem()
    }
  }

  async function switchSystem(event: Event) {
    const input = event.currentTarget as HTMLInputElement
    const value = input.checked
    if (!value) {
      const ok = await confirmAction({
        title: 'Stop system notifications',
        message:
          'Turn system notifications off? The ones waiting to be sent are dropped; events are still followed here.',
        confirmLabel: 'Turn off',
        danger: true,
      })
      if (!ok) {
        input.checked = true
        return
      }
    }
    switching = true
    systemError = ''
    try {
      const settings = await api.patch<SystemSettings>('/system-settings', {
        system_notifications_enabled: value,
      })
      systemEnabled = settings.system_notifications_enabled
    } catch (err) {
      input.checked = !value
      systemError = err instanceof ApiError ? err.detail : 'Failed to change the setting'
    } finally {
      switching = false
    }
  }

  async function saveSubscriptions(channel: NotificationChannel) {
    subsSaving = { ...subsSaving, [channel.id]: true }
    subsSaved = { ...subsSaved, [channel.id]: false }
    systemError = ''
    try {
      const result = await api.put<ChannelSubscriptions>(
        `/notifications/channels/${channel.id}/subscriptions`,
        { events: chosenSubs[channel.id] ?? [] },
      )
      savedSubs = { ...savedSubs, [channel.id]: [...result.events] }
      chosenSubs = { ...chosenSubs, [channel.id]: [...result.events] }
      subsSaved = { ...subsSaved, [channel.id]: true }
    } catch (err) {
      systemError = err instanceof ApiError ? err.detail : 'Failed to save the subscriptions'
    } finally {
      subsSaving = { ...subsSaving, [channel.id]: false }
    }
  }

  function openState(state: SystemEventState | undefined): string {
    if (!state || state.open_count === 0) return 'Nothing open'
    const since = state.open_since ? formatUtc(state.open_since) : 'an unknown time'
    return state.open_count === 1
      ? `Open since ${since}`
      : `${state.open_count} open, the first since ${since}`
  }

  onMount(() => {
    void loadSetup()
    void load()
  })
</script>

<SettingsLayout>
  <div class="page">
    <div class="header">
      <div class="settings-title"><h1>Notifications</h1><SettingsHelpButton /></div>
      <button class="btn btn-primary" on:click={openCreate}>+ New channel</button>
    </div>
    {#if isSuperAdmin}
      <div class="tabs" role="tablist" aria-label="Notifications">
        <button
          class="tab"
          role="tab"
          id="tab-channels"
          aria-controls="panel-channels"
          aria-selected={tab === 'channels'}
          on:click={() => showTab('channels')}>Channels</button
        >
        <button
          class="tab"
          role="tab"
          id="tab-system"
          aria-controls="panel-system"
          aria-selected={tab === 'system'}
          on:click={() => showTab('system')}>System events</button
        >
      </div>
    {/if}
    {#if tab === 'system' && isSuperAdmin}
      <div class="system" id="panel-system" role="tabpanel" aria-labelledby="tab-system">
        <p class="hint intro">
          PerchTail's own problems, told to the system channels subscribed to them: once when they
          start, again while they last, and when they end. Messages never carry log content; a system
          email never names a source.
        </p>
        <div class="card system-switch">
          <label class="switch-row">
            <span class="switch">
              <input
                type="checkbox"
                checked={!!systemEnabled}
                disabled={systemEnabled === null || switching}
                on:change={switchSystem}
              />
              <span class="switch-track"></span>
            </span>
            Send system notifications
          </label>
          <p class="hint">
            Off, events are still followed below but nothing is sent. Alerts don't depend on this
            setting.
          </p>
        </div>
        {#if systemError}<p class="error" role="alert">{systemError}</p>{/if}
        {#if systemLoading}
          <p class="hint">Loading…</p>
        {:else}
          <div class="card">
            <table>
              <thead>
                <tr><th>Event</th><th>When</th><th>Now</th></tr>
              </thead>
              <tbody>
                {#each SYSTEM_EVENTS as item (item.event)}
                  {@const state = systemStates.find((s) => s.event === item.event)}
                  <tr>
                    <td class="strong">{item.label}</td>
                    <td>{item.hint}</td>
                    <td class:warning={!!state && state.open_count > 0}>{openState(state)}</td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </div>
          <h2 class="subhead">System channels</h2>
          {#if systemChannels.length === 0}
            <p class="hint">
              No system channel yet: make one with <strong>+ New channel</strong> and
              <strong>System channel</strong>.
            </p>
          {/if}
          {#each systemChannels as channel (channel.id)}
            <form class="card subscriptions" on:submit|preventDefault={() => saveSubscriptions(channel)}>
              <fieldset>
                <legend>
                  {channel.name}
                  <span class="muted">{channel.kind}{channel.owner ? `, ${channel.owner}` : ''}{channel.enabled ? '' : ', off'}</span>
                </legend>
                {#each SYSTEM_EVENTS as item (item.event)}
                  <label class="choice">
                    <input type="checkbox" value={item.event} bind:group={chosenSubs[channel.id]} />
                    {item.label}
                  </label>
                {/each}
              </fieldset>
              <div class="actions">
                <button
                  class="btn btn-primary btn-sm"
                  type="submit"
                  disabled={subsSaving[channel.id] ||
                    !subscriptionsChanged(savedSubs[channel.id] ?? [], chosenSubs[channel.id] ?? [])}
                >
                  {subsSaving[channel.id] ? 'Saving…' : 'Save'}
                </button>
                {#if subsSaved[channel.id]}<span class="ok" role="status">Saved</span>{/if}
              </div>
            </form>
          {/each}
        {/if}
      </div>
    {:else}
    <div class="channels-panel" id="panel-channels" role={isSuperAdmin ? 'tabpanel' : undefined} aria-labelledby={isSuperAdmin ? 'tab-channels' : undefined}>
    <p class="hint intro">
      Where your alerts send what they find. A webhook channel gets each alert's matches as JSON,
      by <code>https://</code> POST, as alerts always sent them. An alert notifies one to five of
      your channels.
    </p>
    {#if setup && !setup.links}
      <p class="warning intro" role="note">
        <code>PUBLIC_BASE_URL</code> is still its default, so email and Slack messages go without a
        link to PerchTail.
      </p>
    {/if}
    {#if isSuperAdmin}
      <label class="all-toggle">
        <input type="checkbox" bind:checked={showAll} on:change={load} />
        Show every user's channels
      </label>
    {/if}

    {#if showForm}
      <form class="card channel-form" on:submit|preventDefault={save}>
        <h2>{editingId === null ? 'New channel' : 'Edit channel'}</h2>
        <label>
          Name
          <input class="input" bind:value={name} maxlength="120" required />
        </label>
        {#if editingId === null}
          <label>
            Kind
            <select class="input" bind:value={kind}>
              <option value="webhook">Webhook</option>
              <option value="email">Email</option>
              <option value="slack">Slack</option>
            </select>
          </label>
          {#if isSuperAdmin}
            <label class="choice">
              <input type="checkbox" bind:checked={system} />
              System channel
            </label>
            {#if system}
              <p class="hint">
                Gets PerchTail's own events (System events tab), never an alert's matches. This can't be
                changed later.
              </p>
            {/if}
          {/if}
        {:else if system}
          <p class="hint">A system channel: it gets PerchTail's own events.</p>
        {/if}
        {#if kind === 'email' && system}
          <label>
            Addresses, one per line (at most {MAX_SYSTEM_ADDRESSES})
            <textarea
              class="input"
              rows="4"
              bind:value={addressesText}
              placeholder={editingId !== null ? 'Leave empty to keep them' : 'ops@example.com'}
              required={editingId === null}
              aria-describedby="channel-addresses-hint"
            ></textarea>
          </label>
          <p class="hint" id="channel-addresses-hint">
            {#if editingId !== null && addressesMasked.length > 0}
              Now {addressesMasked.join(', ')}. The addresses are stored encrypted and never shown again
              whole; type new ones to replace them all.
            {:else}
              Each address gets its own message. Stored encrypted and never shown again whole. A system
              email never names a source.
            {/if}
          </p>
        {:else if kind === 'email'}
          <fieldset class="recipients">
            <legend>Recipients</legend>
            {#each candidates as person (person.id)}
              <label class="choice">
                <input type="checkbox" value={person.id} bind:group={recipientIds} />
                {person.display_name ?? person.username}
              </label>
            {/each}
            {#each formerRecipients as person (person.id)}
              <label class="choice">
                <input type="checkbox" value={person.id} bind:group={recipientIds} />
                {person.display_name ?? person.username}
                <span class="muted">No longer receives these emails</span>
              </label>
            {/each}
            {#if candidates.length === 0 && formerRecipients.length === 0}
              <p class="hint">No user with an email address you can choose; set yours in My profile.</p>
            {/if}
            <p class="hint">
              PerchTail users only. Each gets only the lines of the sources they can view, and can
              turn these emails off in My profile.
            </p>
          </fieldset>
        {/if}
        {#if system && kind === 'slack'}
          <label class="choice">
            <input type="checkbox" bind:checked={includeNames} />
            Include source names
          </label>
          {#if includeNames}
            <p class="warning" role="status">{contentWarning}</p>
          {:else}
            <p class="hint">By default a Slack message names a source only by its number.</p>
          {/if}
        {:else if kind !== 'webhook' && !system}
          <label class="choice">
            <input type="checkbox" bind:checked={includeNames} />
            Include source names and file paths
          </label>
          <label class="choice">
            <input type="checkbox" bind:checked={includeLines} />
            Include the matching lines (at most 5, redacted)
          </label>
          {#if includeNames || includeLines}
            <p class="warning" role="status">{contentWarning}</p>
          {:else}
            <p class="hint">By default {kind === 'slack' ? 'a Slack message' : 'an email'} says only the alert's name, how many lines matched, and links to PerchTail.</p>
          {/if}
        {/if}
        {#if kind !== 'email'}
        <label>
          {kind === 'slack' ? 'Slack Incoming Webhook URL' : 'Webhook URL'}
          <input
            class="input"
            type="url"
            bind:value={url}
            placeholder={editingId !== null
              ? 'Leave empty to keep it'
              : kind === 'slack'
                ? 'https://hooks.slack.com/services/…'
                : 'https://example.com/hook'}
            required={editingId === null}
            aria-describedby="channel-url-hint"
          />
        </label>
        <p class="hint" id="channel-url-hint">
          {#if editingId !== null && !urlMasked}
            No URL yet: type one to turn the channel on. It is stored encrypted and never shown again.
          {:else if editingId !== null}
            Set to <code>{urlMasked}</code>. It is stored encrypted and never shown again; type a new
            URL to replace it.
          {:else if system}
            Stored encrypted and never shown again. PerchTail's own events are sent to it.
          {:else}
            Stored encrypted and never shown again. Matching log lines are sent to it.
          {/if}
        </p>
        {/if}
        {#if formError}<p class="error" role="alert">{formError}</p>{/if}
        <div class="actions">
          <button class="btn btn-primary" type="submit" disabled={saving}>
            {saving ? 'Saving…' : editingId === null ? 'Create channel' : 'Save changes'}
          </button>
          <button class="btn btn-ghost" type="button" on:click={() => (showForm = false)}>Cancel</button>
        </div>
      </form>
    {/if}

    {#if error}<p class="error" role="alert">{error}</p>{/if}
    {#if loading}
      <p class="hint">Loading…</p>
    {:else}
      <div class="card">
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Kind</th>
              {#if showAll}<th>Owner</th>{/if}
              <th>Sends to</th>
              <th>Alerts</th>
              <th>State</th>
              <th><span class="visually-hidden">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {#each channels as channel (channel.id)}
              <tr>
                <td class="strong">
                  {channel.name}
                  {#if channel.system}<span class="badge">System</span>{/if}
                </td>
                <td>{channel.kind}</td>
                {#if showAll}<td>{channel.owner ?? '—'}</td>{/if}
                <td>
                  {#if channel.kind === 'email' && channel.system}
                    {channel.addresses_masked.join(', ') || 'No address yet'}
                    {#if setup && !setup.email_configured}
                      <div class="warning">Email isn't set up</div>
                    {/if}
                  {:else if channel.kind === 'email'}
                    {channel.recipients.map((r) => r.display_name ?? r.username).join(', ') ||
                      'No recipient yet'}
                    {#if setup && !setup.email_configured}
                      <div class="warning">Email isn't set up</div>
                    {/if}
                  {:else if channel.url_masked}
                    <code>{channel.url_masked}</code>
                  {:else}
                    No URL yet
                  {/if}
                  {#if channel.insecure}
                    <div class="warning">⚠ <code>http://</code>: the calls aren't encrypted.</div>
                  {/if}
                </td>
                <td>{channel.alert_ids.length}</td>
                <td class="state">
                  {#if !channel.enabled}
                    Off
                  {:else if channel.last_error}
                    <span class="warning">Last delivery failed: {channel.last_error}</span>
                  {:else}
                    Last delivered {formatTime(channel.last_delivered_at)}
                  {/if}
                  {#if channel.failed_deliveries > 0}
                    <div class="muted">{channel.failed_deliveries} given up</div>
                  {/if}
                </td>
                <td class="row-actions">
                  {#if testResult[channel.id] === 'sending'}
                    <span class="hint">Sending…</span>
                  {:else if testResult[channel.id]}
                    {@const result = testResult[channel.id]}
                    {#if result !== 'sending' && result.ok}
                      <span class="ok">Sent ✓</span>
                    {:else if result !== 'sending'}
                      <span class="warning">Failed{result.error ? `: ${result.error}` : ''}</span>
                    {/if}
                  {/if}
                  {#if mine(channel)}
                    <button class="btn btn-ghost btn-sm" on:click={() => test(channel)}>Test</button>
                    <button class="btn btn-ghost btn-sm" on:click={() => openEdit(channel)}>Edit</button>
                  {/if}
                  <label class="switch">
                    <input
                      type="checkbox"
                      aria-label={`Channel ${channel.name} enabled`}
                      checked={channel.enabled}
                      disabled={!mine(channel) && !channel.enabled}
                      on:change={() => toggle(channel)}
                    />
                    <span class="switch-track"></span>
                  </label>
                  <button class="btn btn-danger btn-sm" on:click={() => remove(channel)}>Delete</button>
                </td>
              </tr>
            {/each}
            {#if channels.length === 0}
              <tr><td colspan={showAll ? 7 : 6} class="empty">No channels yet.</td></tr>
            {/if}
          </tbody>
        </table>
      </div>
    {/if}
    </div>
    {/if}
  </div>
</SettingsLayout>

<style>
  .page {
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }
  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1rem;
  }
  .intro {
    margin: 0;
  }
  .all-toggle {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    font-size: 0.88rem;
  }
  .channel-form {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
    padding: 1rem 1.25rem;
    max-width: 36rem;
  }
  .channel-form h2 {
    font-size: 1rem;
    margin: 0;
  }
  .channel-form label {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
    font-size: 0.85rem;
  }
  .actions,
  .row-actions {
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.86rem;
  }
  th,
  td {
    text-align: left;
    padding: 0.55rem 0.75rem;
    border-bottom: 1px solid var(--border-soft);
    vertical-align: top;
  }
  .strong {
    font-weight: 600;
  }
  .warning {
    color: var(--warning);
  }
  .muted {
    color: var(--text-faint);
  }
  .empty {
    color: var(--text-faint);
    text-align: center;
  }
  .recipients {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
    border: 1px solid var(--border-soft);
    border-radius: 8px;
    padding: 0.5rem 0.75rem;
  }
  .channel-form .choice {
    flex-direction: row;
    align-items: center;
    gap: 0.4rem;
  }
  .ok {
    color: var(--success, var(--text-muted));
  }
  .channels-panel,
  .system {
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }
  .tabs {
    display: flex;
    gap: 0.25rem;
    border-bottom: 1px solid var(--border-soft);
  }
  .tab {
    background: none;
    border: none;
    border-bottom: 2px solid transparent;
    padding: 0.5rem 0.9rem;
    font: inherit;
    color: var(--text-muted);
    cursor: pointer;
  }
  .tab[aria-selected='true'] {
    color: var(--text);
    border-bottom-color: var(--accent);
    font-weight: 600;
  }
  .system-switch {
    padding: 0.75rem 1.25rem;
  }
  .switch-row {
    display: flex;
    align-items: center;
    gap: 0.6rem;
    font-weight: 600;
  }
  .subhead {
    font-size: 1rem;
    margin: 0.5rem 0 0;
  }
  .subscriptions {
    padding: 0.75rem 1.25rem;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    max-width: 36rem;
  }
  .subscriptions fieldset {
    border: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
  }
  .subscriptions legend {
    font-weight: 600;
    margin-bottom: 0.3rem;
  }
  .subscriptions .choice {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    font-size: 0.88rem;
  }
  .badge {
    margin-left: 0.4rem;
    font-size: 0.72rem;
    font-weight: 600;
    padding: 0.05rem 0.4rem;
    border-radius: 999px;
    border: 1px solid var(--border-soft);
    color: var(--text-muted);
  }
</style>
