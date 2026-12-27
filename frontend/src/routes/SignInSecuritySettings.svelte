<script lang="ts">
  import { api } from '../lib/api'
  import { currentUser, refreshCurrentUser } from '../lib/auth'
  import { CAPABILITY_LABELS, SCOPE_TYPE_LABELS } from '../lib/capabilities'
  import { confirmAction } from '../lib/confirm'
  import Modal from '../lib/components/Modal.svelte'
  import SystemSettingsPage from '../lib/components/SystemSettingsPage.svelte'
  import { formatUtc } from '../lib/grants'
  import {
    SAVE_FAILED,
    failureText,
    pickPolicy,
    policyChanged,
    saveSystemSettings,
    type PolicyFields,
  } from '../lib/system-settings-page'
  import type { SessionLimitAction, SystemSettings, TemporaryAccess } from '../lib/types'

  let saving = false
  let error = ''

  // Who must use MFA is a super admin's call, both ways (the server refuses
  // anyone else).
  let requireMfa = false
  const REQUIRE_MFA_LOCKED_HINT = 'Only a super admin can change it.'
  $: requireMfaLocked = !$currentUser?.is_super_admin
  // Password recovery by email: super admins only, and only while
  // email is set up and on and PUBLIC_BASE_URL is https (the server says why
  // not in password_reset_unavailable).
  let passwordResetEnabled = false
  let passwordResetUnavailable: string | null = null
  let passwordResetMinutesSaved = 30
  let passwordResetMinutesInput = '30'
  let passwordResetError = ''
  $: passwordResetLocked = !$currentUser?.is_super_admin

  // Password policy, saved together with one button.
  let savedPolicy: PolicyFields | null = null
  let policyDraft: PolicyFields | null = null
  let policySaving = false
  let policyError = ''
  $: policyDirty = policyChanged(savedPolicy, policyDraft)

  // Sessions: how long an unused one lasts (0 = no limit, else 5 to 720
  // minutes), and, for a super admin, ending every other one.
  let idleSaved = 60
  let idleInput = '60'
  let idleError = ''
  let endedMessage = ''
  // How long a session lasts from its sign-in (1 to 720 hours):
  // SESSION_TTL_HOURS until a value is saved here. Only a super admin can
  // lengthen it; shortening it shortens the running sessions too.
  let lifetimeSaved = 12
  let lifetimeInput = '12'
  let lifetimeSource: SystemSettings['session_lifetime_source'] = 'environment'
  let lifetimeError = ''
  // The most sessions per user (0 = no limit, up to 100) and what a sign-in
  // past it does. Only a super admin can loosen either.
  let maxSessionsSaved = 0
  let maxSessionsInput = '0'
  let limitActionSaved: SessionLimitAction = 'end_oldest'
  let limitAction: SessionLimitAction = 'end_oldest'
  let limitError = ''
  // The sign-in banner: plain text, super admins only.
  let bannerSaved = ''
  let bannerInput = ''
  let bannerError = ''
  const BANNER_MAX = 2000
  $: bannerLocked = !$currentUser?.is_super_admin
  // Words no password may contain, one per line.
  let wordsSaved = ''
  let wordsInput = ''
  let wordsError = ''

  // Temporary access: whether it can be given, a super admin's call
  // both ways, and the longest an admin may give (1 to 2160 hours). Turning
  // it off with temporary access running asks which of it to revoke at once.
  let temporaryEnabled = false
  let maxHoursSaved = 168
  let maxHoursInput = '168'
  let temporaryError = ''
  let running: TemporaryAccess[] = []
  let revokeIds = new Set<number>()
  let disabling = false
  $: temporaryLocked = !$currentUser?.is_super_admin

  function applyTemporary(settings: SystemSettings) {
    temporaryEnabled = settings.temporary_access_enabled
    maxHoursSaved = settings.temporary_access_max_hours
    maxHoursInput = String(settings.temporary_access_max_hours)
  }

  async function patchTemporary(patch: Partial<SystemSettings> & { revoke_temporary_grant_ids?: number[] }) {
    saving = true
    temporaryError = ''
    try {
      applyTemporary(await saveSystemSettings(patch as Partial<SystemSettings>))
      return true
    } catch (err) {
      temporaryError = failureText(err, 'Failed to update temporary access')
      return false
    } finally {
      saving = false
    }
  }

  async function toggleTemporary(event: Event) {
    const input = event.currentTarget as HTMLInputElement
    if (!temporaryEnabled) {
      if (!(await patchTemporary({ temporary_access_enabled: true }))) input.checked = temporaryEnabled
      return
    }
    // Turning it off: the temporary access running, to pick what to revoke.
    input.checked = true
    temporaryError = ''
    try {
      running = await api.get<TemporaryAccess[]>('/temporary-access')
    } catch (err) {
      temporaryError = failureText(err, 'Failed to read the temporary access running')
      return
    }
    if (running.length === 0) {
      await patchTemporary({ temporary_access_enabled: false })
      return
    }
    revokeIds = new Set(running.map((grant) => grant.id))
    disabling = true
  }

  function toggleRevoke(id: number) {
    const next = new Set(revokeIds)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    revokeIds = next
  }

  async function confirmDisable() {
    const ids = running.filter((grant) => revokeIds.has(grant.id)).map((grant) => grant.id)
    if (await patchTemporary({ temporary_access_enabled: false, revoke_temporary_grant_ids: ids })) {
      disabling = false
    }
  }

  function saveMaxHours() {
    const parsed = Number(maxHoursInput)
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 2160) {
      temporaryError = 'Enter a whole number of hours from 1 to 2160.'
      return
    }
    patchTemporary({ temporary_access_max_hours: parsed })
  }

  const holderText = (grant: TemporaryAccess) =>
    grant.group_id !== null
      ? `Group ${grant.holder_name ?? `#${grant.group_id}`}`
      : (grant.holder_name ?? `User #${grant.user_id}`)

  function apply(settings: SystemSettings) {
    applyTemporary(settings)
    idleSaved = settings.session_idle_minutes
    idleInput = String(settings.session_idle_minutes)
    applySessions(settings)
    wordsSaved = settings.password_context_words.join('\n')
    wordsInput = wordsSaved
    requireMfa = settings.require_mfa_local_accounts
    applyPasswordReset(settings)
    savedPolicy = pickPolicy(settings)
    policyDraft = { ...savedPolicy }
  }

  async function toggleRequireMfa(event: Event) {
    const input = event.currentTarget as HTMLInputElement
    const next = !requireMfa
    saving = true
    error = ''
    try {
      const settings = await saveSystemSettings({ require_mfa_local_accounts: next })
      requireMfa = settings.require_mfa_local_accounts
      // Turning it on may cover this account too.
      await refreshCurrentUser()
    } catch (err) {
      input.checked = requireMfa
      error = failureText(err, SAVE_FAILED)
    } finally {
      saving = false
    }
  }

  function applyPasswordReset(settings: SystemSettings) {
    passwordResetEnabled = settings.password_reset_enabled
    passwordResetUnavailable = settings.password_reset_unavailable
    passwordResetMinutesSaved = settings.password_reset_minutes
    passwordResetMinutesInput = String(settings.password_reset_minutes)
  }

  async function patchPasswordReset(patch: Partial<SystemSettings>, input?: HTMLInputElement) {
    saving = true
    passwordResetError = ''
    try {
      applyPasswordReset(await saveSystemSettings(patch))
    } catch (err) {
      if (input) input.checked = passwordResetEnabled
      passwordResetError = failureText(err, 'Failed to update password recovery')
    } finally {
      saving = false
    }
  }

  function savePasswordResetMinutes() {
    const parsed = Number(passwordResetMinutesInput)
    if (!Number.isInteger(parsed) || parsed < 5 || parsed > 60) {
      passwordResetError = 'Enter a whole number of minutes from 5 to 60.'
      return
    }
    patchPasswordReset({ password_reset_minutes: parsed })
  }

  async function saveIdle() {
    const parsed = Number(idleInput)
    if (!Number.isInteger(parsed) || parsed < 0 || parsed > 720 || (parsed > 0 && parsed < 5)) {
      idleError = 'Enter 0 for no limit, or a whole number of minutes from 5 to 720.'
      return
    }
    idleError = ''
    saving = true
    try {
      const settings = await saveSystemSettings({ session_idle_minutes: parsed })
      idleSaved = settings.session_idle_minutes
      idleInput = String(idleSaved)
    } catch (err) {
      idleError = failureText(err, 'Failed to update the session timeout')
    } finally {
      saving = false
    }
  }

  // Each save takes back only its own fields, so what is being typed in
  // another field isn't lost.
  function applyLifetime(settings: SystemSettings) {
    lifetimeSaved = settings.session_lifetime_hours
    lifetimeInput = String(settings.session_lifetime_hours)
    lifetimeSource = settings.session_lifetime_source
  }

  function applyLimit(settings: SystemSettings) {
    maxSessionsSaved = settings.session_max_per_user
    maxSessionsInput = String(settings.session_max_per_user)
    limitActionSaved = settings.session_limit_action
    limitAction = settings.session_limit_action
  }

  function applyBanner(settings: SystemSettings) {
    bannerSaved = settings.signin_banner_text
    bannerInput = settings.signin_banner_text
  }

  function applySessions(settings: SystemSettings) {
    applyLifetime(settings)
    applyLimit(settings)
    applyBanner(settings)
  }

  async function saveLifetime() {
    const parsed = Number(lifetimeInput)
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 720) {
      lifetimeError = 'Enter a whole number of hours from 1 to 720.'
      return
    }
    lifetimeError = ''
    saving = true
    try {
      applyLifetime(await saveSystemSettings({ session_lifetime_hours: parsed }))
    } catch (err) {
      lifetimeError = failureText(err, 'Failed to update how long sessions last')
    } finally {
      saving = false
    }
  }

  async function saveLimit() {
    const parsed = Number(maxSessionsInput)
    if (!Number.isInteger(parsed) || parsed < 0 || parsed > 100) {
      limitError = 'Enter 0 for no limit, or a whole number of sessions from 1 to 100.'
      return
    }
    limitError = ''
    saving = true
    try {
      applyLimit(
        await saveSystemSettings({ session_max_per_user: parsed, session_limit_action: limitAction }),
      )
    } catch (err) {
      limitError = failureText(err, 'Failed to update the most sessions per user')
    } finally {
      saving = false
    }
  }

  async function saveBanner() {
    bannerError = ''
    saving = true
    try {
      applyBanner(await saveSystemSettings({ signin_banner_text: bannerInput }))
    } catch (err) {
      bannerError = failureText(err, 'Failed to update the sign-in banner')
    } finally {
      saving = false
    }
  }

  async function endEveryOtherSession() {
    const ok = await confirmAction({
      title: 'End every other session',
      message:
        'Everyone signed in, on every device, is signed out and must sign in again. Your own session stays.',
      confirmLabel: 'End sessions',
      danger: true,
    })
    if (!ok) return
    endedMessage = ''
    error = ''
    try {
      const { count } = await api.post<{ count: number }>('/users/sessions/revoke-all', {})
      endedMessage = count === 1 ? '1 session ended.' : `${count} sessions ended.`
    } catch (err) {
      error = failureText(err, 'Failed to end the sessions')
    }
  }

  async function saveWords() {
    const words = wordsInput
      .split('\n')
      .map((word) => word.trim())
      .filter(Boolean)
    wordsError = ''
    saving = true
    try {
      const settings = await saveSystemSettings({ password_context_words: words })
      wordsSaved = settings.password_context_words.join('\n')
      wordsInput = wordsSaved
    } catch (err) {
      wordsError = failureText(err, 'Failed to update the words')
    } finally {
      saving = false
    }
  }

  async function savePolicy() {
    if (!policyDraft) return
    policyError = ''
    policySaving = true
    try {
      savedPolicy = pickPolicy(await saveSystemSettings(policyDraft))
      policyDraft = { ...savedPolicy }
    } catch (err) {
      policyError = failureText(err, 'Failed to update the password policy')
    } finally {
      policySaving = false
    }
  }
