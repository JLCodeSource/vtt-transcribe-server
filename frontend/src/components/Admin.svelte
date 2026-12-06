<script lang="ts">
  import { onMount } from 'svelte';
  import {
    adminDeleteUser,
    adminListTiers,
    adminListUsers,
    adminResetPassword,
    adminSetActive,
    adminSetAdmin,
    adminSetRetention,
    adminSetTier,
  } from '../api';
  import { parseRetentionAnswer, sizeLabel, errorText } from '../format';
  import type { AdminUser, Tier } from '../types';
  import Tiers from './Tiers.svelte';

  interface Props {
    token: string;
    currentEmail: string;
  }

  let { token, currentEmail }: Props = $props();

  let users = $state<AdminUser[]>([]);
  let total = $state(0);
  let query = $state('');
  let error = $state('');
  let loading = $state(false);
  let tiers = $state<Tier[]>([]);
  let tiersError = $state('');
  let temp = $state<{ email: string; password: string } | null>(null);

  async function load() {
    loading = true;
    error = '';
    try {
      const page = await adminListUsers(token, query);
      users = page.users;
      total = page.total;
    } catch (e: unknown) {
      error = errorText(e, 'Could not load users.');
    } finally {
      loading = false;
    }
  }

  /** the tier names to pick from; a user's own tier is always offered, even when the list lacks it */
  const tierNames = (current: string) =>
    tiers.some((t) => t.name === current)
      ? tiers.map((t) => t.name)
      : [current, ...tiers.map((t) => t.name)];

  async function loadTiers() {
    tiersError = '';
    try {
      tiers = await adminListTiers(token);
    } catch (e: unknown) {
      tiersError = errorText(e, 'Could not load tiers.');
    }
  }

  /** Run an action, then reload; returns whether it worked (an error is shown and nothing reloads). */
  async function act<T>(fn: () => Promise<T>, onDone?: (result: T) => void): Promise<boolean> {
    error = '';
    try {
      const result = await fn();
      onDone?.(result);
      await load();
      return true;
    } catch (e: unknown) {
      error = errorText(e, 'Action failed.');
      return false;
    }
  }

  const toggleActive = (u: AdminUser) => act(() => adminSetActive(token, u.id, !u.is_active));
  const toggleAdmin = (u: AdminUser) => act(() => adminSetAdmin(token, u.id, !u.is_superuser));

  async function changeTier(u: AdminUser, select: HTMLSelectElement) {
    if (select.value === u.tier) return;
    const moved = await act(
      () => adminSetTier(token, u.id, select.value),
      () => loadTiers()
    );
    if (!moved) select.value = u.tier; // show the tier the user is still on
  }

  function overrideRetention(u: AdminUser) {
    const answer = prompt(
      `How long to keep ${u.email}'s results: keep, delete, "hold 30" (days), or default to remove the override`
    );
    if (answer === null) return;
    const parsed = parseRetentionAnswer(answer);
    if (!parsed) {
      error = 'Type keep, delete, hold followed by a number of days, or default.';
      return;
    }
    return act(() => adminSetRetention(token, u.id, parsed.mode, parsed.days));
  }

  function resetPassword(u: AdminUser) {
    if (!confirm(`Reset the password for ${u.email}? They must choose a new one at next sign-in.`))
      return;
    return act(
      () => adminResetPassword(token, u.id),
      (r) => (temp = { email: u.email, password: r.temporary_password })
    );
  }

  async function remove(u: AdminUser) {
    if (
      !confirm(
        `Permanently delete ${u.email} and all their jobs and API keys? This cannot be undone.`
      )
    )
      return;
    await act(() => adminDeleteUser(token, u.id));
  }

  onMount(() => {
    load();
    loadTiers();
  });
</script>

