<script lang="ts">
  import { createEventDispatcher, onMount, tick } from 'svelte'
  import { push } from 'svelte-spa-router'
  import { api, ApiError } from '../lib/api'
  import { currentUser } from '../lib/auth'
  import GrantsEditor from '../lib/components/GrantsEditor.svelte'
  import SettingsLayout from '../lib/components/SettingsLayout.svelte'
  import type { GlobalCapability, Role } from '../lib/types'

  export let params: { id?: string } = {}
  /** In a popup over the roles (#302): no settings navigation or page
   * header, a Cancel button, and `saved` / `cancel` instead of moving on. */
  export let embedded = false
  const dispatch = createEventDispatcher<{ saved: { id: number }; cancel: void }>()

  const isNew = !params.id
  const roleId = params.id ? Number(params.id) : null

  const ALL_GLOBAL_CAPS: { key: GlobalCapability; label: string }[] = [
    { key: 'create_source', label: 'Create new sources' },
    { key: 'manage_users', label: 'Manage users' },
    { key: 'manage_roles', label: 'Manage roles' },
    { key: 'manage_sso', label: 'Manage SSO settings' },
    { key: 'manage_system_settings', label: 'Manage system settings (feature toggles)' },
    { key: 'view_audit_log', label: 'View audit log' },
    { key: 'manage_alerts', label: 'Create and edit alerts (webhooks export log content)' },
    { key: 'view_access_report', label: 'View access report' },
  ]
  let name = ''
  let isSuperAdmin = false
  let isBuiltin = false
  let globalCaps = new Set<GlobalCapability>()
  let loading = !isNew
  let saving = false
  let error = ''

  let grantsEditor: GrantsEditor | null = null

  $: canEditSuperAdmin = $currentUser?.is_super_admin ?? false

  function toggle(set: Set<any>, value: any) {
    const next = new Set(set)
    if (next.has(value)) next.delete(value)
    else next.add(value)
    return next
  }

  async function loadRole() {
    if (roleId === null) return
    const role = await api.get<Role>(`/roles/${roleId}`)
    name = role.name
    isSuperAdmin = role.is_super_admin
    isBuiltin = role.is_builtin
    globalCaps = new Set(role.global_capabilities)
  }

  onMount(async () => {
    // A new role's form starts as it is now: Escape while the role still
    // loads mustn't count as unsaved changes.
    savedState = formState()
    try {
      await loadRole()
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to load role'
    } finally {
      loading = false
      await tick()
      savedState = formState()
    }
  })

  // Unsaved changes, so the popup can ask before closing (#302): the form,
  // and a grant being prepared but not added yet. Grants added or removed
  // are saved at once.
  let savedState = ''
  function formState(): string {
    return JSON.stringify([name, isSuperAdmin, Array.from(globalCaps).sort()])
  }
  export function isDirty(): boolean {
    return !loading && (formState() !== savedState || (grantsEditor?.isDirty() ?? false))
  }

  async function handleSubmit() {
    error = ''
    saving = true
    try {
      const payload = {
        name,
        is_super_admin: isSuperAdmin,
        global_capabilities: Array.from(globalCaps),
      }
      if (isNew) {
        const created = await api.post<Role>('/roles', payload)
        savedState = formState()
        // On to the new role, to add its grants.
        push(`/settings/roles/${created.id}`)
      } else {
        await api.patch(`/roles/${roleId}`, payload)
        await loadRole()
        savedState = formState()
        if (embedded && roleId !== null) dispatch('saved', { id: roleId })
      }
    } catch (err) {
      error = err instanceof ApiError ? err.detail : 'Failed to save role'
    } finally {
      saving = false
    }
  }

</script>

<SettingsLayout nav={!embedded}>

<div class="page" class:embedded>
  {#if !embedded}
    <div class="header">
      <h1>{isNew ? 'New role' : `Role: ${name}`}</h1>
      <button class="btn btn-ghost" on:click={() => push('/settings/roles')}>← back to roles</button>
    </div>
  {/if}

  {#if loading}
    <p class="hint">Loading…</p>
  {:else}
    {#if error}
      <p class="error">{error}</p>
    {/if}

    {#if isBuiltin}
      <p class="hint">Built-in role — its name, capabilities and grants can't be changed.</p>
    {/if}

    <form class="card" on:submit|preventDefault={handleSubmit}>
      <label>
        Name
        <input class="input" bind:value={name} required />
      </label>

      <div class="switch-row">
        <label class="switch">
          <input
            type="checkbox"
            aria-label="Super-admin"
            bind:checked={isSuperAdmin}
            disabled={!canEditSuperAdmin}
          />
          <span class="switch-track"></span>
        </label>
        <span>Super-admin (bypasses all grants, reaches system sources)</span>
      </div>
      {#if !canEditSuperAdmin}
        <p class="hint indent">Only a super-admin can grant or revoke this flag.</p>
      {/if}

      <fieldset>
        <legend>Global capabilities</legend>
        {#each ALL_GLOBAL_CAPS as cap}
          <div class="switch-row">
            <label class="switch">
              <input
                type="checkbox"
                aria-label={cap.label}
                checked={globalCaps.has(cap.key)}
                on:change={() => (globalCaps = toggle(globalCaps, cap.key))}
              />
              <span class="switch-track"></span>
            </label>
            <span>{cap.label}</span>
          </div>
        {/each}
      </fieldset>

      <div class="save-row">
        <button class="btn btn-primary" type="submit" disabled={saving || isBuiltin}>
          {saving ? 'Saving…' : 'Save'}
        </button>
        {#if embedded}
          <button class="btn btn-ghost" type="button" on:click={() => dispatch('cancel')}>Cancel</button>
        {/if}
      </div>
    </form>

    {#if !isNew && roleId !== null}
      <GrantsEditor
        bind:this={grantsEditor}
        grantsPath={`/roles/${roleId}/grants`}
        readonly={isBuiltin}
        emptyText="No grants yet — this role can't see anything."
      />
    {/if}
  {/if}
</div>
</SettingsLayout>

<style>
  .page {
    padding: 1.75rem 2rem;
    max-width: 760px;
    display: flex;
    flex-direction: column;
    gap: 1.25rem;
  }
  .page.embedded {
    padding: 0;
    max-width: none;
  }
  .save-row {
    display: flex;
    gap: 0.5rem;
  }
  .header {
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  h1 {
    font-size: 1.4rem;
    margin: 0;
    color: var(--text);
  }
  form.card {
    display: flex;
    flex-direction: column;
    gap: 0.9rem;
    padding: 1.5rem;
  }
  label {
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
    font-size: 0.85rem;
    color: var(--text-muted);
  }
  .switch-row {
    display: flex;
    flex-direction: row;
    align-items: center;
    gap: 0.7rem;
    color: var(--text);
    font-size: 0.88rem;
  }
  fieldset {
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    display: flex;
    flex-direction: column;
    gap: 0.65rem;
    padding: 0.9rem;
  }
  legend {
    font-size: 0.8rem;
    color: var(--text-faint);
    padding: 0 0.3rem;
  }
  button[type='submit'] {
    align-self: flex-start;
    padding: 0.6rem 1.2rem;
  }
  .hint {
    font-size: 0.78rem;
    color: var(--text-faint);
    margin: 0;
  }
  .hint.indent {
    margin-left: 2.7rem;
  }
  .error {
    color: var(--danger);
  }
</style>
