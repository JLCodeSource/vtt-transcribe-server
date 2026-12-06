<script lang="ts">
  import { bufferText, storageText, tierRetentionText } from '../lib/tiers';
  import type { Tier } from '../types';

  interface Props {
    tiers: Tier[];
    error: string;
  }

  let { tiers, error }: Props = $props();
</script>

<section class="tiers">
  <h3>Tiers</h3>
  {#if error}<p class="notice error" role="alert">{error}</p>{/if}

  <div class="table-wrap">
    <table class="data-table" aria-label="Tiers">
      <thead>
        <tr><th>Name</th><th>Storage</th><th>Retention</th><th>Buffer</th><th>Users</th></tr>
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
          </tr>
        {:else}
          <tr><td colspan="5">No tiers.</td></tr>
        {/each}
      </tbody>
    </table>
  </div>
</section>

<style>
  .tiers {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }
</style>
