<script lang="ts">
  interface Props {
    email: string;
    /** look again whether an administrator has approved the account */
    oncheck: () => Promise<void>;
    onlogout: () => void;
  }

  let { email, oncheck, onlogout }: Props = $props();

  let busy = $state(false);
  let stillWaiting = $state(false);

  async function check() {
    busy = true;
    try {
      await oncheck();
      stillWaiting = true; // still shown: the account is not approved yet
    } finally {
      busy = false;
    }
  }
</script>

<div class="wrap">
  <section class="card panel">
    <h2>Waiting for approval</h2>
    <p>
      Your account <strong>{email}</strong> is waiting for an administrator's approval. We will email
      you when it is ready.
    </p>
    {#if stillWaiting}<p class="note" role="status">Not approved yet.</p>{/if}
    <button type="button" class="primary lg" onclick={check} disabled={busy}>
      {busy ? 'Checking…' : 'Check again'}
    </button>
    <button type="button" class="ghost" onclick={onlogout}>Sign out</button>
  </section>
</div>

<style>
  .wrap {
    display: flex;
    justify-content: center;
    align-items: center;
    min-height: 100vh;
    padding: var(--space-5) var(--space-4);
  }

  .panel {
    width: 100%;
    max-width: 26rem;
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
    padding: var(--space-6);
    box-shadow: var(--shadow);
  }

  h2 {
    font-size: var(--text-xl);
  }

  .note {
    color: var(--text-muted);
    font-size: var(--text-sm);
  }
</style>
