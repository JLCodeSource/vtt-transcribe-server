import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, within, fireEvent, waitFor } from '@testing-library/svelte';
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

const calls = () => api.mock.calls as Array<[string, RequestInit?]>;
const type = (label: string, value: string) =>
  fireEvent.input(screen.getByLabelText(label), { target: { value } });
const pick = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe('Admin: creating a tier', () => {
  beforeEach(() => {
    ({ api, state } = installAdminFetch([makeTier({ name: 'basic', is_default: true })]));
  });
  afterEach(() => vi.unstubAllGlobals());

  const openForm = async () => {
    renderAdmin();
    await screen.findByText('basic');
    await fireEvent.click(screen.getByRole('button', { name: 'New tier' }));
  };

  it('sends the typed units as bytes and lists the new tier', async () => {
    await openForm();
    api.mockResolvedValueOnce(ok(makeTier({ name: 'gold' })));
    await type('Name', 'gold');
    await type('Storage (GB)', '2.5');
    await pick('Retention', 'hold');
    await type('Days to keep results', '30');
    await type('Buffer (MB)', '256');
    state.tiers = [...state.tiers, makeTier({ name: 'gold', user_count: 0 })];
    await fireEvent.click(screen.getByRole('button', { name: 'Create tier' }));
    await screen.findByText('gold');
    const post = calls().find((c) => c[0] === '/admin/tiers' && c[1]?.method === 'POST');
    expect(JSON.parse(post?.[1]?.body as string)).toEqual({
      name: 'gold',
      storage_bytes: 2.5 * GB,
      retention_mode: 'hold',
      retention_days: 30,
      buffer_bytes: 256 * MB,
    });
    expect(screen.queryByRole('button', { name: 'Create tier' })).toBeNull(); // form closes
  });

  it('refuses bad input before sending anything', async () => {
    await openForm();
    await type('Name', 'gold');
    await type('Storage (GB)', 'lots');
    await fireEvent.click(screen.getByRole('button', { name: 'Create tier' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Storage (GB)');
    expect(calls().some((c) => c[1]?.method === 'POST')).toBe(false);
  });

  it("shows the API's refusal and keeps the form", async () => {
    await openForm();
    api.mockResolvedValueOnce({
      ok: false,
      status: 409,
      json: async () => ({ detail: 'A tier with that name already exists' }),
    });
    await type('Name', 'basic');
    await fireEvent.click(screen.getByRole('button', { name: 'Create tier' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('already exists'));
    expect(screen.getByLabelText('Name')).toBeTruthy();
  });

  it('only asks for days when results are kept for a time', async () => {
    await openForm();
    expect(screen.queryByLabelText('Days to keep results')).toBeNull();
    await pick('Retention', 'hold');
    expect(screen.getByLabelText('Days to keep results')).toBeTruthy();
    await pick('Retention', 'keep');
    expect(screen.queryByLabelText('Days to keep results')).toBeNull();
  });
});
