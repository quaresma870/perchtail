<script lang="ts">
  import SettingsIcon from './SettingsIcon.svelte'
  import { currentUser } from '../auth'
  import { helpAvailable, openHelp } from '../help'
  import { isCritical, warningAction, type WarningPage } from '../system-warnings'
  import type { SystemWarning } from '../types'

  // One setup warning (GET /system-settings/warnings): its message, its
  // advice and a button that opens its help section in the help panel, or
  // on the page of the setting it is about, goes to that setting. The help
  // button shows only when the user may read that section.
  export let warning: SystemWarning
  export let page: WarningPage

  $: critical = isCritical(warning.code)
  $: action = warningAction(warning, page, $currentUser)
  let helpReadable = false
  $: if (action?.kind === 'help') {
    const help = action.help
    helpAvailable(help).then((ok) => {
      if (action?.kind === 'help' && action.help === help) helpReadable = ok
    })
  } else {
    helpReadable = false
  }

  function goToSetting(elementId: string) {
    const target = document.getElementById(elementId)
    if (!target) return
    target.scrollIntoView({ block: 'center', behavior: 'smooth' })
    target.focus({ preventScroll: true })
  }

  function act() {
    if (!action) return
    if (action.kind === 'setting') goToSetting(action.elementId)
    else openHelp(action.help)
  }
</script>

<!-- A static region, not a live one: the warning is there when the page
     opens, so screen readers find it in the page instead of interrupting. -->
<section
  class="system-warning"
  class:critical
  aria-label={critical ? 'Critical warning' : 'Warning'}
  data-testid={`system-warning-${warning.code}`}
>
  <span class="icon">
    <SettingsIcon name={critical ? 'shield-exclamation' : 'alert-triangle'} />
  </span>
  <div class="text">
    <strong>{warning.message}</strong>
    <span class="advice">{warning.advice}</span>
  </div>
  {#if action && (action.kind === 'setting' || helpReadable)}
    <button type="button" class="btn btn-ghost action" on:click={act}>{action.label}</button>
  {/if}
</section>

<style>
  .system-warning {
    display: flex;
    align-items: center;
    gap: 0.75rem;
    padding: 0.6rem 0.85rem;
    border: 1px solid var(--warning-border);
    border-left-width: 3px;
    border-radius: var(--radius);
    background: var(--warning-soft);
    color: var(--text);
    font-size: 0.86rem;
  }
  .system-warning.critical {
    border-color: var(--danger-border);
    background: var(--danger-soft);
  }
  .icon {
    display: flex;
    flex: none;
    color: var(--warning);
  }
  .critical .icon {
    color: var(--danger);
  }
  .text {
    flex: 1 1 auto;
    min-width: 0;
  }
  .text strong {
    margin-right: 0.4rem;
  }
  .advice {
    color: var(--text-muted);
  }
  .action {
    flex: none;
    white-space: nowrap;
  }
  @media (max-width: 599.98px) {
    .system-warning {
      flex-wrap: wrap;
    }
    .action {
      margin-left: auto;
    }
  }
</style>
