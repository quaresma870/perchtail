<script lang="ts">
  // The progress of a one-click server upgrade, for the session that asked
  // for it: on the Updates card while the updater prepares, then on the
  // maintenance page. Asks GET /system/upgrade every 2 seconds; while the
  // server doesn't answer, PerchTail is restarting. With `onlyIfAllowed`
  // (the maintenance page), it stays hidden when the server refuses this
  // session. Everything it says comes with the bundle, as there may be no
  // server to ask.
  import { createEventDispatcher, onDestroy, onMount } from 'svelte'
  import { api, ApiError } from '../api'
  import type { InstallMethod } from '../types'
  import {
    canCancel,
    didNotComeBackText,
    RESTARTING_TEXT,
    resultText,
    ROLLING_BACK_GUIDE,
    SERVER_GONE_MS,
    stepStates,
    type UpgradeAttempt,
    type UpgradeStatus,
  } from '../upgrade'

  export let onlyIfAllowed = false
  export let pollMs = 2000
  // Which log the "didn't come back" text points to: the install method the
  // server last answered, Docker until the first answer.
  let installMethod: InstallMethod = 'docker'

  const dispatch = createEventDispatcher<{ ended: UpgradeAttempt }>()

  let attempt: UpgradeAttempt | null = null
  let runningVersion = ''
  let refused = false
  let goneSince: number | null = null
  let gone = false
  let cancelling = false
  let error = ''
  let timer: ReturnType<typeof setTimeout> | null = null
  let ended = false

  function onBeforeUnload(event: BeforeUnloadEvent) {
    if (attempt && !attempt.done) {
      event.preventDefault()
      event.returnValue = ''
    }
  }

  function finish(done: UpgradeAttempt) {
    if (ended) return
    ended = true
    attempt = done
    dispatch('ended', done)
    // The frontend of the version that runs now.
    setTimeout(() => window.location.reload(), 4000)
  }

  async function poll() {
    timer = null
    try {
      const status = await api.get<UpgradeStatus>('/system/upgrade', { background: true })
      runningVersion = status.running_version
      installMethod = status.install_method
      goneSince = null
      gone = false
      if (status.attempt) {
        attempt = status.attempt
        if (status.attempt.done) {
          finish(status.attempt)
          return
        }
      } else if (attempt && status.last_result && status.last_result.to_version === attempt.version) {
        // The new version took over and finished the attempt.
        finish({
          ...attempt,
          done: true,
          result: status.last_result.result,
          reason: status.last_result.reason,
        })
        return
      } else if (!attempt) {
        refused = onlyIfAllowed
        return
      }
    } catch (err) {
      const refusal = err instanceof ApiError && (err.status === 401 || err.status === 403)
      if (!attempt && onlyIfAllowed) {
        refused = true
        return
      }
      if (refusal && !attempt) {
        error = err instanceof ApiError ? err.detail : 'Failed to load the upgrade'
        return
      }
      goneSince ??= Date.now()
      gone = Date.now() - goneSince > SERVER_GONE_MS
    }
    timer = setTimeout(poll, pollMs)
  }

  async function cancel() {
    cancelling = true
    error = ''
    try {
      await api.post('/system/upgrade/cancel')
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'The upgrade could not be cancelled'
    } finally {
      cancelling = false
    }
  }

  onMount(() => {
    window.addEventListener('beforeunload', onBeforeUnload)
    poll()
  })

  onDestroy(() => {
    window.removeEventListener('beforeunload', onBeforeUnload)
    if (timer) clearTimeout(timer)
  })

  $: rows = attempt ? stepStates(attempt) : []
  const MARKS: Record<string, string> = { pending: '·', running: '…', done: '✓', failed: '✗' }
  const STATE_LABELS: Record<string, string> = {
    pending: 'pending',
    running: 'in progress',
    done: 'done',
    failed: 'failed',
  }
</script>

{#if !refused && attempt}
  <section class="card upgrade-progress" aria-labelledby="upgrade-progress-title" data-testid="upgrade-progress">
    <h2 class="title" id="upgrade-progress-title">Upgrade to {attempt.version}</h2>
    <ol class="steps">
      {#each rows as row (row.id)}
        <li class="step {row.state}">
          <span class="mark" aria-hidden="true">{MARKS[row.state]}</span>
          {row.label}
          <span class="visually-hidden">: {STATE_LABELS[row.state]}</span>
        </li>
      {/each}
    </ol>
    <div role="status" aria-live="polite">
      {#if attempt.done}
        <p class="result {attempt.result === 'succeeded' ? 'ok' : 'warn'}" data-testid="upgrade-result">
          {resultText(attempt, runningVersion)}
        </p>
      {:else if gone}
        <p class="warn" data-testid="upgrade-gone">
          {didNotComeBackText(installMethod)}
          <a href={ROLLING_BACK_GUIDE}>Rolling back</a>
        </p>
      {:else if goneSince !== null}
        <p class="hint">{RESTARTING_TEXT}</p>
      {/if}
    </div>
    {#if error}
      <p class="error" role="alert">{error}</p>
    {/if}
    {#if canCancel(attempt)}
      <button type="button" class="btn btn-ghost" on:click={cancel} disabled={cancelling}>
        {cancelling ? 'Cancelling…' : 'Cancel'}
      </button>
    {/if}
  </section>
{/if}

<style>
  .upgrade-progress {
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
    padding: 1.1rem 1.5rem;
  }
  .title {
    font-size: 0.95rem;
    margin: 0;
    color: var(--text);
  }
  .steps {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
    font-size: 0.88rem;
  }
  .step {
    color: var(--text-muted);
  }
  .step.done {
    color: var(--text);
  }
  .step.running {
    color: var(--text);
    font-weight: 600;
  }
  .step.failed {
    color: var(--danger);
  }
  .mark {
    display: inline-block;
    width: 1.2rem;
  }
  .hint {
    font-size: 0.85rem;
    color: var(--text-muted);
    margin: 0;
  }
  .result,
  .warn {
    margin: 0;
    font-size: 0.88rem;
  }
  .warn {
    color: var(--warning);
  }
  .ok {
    color: var(--success, var(--text));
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
