<script lang="ts">
  import { errorText } from '../format';

  interface Props {
    /** confirm the address with the chosen password; rejects (with the reason) when the link is no good */
    onsubmit: (password: string) => Promise<void>;
  }

  let { onsubmit }: Props = $props();

  let password = $state('');
  let repeat = $state('');
  let error = $state('');
  let busy = $state(false);

  async function submit(event: Event) {
    event.preventDefault();
    error = '';
    if (password.length < 8) {
      error = 'The password must be at least 8 characters.';
      return;
    }
    if (password !== repeat) {
      error = 'The passwords do not match.';
      return;
    }
    busy = true;
    try {
      await onsubmit(password);
    } catch (e: unknown) {
      error = errorText(e, 'Could not confirm your email.');
    } finally {
      busy = false;
    }
  }
</script>

<div class="wrap">
  <form class="card form" onsubmit={submit}>
    <h2>Choose your password</h2>
    <p class="note">
      Your address is confirmed when you choose the password for your account. Only the password you
      choose here will work.
    </p>
    {#if error}<p class="notice error" role="alert">{error}</p>{/if}
    <label class="field">
      Password
      <input
        type="password"
        bind:value={password}
        autocomplete="new-password"
        required
        minlength="8"
      />
    </label>
    <label class="field">
      Repeat password
      <input
        type="password"
        bind:value={repeat}
        autocomplete="new-password"
        required
        minlength="8"
      />
    </label>
    <button type="submit" class="primary lg" disabled={busy}>
      {busy ? 'Confirming…' : 'Confirm my email'}
    </button>
  </form>
</div>

<style>
  .wrap {
    display: flex;
    justify-content: center;
    width: 100%;
  }

  .form {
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

  .field {
    font-size: var(--text-sm);
    font-weight: 600;
  }

  .note {
    color: var(--text-muted);
    font-size: var(--text-sm);
  }
</style>
