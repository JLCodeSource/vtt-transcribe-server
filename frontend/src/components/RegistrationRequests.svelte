<script lang="ts">
  import { onMount } from 'svelte';
  import { adminDecideRequest, adminListRequests } from '../api';
  import type { RegistrationRequest } from '../types';

  interface Props {
    token: string;
    /** called after a request is approved, rejected or blocked (the user list changes too) */
    onchange?: () => void;
  }

  let { token, onchange }: Props = $props();

  let requests = $state<RegistrationRequest[]>([]);
  let count = $state(0);
  let error = $state('');
  let loading = $state(false);

  async function load() {
    loading = true;
    error = '';
    try {
      const list = await adminListRequests(token);
      requests = list.requests;
      count = list.count;
    } catch (e: unknown) {
      error = e instanceof Error ? e.message : 'Could not load the requests.';
    } finally {
      loading = false;
    }
  }

  const QUESTIONS = {
    reject: (email: string) => `Reject ${email}? Their request is deleted; they may ask again.`,
    block: (email: string) =>
      `Block ${email}? Their request is deleted and they cannot sign up again.`,
  };

  async function decide(r: RegistrationRequest, decision: 'approve' | 'reject' | 'block') {
    if (decision !== 'approve' && !confirm(QUESTIONS[decision](r.email))) return;
    error = '';
    try {
      await adminDecideRequest(token, r.id, decision);
      onchange?.();
      await load();
    } catch (e: unknown) {
      error = e instanceof Error ? e.message : 'Action failed.';
    }
  }

  // "2026-12-01T09:30:00Z" -> "2026-12-01 09:30" (UTC, as the server stores it)
  const when = (iso: string) => iso.slice(0, 16).replace('T', ' ');

  onMount(load);
</script>

<section class="requests">
  <h3>Pending requests ({count})</h3>
  {#if error}<p class="notice error" role="alert">{error}</p>{/if}
  {#if requests.length === 0}
    <p class="muted">{loading ? 'Loading…' : 'No one is waiting for approval.'}</p>
  {:else}
    <div class="table-wrap">
      <table>
        <thead>
          <tr><th>Email</th><th>Signed up with</th><th>Requested (UTC)</th><th>Actions</th></tr>
        </thead>
        <tbody>
          {#each requests as r (r.id)}
            <tr data-request={r.email}>
              <td>{r.email}</td>
              <td><span class="chip">{r.provider}</span></td>
              <td>{when(r.requested_at)}</td>
              <td>
                <div class="actions">
                  <button
                    type="button"
                    class="sm primary"
                    aria-label={`Approve ${r.email}`}
                    onclick={() => decide(r, 'approve')}
                  >
                    Approve
                  </button>
                  <button
                    type="button"
                    class="sm"
                    aria-label={`Reject ${r.email}`}
                    onclick={() => decide(r, 'reject')}
                  >
                    Reject
                  </button>
                  <button
                    type="button"
                    class="sm danger"
                    aria-label={`Block ${r.email}`}
                    onclick={() => decide(r, 'block')}
                  >
                    Block
                  </button>
                </div>
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {/if}
</section>

<style>
  .requests {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  h3 {
    font-size: var(--text-lg);
  }

  .table-wrap {
    overflow-x: auto;
    border: 1px solid var(--border);
    border-radius: var(--radius);
  }

  table {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--text-sm);
    min-width: 36rem;
  }

  th {
    background: var(--surface-2);
    color: var(--text-muted);
    font-size: var(--text-xs);
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }

  th,
  td {
    text-align: left;
    padding: var(--space-3);
    border-bottom: 1px solid var(--border);
    vertical-align: middle;
  }

  tbody tr:last-child td {
    border-bottom: 0;
  }

  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
  }
</style>
