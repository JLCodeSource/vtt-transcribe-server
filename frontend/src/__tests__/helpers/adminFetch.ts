import { vi, type Mock } from 'vitest';
import type { Tier } from '../../types';

export const makeTier = (over: Partial<Tier> = {}): Tier => ({
  name: 'basic',
  storage_bytes: null,
  retention_mode: null,
  retention_days: null,
  buffer_bytes: null,
  user_count: 0,
  is_default: false,
  ...over,
});

/**
 * Stub fetch for the Admin page. The tier list (GET /admin/tiers) is answered from `state.tiers` and never recorded, so a
 * test's queued responses and `api.mock.calls` only cover the other requests; `state.tiers` is what the next list returns.
 */
export function installAdminFetch(
  initial: Tier[] = [makeTier({ name: 'basic', is_default: true })]
) {
  const api: Mock = vi.fn();
  const state = { tiers: initial, listError: '' };
  vi.stubGlobal(
    'fetch',
    vi.fn((url: string, init?: RequestInit) => {
      if (url !== '/admin/tiers' || (init?.method && init.method !== 'GET')) return api(url, init);
      return Promise.resolve(
        state.listError
          ? { ok: false, status: 500, json: async () => ({ detail: state.listError }) }
          : { ok: true, status: 200, json: async () => state.tiers }
      );
    })
  );
  return { api, state };
}
