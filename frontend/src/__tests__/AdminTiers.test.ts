import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, within } from '@testing-library/svelte';
import Admin from '../components/Admin.svelte';
import { ok } from './helpers/fetchMock';
import { installAdminFetch, makeTier } from './helpers/adminFetch';

const GB = 1024 ** 3;
const MB = 1024 ** 2;

let api: ReturnType<typeof installAdminFetch>['api'];
let state: ReturnType<typeof installAdminFetch>['state'];

const renderAdmin = () => {
  api.mockResolvedValue(ok({ total: 0, users: [] }));
  render(Admin, { token: 'tok', currentEmail: 'admin@example.com' });
};
const tiersHeading = () => screen.findByRole('heading', { name: 'Tiers' });

const tiersTable = () => screen.getByRole('table', { name: 'Tiers' });

describe('Admin: Tiers section', () => {
  beforeEach(() => {
    ({ api, state } = installAdminFetch([
      makeTier({ name: 'basic', is_default: true, user_count: 3 }),
      makeTier({
        name: 'extended',
        storage_bytes: 5 * GB,
        retention_mode: 'hold',
        retention_days: 90,
        buffer_bytes: 512 * MB,
        user_count: 1,
      }),
      makeTier({ name: 'unlimited', storage_bytes: 0, retention_mode: 'keep', user_count: 0 }),
    ]));
  });
  afterEach(() => vi.unstubAllGlobals());

  it('lists every tier with its settings in GB, MB and days, and its user count', async () => {
    renderAdmin();
    await tiersHeading();
    await screen.findByText('unlimited');
    const rows = within(tiersTable()).getAllByRole('row');
    expect(rows).toHaveLength(4); // header + 3
    const [basic, extended, unlimited] = rows.slice(1).map((r) => r.textContent ?? '');
    expect(basic).toContain('basic');
    expect(basic).toContain('default');
    expect(basic).toContain('platform default');
    expect(basic).toContain('3');
    expect(extended).toContain('5 GB');
    expect(extended).toContain('90 days');
    expect(extended).toContain('512 MB');
    expect(unlimited).toContain('no limit');
    expect(unlimited).toContain('kept until deleted');
  });

  it('asks the API for the tiers with the bearer token', async () => {
    renderAdmin();
    await tiersHeading();
    const call = (fetch as ReturnType<typeof vi.fn>).mock.calls.find(
      (c) => c[0] === '/admin/tiers'
    ) as [string, RequestInit];
    expect((call[1].headers as Record<string, string>).Authorization).toBe('Bearer tok');
  });

  it("shows the API's message when the tiers cannot be loaded", async () => {
    state.listError = 'Tiers are unavailable';
    renderAdmin();
    expect((await screen.findByRole('alert')).textContent).toContain('Tiers are unavailable');
  });
});