</script>

<SystemSettingsPage title="Sign-in security" {apply} {error} warningPage="sign-in-security">
  <section class="card">
    <h2 class="section-title">Sessions</h2>
    <div class="setting-row column">
      <div>
        <div class="setting-name">End unused sessions after</div>
        <p class="hint">
          A session nobody used for this long ends, and its user signs in again. Any request counts
          as use, a running Tail included. 0 keeps sessions until they expire.
        </p>
      </div>
      {#if idleError}
        <p class="error">{idleError}</p>
      {/if}
      <div class="interval-row">
        <input
          class="input interval-input"
          type="number"
          min="0"
          max="720"
          step="1"
          aria-label="End unused sessions after, in minutes"
          bind:value={idleInput}
        />
        <span class="hint">minutes</span>
        <button
          type="button"
          class="btn btn-ghost"
          on:click={saveIdle}
          disabled={saving || Number(idleInput) === idleSaved}
        >
          Save
        </button>
      </div>
    </div>
    <div class="setting-row column">
      <div>
        <div class="setting-name">Sessions last</div>
        <p class="hint">
          From sign-in, whatever the activity, 1 to 720 hours.
          {#if lifetimeSource === 'environment'}
            Until a value is saved here, SESSION_TTL_HOURS decides it.
          {/if}
          Shortening it also shortens the sessions already open. Only a super admin can lengthen it.
        </p>
      </div>
      {#if lifetimeError}
        <p class="error">{lifetimeError}</p>
      {/if}
      <div class="interval-row">
        <input
          class="input interval-input"
          type="number"
          min="1"
          max="720"
          step="1"
          aria-label="Sessions last, in hours"
          bind:value={lifetimeInput}
        />
        <span class="hint">hours</span>
        <button
          type="button"
          class="btn btn-ghost"
          on:click={saveLifetime}
          disabled={saving ||
            (Number(lifetimeInput) === lifetimeSaved && lifetimeSource === 'setting')}
        >
          Save
        </button>
      </div>
    </div>
    <div class="setting-row column">
      <div>
        <div class="setting-name">Most sessions per user</div>
        <p class="hint">
          How many sessions one account may have at once, on every device; 0 for no limit, up to
          100. Lowering it doesn't end the sessions already open. Only a super admin can raise it,
          turn it off, or have the oldest session end instead of refusing.
        </p>
      </div>
      {#if limitError}
        <p class="error">{limitError}</p>
      {/if}
      <div class="interval-row">
        <input
          class="input interval-input"
          type="number"
          min="0"
          max="100"
          step="1"
          aria-label="Most sessions per user"
          bind:value={maxSessionsInput}
        />
        <span class="hint">sessions</span>
      </div>
      <label class="limit-action">
        At the most, a new sign-in
        <select class="input" bind:value={limitAction}>
          <option value="end_oldest">ends the session used longest ago</option>
          <option value="refuse">is refused</option>
        </select>
      </label>
      <button
        type="button"
        class="btn btn-ghost"
        on:click={saveLimit}
        disabled={saving ||
          (Number(maxSessionsInput) === maxSessionsSaved && limitAction === limitActionSaved)}
      >
        Save
      </button>
    </div>
    {#if $currentUser?.is_super_admin}
      <div class="setting-row column">
        <div>
          <div class="setting-name">End every other session</div>
          <p class="hint">Signs out everyone, on every device, except you. Super admins only.</p>
          {#if endedMessage}
            <p class="hint" role="status">{endedMessage}</p>
          {/if}
        </div>
        <button type="button" class="btn btn-ghost" on:click={endEveryOtherSession}>
          End every other session
        </button>
      </div>
    {/if}
  </section>

  <section class="card">
    <h2 class="section-title">Sign-in banner</h2>
    <div class="setting-row column">
      <div>
        <p class="hint">
          Shown on the sign-in page above the form, as plain text: a notice about who may use the
          system, for example. Up to {BANNER_MAX} characters; line breaks are kept, nothing else is
          formatted. Empty, there is no banner. Only a super admin can change it.
        </p>
      </div>
      {#if bannerError}
        <p class="error">{bannerError}</p>
      {/if}
      <textarea
        class="input banner-input"
        rows="4"
        maxlength={BANNER_MAX}
        aria-label="Sign-in banner"
        bind:value={bannerInput}
        disabled={bannerLocked}
        title={bannerLocked ? REQUIRE_MFA_LOCKED_HINT : undefined}
      ></textarea>
      <button
        type="button"
        class="btn btn-ghost"
        on:click={saveBanner}
        disabled={saving || bannerLocked || bannerInput.trim() === bannerSaved}
      >
        Save banner
      </button>
    </div>
  </section>

  <section class="card">
    <h2 class="section-title">Two-factor authentication</h2>
    <div class="setting-row">
      <div>
        <div class="setting-name">Require MFA for local accounts</div>
        <p class="hint">
          Super admins and roles with any global capability must always use two-factor
          authentication. This asks every other local account for it too; SSO accounts use their
          identity provider's. Anyone covered without it can only set it up until they do. Only
          a super admin can change it.
        </p>
      </div>
      <label class="switch" title={requireMfaLocked ? REQUIRE_MFA_LOCKED_HINT : undefined}>
        <input
          type="checkbox"
          id="setting-require-mfa-local-accounts"
          aria-label="Require MFA for local accounts"
          checked={requireMfa}
          disabled={saving || requireMfaLocked}
          on:change={toggleRequireMfa}
        />
        <span class="switch-track"></span>
      </label>
    </div>
  </section>

  <section class="card">
    <h2 class="section-title">Password recovery</h2>
    <div class="setting-row">
      <div>
        <div class="setting-name">Password recovery by email</div>
        <p class="hint">
          Shows <strong>Forgot password?</strong> on the sign-in page: users of local accounts get
          a link by email to choose a new password, which signs them out everywhere. Super admins,
          roles with any global capability, SSO accounts and accounts without an email can't use
          it. Needs email under Settings → Email and an https PUBLIC_BASE_URL. Only a super admin
          can change it.
        </p>
        {#if passwordResetUnavailable}
          <p class="warning" role="status">
            {passwordResetEnabled ? "It's on but doesn't work now: " : 'Unavailable: '}
            {passwordResetUnavailable}.
          </p>
        {/if}
      </div>
      <label class="switch" title={passwordResetLocked ? REQUIRE_MFA_LOCKED_HINT : undefined}>
        <input
          type="checkbox"
          aria-label="Password recovery by email"
          checked={passwordResetEnabled}
          disabled={saving ||
            passwordResetLocked ||
            (!passwordResetEnabled && passwordResetUnavailable !== null)}
          on:change={(e) =>
            patchPasswordReset({ password_reset_enabled: !passwordResetEnabled }, e.currentTarget)}
        />
        <span class="switch-track"></span>
      </label>
    </div>
    <div class="setting-row column">
      <div>
        <div class="setting-name">Links work for</div>
        <p class="hint">How long a reset link works after it's sent, from 5 to 60 minutes.</p>
      </div>
      {#if passwordResetError}
        <p class="error">{passwordResetError}</p>
      {/if}
      <div class="interval-row">
        <input
          class="input interval-input"
          type="number"
          min="5"
          max="60"
          step="1"
          aria-label="Reset links work for, in minutes"
          bind:value={passwordResetMinutesInput}
          disabled={passwordResetLocked}
        />
        <span class="hint">minutes</span>
        <button
          type="button"
          class="btn btn-ghost"
          on:click={savePasswordResetMinutes}
          disabled={saving ||
            passwordResetLocked ||
            Number(passwordResetMinutesInput) === passwordResetMinutesSaved}
        >
          Save
        </button>
      </div>
    </div>
  </section>

  {#if policyDraft}
    <div class="card">
      <div class="setting-row column">
        <div>
          <div class="setting-name">Password policy</div>
          <p class="hint">
            For local accounts, checked whenever a password is set: a user's own change, the
            change at first login, and temporary passwords an admin sets. Existing passwords are
            checked at their next change. The defaults follow NIST SP 800-63B: length first,
            no composition rules or expiry.
          </p>
        </div>
        <div class="policy-grid">
          <label for="policy-min">Minimum length</label>
          <input
            id="policy-min"
            class="input policy-input"
            type="number"
            min="8"
            max="1024"
            bind:value={policyDraft.password_min_length}
          />
          <label for="policy-max">Maximum length</label>
          <input
            id="policy-max"
            class="input policy-input"
            type="number"
            min="64"
            max="1024"
            bind:value={policyDraft.password_max_length}
          />
          <label for="policy-classes">Character classes required</label>
          <select
            id="policy-classes"
            class="input policy-input"
            bind:value={policyDraft.password_required_classes}
          >
            <option value={0}>off</option>
            <option value={1}>1 of 4</option>
            <option value={2}>2 of 4</option>
            <option value={3}>3 of 4</option>
            <option value={4}>all 4</option>
          </select>
          <label for="policy-history">Don't reuse the last N passwords (0 = off)</label>
          <input
            id="policy-history"
            class="input policy-input"
            type="number"
            min="0"
            max="24"
            bind:value={policyDraft.password_history}
          />
          <label for="policy-age">Expire after N days (0 = never)</label>
          <input
            id="policy-age"
            class="input policy-input"
            type="number"
            min="0"
            max="3650"
            bind:value={policyDraft.password_max_age_days}
          />
        </div>
        <label class="check">
          <input type="checkbox" bind:checked={policyDraft.password_reject_simple} />
          Reject passwords that are too simple (repeats, sequences, keyboard runs, the username)
        </label>
        <label class="check">
          <input type="checkbox" bind:checked={policyDraft.password_reject_personal} />
          Reject passwords containing the username, email or name
        </label>
        {#if policyError}
          <p class="error">{policyError}</p>
        {/if}
        <button
          type="button"
          class="btn btn-ghost"
          on:click={savePolicy}
          disabled={policySaving || !policyDirty}
        >
          {policySaving ? 'Saving…' : 'Save policy'}
        </button>
      </div>
    </div>
  {/if}

  <section class="card">
    <h2 class="section-title">Words passwords can't contain</h2>
    <div class="setting-row column">
      <div>
        <p class="hint">
          One per line, 3 to 64 characters each, up to 50: your organization's name, for example. A
          new password containing one, in any case, is refused, and so is one containing
          "perchtail".
        </p>
      </div>
      {#if wordsError}
        <p class="error">{wordsError}</p>
      {/if}
      <textarea
        class="input words-input"
        rows="4"
        aria-label="Words passwords can't contain, one per line"
        bind:value={wordsInput}
      ></textarea>
      <button
        type="button"
        class="btn btn-ghost"
        on:click={saveWords}
        disabled={saving || wordsInput.trim() === wordsSaved.trim()}
      >
        Save words
      </button>
    </div>
  </section>

  <section class="card">
    <h2 class="section-title">Temporary access</h2>
    <div class="setting-row">
      <div>
        <div class="setting-name">Allow temporary access</div>
        <p class="hint">
          Lets administrators with Manage users give a user or a group access to a customer, folder
          or source until a set time, with a reason (Settings → Temporary access). Turning it off,
          you pick which of the temporary access still running to revoke at once; the rest runs to
          its end. Only a super admin can change it.
        </p>
      </div>
      <label class="switch" title={temporaryLocked ? REQUIRE_MFA_LOCKED_HINT : undefined}>
        <input
          type="checkbox"
          aria-label="Allow temporary access"
          checked={temporaryEnabled}
          disabled={saving || temporaryLocked}
          on:change={toggleTemporary}
        />
        <span class="switch-track"></span>
      </label>
    </div>
    <div class="setting-row column">
      <div>
        <div class="setting-name">Longest temporary access</div>
        <p class="hint">
          How far ahead the end of temporary access can be, from 1 to 2160 hours (90 days). Lowering
          it doesn't shorten temporary access already given.
        </p>
      </div>
      {#if temporaryError}
        <p class="error">{temporaryError}</p>
      {/if}
      <div class="interval-row">
        <input
          class="input interval-input"
          type="number"
          min="1"
          max="2160"
          step="1"
          aria-label="Longest temporary access, in hours"
          bind:value={maxHoursInput}
        />
        <span class="hint">hours</span>
        <button
          type="button"
          class="btn btn-ghost"
          on:click={saveMaxHours}
          disabled={saving || Number(maxHoursInput) === maxHoursSaved}
        >
          Save
        </button>
      </div>
    </div>
  </section>
</SystemSettingsPage>

{#if disabling}
  <Modal title="Turn off temporary access" wide on:close={() => (disabling = false)}>
    <p class="hint">
      Temporary access is still running. The ones ticked are revoked now; the others keep giving
      access until they end, and can still be revoked from Settings → Temporary access.
    </p>
    <div class="select-row">
      <button class="btn btn-ghost btn-sm" type="button" on:click={() => (revokeIds = new Set(running.map((g) => g.id)))}
        >Select all</button
      >
      <button class="btn btn-ghost btn-sm" type="button" on:click={() => (revokeIds = new Set())}>Select none</button>
      <span class="hint">{revokeIds.size} of {running.length} to revoke</span>
    </div>
    <table class="running">
      <thead>
        <tr>
          <th><span class="visually-hidden">Revoke</span></th>
          <th>Given to</th>
          <th>Scope</th>
          <th>Capabilities</th>
          <th>Ends</th>
          <th>Reason</th>
        </tr>
      </thead>
      <tbody>
        {#each running as grant (grant.id)}
          <tr>
            <td>
              <input
                type="checkbox"
                aria-label="Revoke the temporary access of {holderText(grant)} to {grant.scope_name ??
                  `#${grant.scope_id}`}"
                checked={revokeIds.has(grant.id)}
                on:change={() => toggleRevoke(grant.id)}
              />
            </td>
            <td>{holderText(grant)}</td>
            <td>{SCOPE_TYPE_LABELS[grant.scope_type]} {grant.scope_name ?? `#${grant.scope_id}`}</td>
            <td>{grant.capabilities.map((cap) => CAPABILITY_LABELS[cap]).join(', ')}</td>
            <td class="nowrap">{formatUtc(grant.expires_at)}</td>
            <td class="reason">{grant.reason}</td>
          </tr>
        {/each}
      </tbody>
    </table>
    {#if temporaryError}
      <p class="error" role="alert">{temporaryError}</p>
    {/if}
    <svelte:fragment slot="footer">
      <button class="btn btn-ghost" type="button" on:click={() => (disabling = false)}>Cancel</button>
      <button class="btn btn-danger" type="button" disabled={saving} on:click={confirmDisable}>
        Turn off{revokeIds.size > 0 ? ` and revoke ${revokeIds.size}` : ''}
      </button>
    </svelte:fragment>
  </Modal>
{/if}

<style>
  .policy-grid {
    display: grid;
    grid-template-columns: 1fr 7rem;
    gap: 0.5rem 1rem;
    align-items: center;
    font-size: 0.86rem;
    color: var(--text);
    width: 100%;
  }
  .policy-input {
    width: 7rem;
  }
  .words-input,
  .banner-input {
    width: 100%;
    max-width: 28rem;
    font-family: inherit;
  }
  .limit-action {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5rem;
    font-size: 0.86rem;
    color: var(--text);
  }
  /* As on the page (app.css, .settings-blocks), for the popup outside it. */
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
  .select-row {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    flex-wrap: wrap;
  }
  .running {
    width: 100%;
    border-collapse: collapse;
  }
  .running th,
  .running td {
    text-align: left;
    padding: 0.4rem 0.5rem;
    font-size: 0.82rem;
    border-bottom: 1px solid var(--border-soft);
    vertical-align: top;
  }
  .running th {
    color: var(--text-faint);
    font-size: 0.68rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    font-weight: 600;
  }
  .nowrap {
    white-space: nowrap;
  }
  .reason {
    overflow-wrap: anywhere;
  }
  .visually-hidden {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
    white-space: nowrap;
  }
  .check {
    display: flex;
    gap: 0.5rem;
    align-items: flex-start;
    font-size: 0.86rem;
    color: var(--text);
  }
</style>
