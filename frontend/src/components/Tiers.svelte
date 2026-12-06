<script lang="ts">
  import { adminCreateTier, adminDeleteTier, adminEditTier } from '../api';
  import { errorText } from '../format';
  import {
    bufferText,
    emptyTierForm,
    formFromTier,
    storageText,
    tierRetentionText,
    validateTierForm,
    type TierForm,
  } from '../lib/tiers';
  import type { Tier } from '../types';

  interface Props {
    token: string;
    tiers: Tier[];
    /** why the list could not load, if it could not */
    error: string;
    /** called after a change, to reload the list */
    onchange: () => Promise<void>;
  }

  let { token, tiers, error, onchange }: Props = $props();

  let form = $state<TierForm | null>(null);
  /** the name of the tier being edited; null while creating */
  let editing = $state<string | null>(null);
  let formError = $state('');
  let saving = $state(false);
  let actionError = $state('');

  function openForm(tier: Tier | null) {
    form = tier ? formFromTier(tier) : emptyTierForm();
    editing = tier?.name ?? null;
    formError = '';
  }

  async function remove(tier: Tier) {
    if (!confirm(`Delete the tier ${tier.name}? Users cannot be on it, and this cannot be undone.`))
      return;
    actionError = '';
    try {
      await adminDeleteTier(token, tier.name);
      await onchange();
    } catch (err: unknown) {
      actionError = errorText(err, 'Could not delete the tier.');
    }
  }

  async function submit(e: Event) {
    e.preventDefault();
    if (!form) return;
    const checked = validateTierForm(form, editing === null);
    if ('error' in checked) {
      formError = checked.error;
      return;
    }
    saving = true;
    formError = '';
    try {
      if (editing === null) await adminCreateTier(token, checked.name, checked.settings);
      else await adminEditTier(token, editing, checked.settings);
      await onchange();
      form = null;
    } catch (err: unknown) {
      formError = errorText(err, 'Could not save the tier.');
    } finally {
      saving = false;
    }
  }
</script>

<section class="tiers">
  <h3>Tiers</h3>
  {#if error}<p class="notice error" role="alert">{error}</p>{/if}
  {#if actionError}<p class="notice error" role="alert">{actionError}</p>{/if}

  <div class="table-wrap">
    <table class="data-table" aria-label="Tiers">
      <thead>
        <tr>
          <th>Name</th><th>Storage</th><th>Retention</th><th>Buffer</th><th>Users</th><th>
            <span class="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {#each tiers as t (t.name)}
          <tr data-tier={t.name}>
            <td>
              {t.name}{#if t.is_default}
                <span class="chip info">default</span>{/if}
            </td>
            <td>{storageText(t.storage_bytes)}</td>
            <td>{tierRetentionText(t)}</td>
            <td>{bufferText(t.buffer_bytes)}</td>
            <td>{t.user_count}</td>
            <td>
              <button
                type="button"
                class="sm"
                aria-label={`Edit ${t.name}`}
                onclick={() => openForm(t)}
              >
                Edit
              </button>
              {#if !t.is_default}
                <button
                  type="button"
                  class="sm"
                  aria-label={`Delete ${t.name}`}
                  onclick={() => remove(t)}
                >
                  Delete
                </button>
              {/if}
            </td>
          </tr>
        {:else}
          <tr><td colspan="6">No tiers.</td></tr>
        {/each}
      </tbody>
    </table>
  </div>

  {#if form}
    <form class="tier-form" onsubmit={submit}>
      <div class="form-grid">
        <label class="field">
          <span>Name</span>
          <input type="text" bind:value={form.name} maxlength="50" readonly={editing !== null} />
        </label>
        <div class="group">
          <label class="field">
            <span>Storage (GB)</span>
            <input
              type="text"
              inputmode="decimal"
              bind:value={form.storageGb}
              aria-describedby="tier-storage-help"
            />
          </label>
          <small class="help" id="tier-storage-help">
            Blank follows the platform; 0 means no limit.
          </small>
        </div>
        <label class="field">
          <span>Retention</span>
          <select bind:value={form.retentionMode}>
            <option value="">Platform default</option>
            <option value="hold">Keep for a number of days</option>
            <option value="keep">Keep until deleted</option>
            <option value="delete">Delete after download</option>
          </select>
        </label>
        {#if form.retentionMode === 'hold'}
          <label class="field">
            <span>Days to keep results</span>
            <input type="text" inputmode="numeric" bind:value={form.retentionDays} />
          </label>
        {/if}
        <div class="group">
          <label class="field">
            <span>Buffer (MB)</span>
            <input
              type="text"
              inputmode="decimal"
              bind:value={form.bufferMb}
              aria-describedby="tier-buffer-help"
            />
          </label>
          <small class="help" id="tier-buffer-help">
            The rolling upload buffer. Blank follows the platform.
          </small>
        </div>
      </div>
      {#if formError}<p class="notice error" role="alert">{formError}</p>{/if}
      <div class="form-actions">
        <button type="submit" class="primary" disabled={saving}>
          {editing === null ? 'Create tier' : 'Save tier'}
        </button>
        <button type="button" onclick={() => (form = null)}>Cancel</button>
      </div>
    </form>
  {:else}
    <div><button type="button" onclick={() => openForm(null)}>New tier</button></div>
  {/if}
</section>

<style>
  .tiers {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .tier-form {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .group {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .form-actions {
    display: flex;
    gap: var(--space-2);
  }
</style>
