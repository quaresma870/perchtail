<script lang="ts">
  import { onMount } from 'svelte'
  import { push } from 'svelte-spa-router'
  import { login } from '../lib/auth'
  import { api, ApiError } from '../lib/api'
  import { loginNotice } from '../lib/login-notice'
  import type { LoginOptions, SSOStatus } from '../lib/types'
  import { maintenanceActive } from '../lib/maintenance'
  import Maintenance from './Maintenance.svelte'

  // During maintenance nobody signs in: the page says so instead of showing
  // the form (app/maintenance.py refuses every sign-in).

  let username = ''
  let password = ''
  let mfaCode = ''
  let error = ''
  let submitting = false
  let sso: SSOStatus = { enabled: false, name: null }
  // "Forgot password?": only when recovery by email is on and ready.
  let passwordReset = false
  // Shown once, e.g. after a password reset.
  let notice = ''
  // The sign-in banner a super admin set (Settings -> Sign-in security):
  // plain text, never HTML.
  let banner: string | null = null
  // As the server words it for a local sign-in (session_limit_reached); an
  // SSO sign-in refused for it comes back with sso_error=session_limit.
  const SESSION_LIMIT_MESSAGE =
    'You already have the most sessions allowed. Sign out of one of them, or wait for it to end.'
  // Set once the password step succeeds but the account needs a second
  // factor -- switches the form to asking for the TOTP/backup code instead
  // of restarting from username/password (see lib/auth.ts's login()).
  let awaitingMfaCode = false

  onMount(async () => {
    const ssoError = new URLSearchParams(window.location.hash.split('?')[1] ?? '').get('sso_error')
    if (ssoError === 'session_limit') {
      error = SESSION_LIMIT_MESSAGE
    } else if (ssoError) {
      error = 'SSO sign-in failed — please try again or use your local account.'
    }
    notice = $loginNotice
    loginNotice.set('')
    const [ssoStatus, options] = await Promise.all([
      api.get<SSOStatus>('/auth/sso/status').catch(() => ({ enabled: false, name: null })),
      api
        .get<LoginOptions>('/auth/login-options')
        .catch((): LoginOptions => ({ password_reset: false, signin_banner: null })),
    ])
    sso = ssoStatus
    passwordReset = options.password_reset
    banner = options.signin_banner || null
  })

  async function handleSubmit() {
    error = ''
    submitting = true
    try {
      await login(username, password, awaitingMfaCode ? mfaCode : undefined)
      push('/viewer')
    } catch (err) {
      if (err instanceof ApiError && err.errorCode === 'mfa_required') {
        awaitingMfaCode = true
      } else if (err instanceof ApiError && err.errorCode === 'mfa_invalid_code') {
        awaitingMfaCode = true
        mfaCode = ''
        error = err.detail
      } else {
        error = err instanceof ApiError ? err.detail : 'Login failed'
      }
    } finally {
      submitting = false
    }
  }

  function backToPassword() {
    awaitingMfaCode = false
    mfaCode = ''
    error = ''
  }

  function autofocus(node: HTMLElement) {
    node.focus()
  }
</script>

{#if $maintenanceActive}
  <Maintenance />
{:else}
<div class="login-page">
  <form class="card" on:submit|preventDefault={handleSubmit}>
    <div class="brand">
      <img src="/favicon.svg" alt="" width="40" height="40" />
      <h1>PerchTail</h1>
    </div>
    {#if banner}
      <section class="banner" aria-label="Sign-in notice">{banner}</section>
    {/if}
    {#if awaitingMfaCode}
      <p class="hint">Enter the 6-digit code from your authenticator app, or a backup code.</p>
      <label>
        Authentication code
        <input
          class="input"
          type="text"
          bind:value={mfaCode}
          autocomplete="one-time-code"
          inputmode="numeric"
          use:autofocus
          required
        />
      </label>
      {#if error}
        <p class="error">{error}</p>
      {/if}
      <button class="btn btn-primary" type="submit" disabled={submitting}>
        {submitting ? 'Verifying…' : 'Verify'}
      </button>
      <button class="btn btn-ghost" type="button" on:click={backToPassword}>
        Back
      </button>
    {:else}
      {#if notice}
        <p class="notice" role="status">{notice}</p>
      {/if}
      <label>
        Username
        <input class="input" type="text" bind:value={username} autocomplete="username" required />
      </label>
      <label>
        Password
        <input
          class="input"
          type="password"
          bind:value={password}
          autocomplete="current-password"
          required
        />
      </label>
      {#if error}
        <p class="error">{error}</p>
      {/if}
      <button class="btn btn-primary" type="submit" disabled={submitting}>
        {submitting ? 'Signing in…' : 'Sign in'}
      </button>
      {#if passwordReset}
        <a class="forgot" href="#/forgot-password">Forgot password?</a>
      {/if}

      {#if sso.enabled}
        <div class="divider"><span>or</span></div>
        <a class="btn btn-ghost sso-btn" href="/auth/sso/login">
          Sign in with {sso.name}
        </a>
      {/if}
    {/if}
  </form>
</div>
{/if}

<style>
  .login-page {
    display: flex;
    align-items: center;
    justify-content: center;
    min-height: 100vh;
    background: var(--bg);
    background-image: radial-gradient(circle at 50% 0%, #1b1f30 0%, var(--bg) 60%);
  }
  form {
    padding: 2.25rem 2.25rem;
    width: 340px;
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }
  .brand {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 0.6rem;
    margin-bottom: 0.25rem;
  }
  h1 {
    margin: 0;
    font-size: 1.3rem;
    color: var(--text);
  }
  label {
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
    font-size: 0.85rem;
    color: var(--text-muted);
  }
  input {
    width: 100%;
  }
  button {
    margin-top: 0.4rem;
    padding: 0.65rem;
  }
  .error {
    color: var(--danger);
    font-size: 0.85rem;
    margin: 0;
  }
  .notice {
    color: var(--success);
    font-size: 0.85rem;
    margin: 0;
  }
  .banner {
    white-space: pre-line;
    overflow-wrap: anywhere;
    margin: 0;
    padding: 0.7rem 0.8rem;
    border: 1px solid var(--border-soft);
    border-radius: 6px;
    background: var(--bg-elevated-2);
    color: var(--text);
    font-size: 0.82rem;
    line-height: 1.45;
  }
  .forgot {
    align-self: center;
    font-size: 0.82rem;
    color: var(--accent-hover);
  }
  .hint {
    color: var(--text-faint);
    font-size: 0.8rem;
    margin: -0.4rem 0 0;
    line-height: 1.4;
  }
  .divider {
    display: flex;
    align-items: center;
    gap: 0.6rem;
    color: var(--text-faint);
    font-size: 0.78rem;
    margin: 0.2rem 0;
  }
  .divider::before,
  .divider::after {
    content: '';
    flex: 1;
    height: 1px;
    background: var(--border-soft);
  }
  .sso-btn {
    text-align: center;
    text-decoration: none;
    padding: 0.65rem;
  }
</style>
