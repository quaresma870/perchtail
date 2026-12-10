<script lang="ts">
  import { push } from 'svelte-spa-router'
  import Modal from '../lib/components/Modal.svelte'
  import { confirmAction } from '../lib/confirm'
  import GroupEditor from './GroupEditor.svelte'
  import Groups from './Groups.svelte'

  /** #/settings/groups/new and #/settings/groups/:id: the group editor in a
   * popup over the groups list, as for roles. Creating a group moves on to
   * its own address, to add its members and grants. */
  export let params: { id?: string } = {}

  $: isNew = !params.id
  let editor: GroupEditor | null = null

  async function close() {
    if (
      editor?.isDirty() &&
      !(await confirmAction({
        title: 'Discard changes',
        message: 'Close without saving? The changes to this group will be lost.',
        confirmLabel: 'Discard',
        danger: true,
      }))
    )
      return
    push('/settings/groups')
  }
</script>

<!-- Reloaded when the popup moves to another group (created or duplicated). -->
{#key params.id}
  <Groups />
{/key}

{#key params.id}
  <Modal title={isNew ? 'New group' : 'Edit group'} wide on:close={close}>
    <GroupEditor {params} bind:this={editor} on:saved={() => push('/settings/groups')} on:cancel={close} />
  </Modal>
{/key}
