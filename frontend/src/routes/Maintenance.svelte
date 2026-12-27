<script lang="ts">
  // The maintenance page: it says only that PerchTail is under maintenance
  // (no versions, times, names or who turned it on), and reloads by itself
  // once it is over (lib/maintenance-watch.ts). It comes with the bundle
  // already loaded, so it works while the server is being swapped. Nobody
  // signs in while it is on; the session that turned it on in Settings gets
  // the Maintenance card below it, the session that asked for a one-click
  // upgrade its progress, and any other session sees the page alone.
  import { currentUser } from '../lib/auth'
  import MaintenanceCard from '../lib/components/MaintenanceCard.svelte'
  import UpgradeProgress from '../lib/components/UpgradeProgress.svelte'
</script>

<section class="maintenance-page" aria-labelledby="maintenance-heading">
  <div class="panel card">
    <div class="brand">
      <img src="/favicon.svg" alt="" width="40" height="40" />
      <span>PerchTail</span>
    </div>
    <h1 id="maintenance-heading">PerchTail is under maintenance.</h1>
    <p>This page reloads by itself when it's back.</p>
  </div>
  {#if $currentUser?.is_super_admin}
    <div class="admin">
      <MaintenanceCard onlyIfAllowed on:ended={() => window.location.reload()} />
      <!-- During a one-click upgrade, for the session that asked for it only. -->
      <UpgradeProgress onlyIfAllowed />
    </div>
  {/if}
</section>

<style>
  .maintenance-page {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 1.25rem;
    padding: 2rem 1rem;
  }
  .panel {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 0.6rem;
    padding: 2rem 2.5rem;
    max-width: 30rem;
    text-align: center;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 0.6rem;
    font-weight: 700;
    font-size: 1.2rem;
    color: var(--text);
  }
  h1 {
    font-size: 1.15rem;
    margin: 0.4rem 0 0;
    color: var(--text);
  }
  p {
    margin: 0;
    color: var(--text-muted);
    font-size: 0.92rem;
  }
  .admin {
    width: 100%;
    max-width: 40rem;
  }
</style>