<section class="admin">
  <form
    class="toolbar"
    onsubmit={(e) => {
      e.preventDefault();
      load();
    }}
  >
    <input type="search" placeholder="Search email" bind:value={query} aria-label="Search users" />
    <button type="submit" class="primary">Search</button>
    <span class="count">{total} user{total === 1 ? '' : 's'}</span>
  </form>

  {#if error}<p class="notice error" role="alert">{error}</p>{/if}

  {#if temp}
    <div class="notice warning temp" role="status">
      Temporary password for <strong>{temp.email}</strong>: <code>{temp.password}</code>
      <span>(shown once; share it securely)</span>
      <button type="button" class="sm" onclick={() => (temp = null)}>Dismiss</button>
    </div>
  {/if}

  <div class="table-wrap">
    <table class="data-table">
      <thead>
        <tr>
          <th>Email</th><th>Status</th><th>Tier</th><th>Storage</th><th>Retention</th><th>
            Jobs
          </th><th>Joined</th><th>Actions</th>
        </tr>
      </thead>
      <tbody>
        {#each users as u (u.id)}
          <tr data-user={u.email}>
            <td>
              {u.email}{#if u.is_superuser}
                <span class="chip info">admin</span>{/if}
            </td>
            <td>
              {#if u.is_active}<span class="chip success">active</span>{:else}<span
                  class="chip danger"
                >
                  deactivated
                </span>{/if}
              {#if u.must_change_password}
                <span class="chip pending">must reset</span>{/if}
              {#if u.oauth_provider}
                <span class="chip">{u.oauth_provider}</span>{/if}
              {#if u.email_verified === false}
                <span class="chip pending">unverified</span>{/if}
            </td>
            <td>
              <select
                class="tier-picker"
                aria-label={`Tier for ${u.email}`}
                value={u.tier}
                onchange={(e) => changeTier(u, e.currentTarget)}
              >
                {#each tierNames(u.tier) as name (name)}
                  <option value={name}>{name}</option>
                {/each}
              </select>
            </td>
            <td>
              {sizeLabel(u.storage_used_bytes)}{u.storage_cap_bytes === null
                ? ', no limit'
                : ` of ${sizeLabel(u.storage_cap_bytes)}`}
            </td>
            <td>
              {u.retention.mode === 'hold' ? `${u.retention.days} days` : u.retention.mode}
              {#if u.retention_override}<span class="chip pending">override</span>{/if}
            </td>
            <td>{u.job_count}</td>
            <td>{u.created_at.slice(0, 10)}</td>
            <td>
              <div class="row-actions">
                <button type="button" class="sm" onclick={() => overrideRetention(u)}>
                  Override retention
                </button>
                {#if u.email !== currentEmail}
                  <button type="button" class="sm" onclick={() => toggleActive(u)}>
                    {u.is_active ? 'Deactivate' : 'Activate'}
                  </button>
                  {#if !u.oauth_provider}<button
                      type="button"
                      class="sm"
                      onclick={() => resetPassword(u)}
                    >
                      Reset password
                    </button>{/if}
                  <button type="button" class="sm" onclick={() => toggleAdmin(u)}>
                    {u.is_superuser ? 'Remove admin' : 'Make admin'}
                  </button>
                  <button type="button" class="sm danger" onclick={() => remove(u)}>Delete</button>
                {:else}
                  <span class="muted">you</span>
                {/if}
              </div>
            </td>
          </tr>
        {:else}
          <tr><td colspan="8">{loading ? 'Loading…' : 'No users found.'}</td></tr>
        {/each}
      </tbody>
    </table>
  </div>

  <Tiers {token} {tiers} error={tiersError} onchange={loadTiers} />
</section>

<style>
  .admin {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .toolbar {
    display: flex;
    gap: var(--space-2);
    align-items: center;
    flex-wrap: wrap;
  }

  .toolbar input {
    flex: 1;
    min-width: 12rem;
    max-width: 22rem;
  }

  .count {
    color: var(--text-muted);
    margin-left: auto;
    font-size: var(--text-sm);
  }

  table {
    min-width: 40rem;
  }

  .temp {
    flex-wrap: wrap;
    align-items: center;
  }
</style>
