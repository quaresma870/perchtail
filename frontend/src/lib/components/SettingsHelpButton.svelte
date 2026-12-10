<script lang="ts">
  import { getContext } from 'svelte'
  import { readable, type Readable } from 'svelte/store'
  import SettingsIcon from './SettingsIcon.svelte'
  import { helpAvailable, openHelp } from '../help'
  import { SETTINGS_HELP_CONTEXT } from '../settings-help'

  // The Help button next to a Settings page's title: opens the page's help
  // section (lib/settings-nav.ts, `help`) in the help panel. No section, or
  // one the help index doesn't give this user, no button.
  const help = getContext<Readable<string | undefined>>(SETTINGS_HELP_CONTEXT) ?? readable(undefined)

  let shown: string | undefined
  $: check($help)

  async function check(id: string | undefined) {
    shown = undefined
    if (id && (await helpAvailable(id)) && $help === id) shown = id
  }
</script>

{#if shown}
  {@const id = shown}
  <button type="button" class="btn btn-ghost btn-sm settings-help-button" on:click={() => openHelp(id)}>
    <SettingsIcon name="help-circle" />
    Help
  </button>
{/if}

<style>
  .settings-help-button {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
  }
</style>
