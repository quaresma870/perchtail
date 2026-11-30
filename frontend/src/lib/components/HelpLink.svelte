<script lang="ts">
  import { helpAvailable, openHelp } from '../help'

  // A link-styled button, in running text, that opens help section `id` in
  // the help panel. Nothing is shown when the help index doesn't give the
  // section to this user (the server decides, lib/help.ts), so the text
  // around it must read well without it.
  export let id: string
  export let label: string

  let shown: string | undefined
  $: check(id)

  async function check(wanted: string) {
    shown = undefined
    if ((await helpAvailable(wanted)) && id === wanted) shown = wanted
  }
</script>

{#if shown}
  {@const section = shown}
  <button type="button" class="help-link" on:click={() => openHelp(section)}>{label}</button>
{/if}

<style>
  .help-link {
    display: inline;
    padding: 0;
    border: none;
    background: none;
    /* The colour of a link (app.css, `a`). */
    color: var(--accent-hover);
    font: inherit;
    text-decoration: underline;
    cursor: pointer;
  }

  .help-link:hover {
    text-decoration: none;
  }
</style>
