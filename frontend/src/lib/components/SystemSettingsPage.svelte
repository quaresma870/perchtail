<script lang="ts">
  import { onMount } from 'svelte'
  import SettingsLayout from './SettingsLayout.svelte'
  import SettingsHelpButton from './SettingsHelpButton.svelte'
  import SystemWarningBanner from './SystemWarningBanner.svelte'
  import { LOAD_FAILED, failureText, loadSystemSettings } from '../system-settings-page'
  import { loadWarningsFor, type WarningPage } from '../system-warnings'
  import type { SystemSettings, SystemWarning } from '../types'

  // One page of system settings: the Settings sidebar, the title with its
  // Help button, the setup warnings this page shows (lib/system-warnings.ts),
  // and the page's cards once /system-settings has loaded and `apply` has
  // taken what the page shows from it.
  export let title: string
  export let apply: (settings: SystemSettings) => void
  // A refused change that belongs to no single row.
  export let error = ''
  // Which page this is, for the warnings it shows.
  export let warningPage: WarningPage = 'system-settings'

  let loading = true
  let loadError = ''
  let warnings: SystemWarning[] = []

  onMount(async () => {
    try {
      apply(await loadSystemSettings())
    } catch (err) {
      loadError = failureText(err, LOAD_FAILED)
    } finally {
      loading = false
    }
    warnings = await loadWarningsFor(warningPage)
  })
</script>

<SettingsLayout>
  <div class="page settings-blocks">
    <div class="settings-title"><h1>{title}</h1><SettingsHelpButton /></div>

    {#if loading}
      <p class="hint">Loading…</p>
    {:else}
      {#if loadError || error}
        <p class="error">{loadError || error}</p>
      {/if}
      {#if warnings.length > 0}
        <div class="system-warnings flush">
          {#each warnings as warning (warning.code)}
            <SystemWarningBanner {warning} page={warningPage} />
          {/each}
        </div>
      {/if}

      <div class="grid">
        <slot />
      </div>
    {/if}
  </div>
</SettingsLayout>

<style>
  .page {
    padding: 1.75rem 2rem;
    display: flex;
    flex-direction: column;
    gap: 1.1rem;
  }
  h1 {
    font-size: 1.4rem;
    margin: 0;
    color: var(--text);
  }
  /* Settings are grouped in cards that fill the page width (#357): two or
     three columns on a wide screen, one on a narrow one. */
  .grid {
    columns: 3 420px;
    column-gap: 1.1rem;
  }
  .grid > :global(*) {
    break-inside: avoid;
    margin-bottom: 1.1rem;
  }
</style>
