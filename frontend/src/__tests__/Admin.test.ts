import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/svelte';
import Admin from '../components/Admin.svelte';
import ChangePassword from '../components/ChangePassword.svelte';
import Navigation from '../components/Navigation.svelte';
import { ok } from './helpers/fetchMock';
import { installAdminFetch, makeTier } from './helpers/adminFetch';

let api: ReturnType<typeof installAdminFetch>['api'];
let state: ReturnType<typeof installAdminFetch>['state'];

const user = (over: Record<string, unknown> = {}) => ({
  id: 2,
  email: 'alice@example.com',
  is_active: true,
  is_superuser: false,
  must_change_password: false,
  oauth_provider: null,
  created_at: '2026-11-20T10:00:00Z',
  job_count: 3,
  approval: 'approved',
  tier: 'basic',
  storage_used_bytes: 0,
  storage_cap_bytes: null,
  retention: { mode: 'hold', days: 7 },
  retention_override: null,
  ...over,
});

const renderAdmin = () => render(Admin, { token: 'tok', currentEmail: 'admin@example.com' });

const calls = () => api.mock.calls as Array<[string, RequestInit?]>;

describe('Admin', () => {
  beforeEach(() => {
    ({ api, state } = installAdminFetch());
    vi.stubGlobal(
      'confirm',
      vi.fn(() => true)
    );
  });

  it('flags an account whose email is not verified', async () => {
    api.mockResolvedValue(
      ok({
        total: 2,
        users: [
          user({ email_verified: true }),
          user({ id: 3, email: 'carol@example.com', email_verified: false }),
        ],
      })
    );
    renderAdmin();
    await screen.findByText('carol@example.com');
    expect(screen.getAllByText('unverified')).toHaveLength(1);
  });

  it('lists users with the bearer token and hides actions on your own row', async () => {
    api.mockResolvedValue(
      ok({
        total: 2,
        users: [user(), user({ id: 1, email: 'admin@example.com', is_superuser: true })],
      })
    );
    renderAdmin();
    await screen.findByText('alice@example.com');
    expect(calls()[0][0]).toContain('/admin/users');
    expect((calls()[0][1]?.headers as Record<string, string>).Authorization).toBe('Bearer tok');
    expect(screen.getAllByText('Deactivate')).toHaveLength(1); // not for "admin" (you)
    expect(screen.getByText('you')).toBeTruthy();
    expect(screen.queryByRole('columnheader', { name: 'User' })).toBeNull(); // the email is the account
    expect(screen.getByPlaceholderText('Search email')).toBeTruthy();
  });

  it('deactivates a user and reloads', async () => {
    const f = api;
    f.mockResolvedValueOnce(ok({ total: 1, users: [user()] }))
      .mockResolvedValueOnce(ok(user({ is_active: false })))
      .mockResolvedValueOnce(ok({ total: 1, users: [user({ is_active: false })] }));
    renderAdmin();
    await fireEvent.click(await screen.findByText('Deactivate'));
    await screen.findByText('Activate');
    expect(calls()[1][0]).toBe('/admin/users/2/deactivate');
    expect(calls()[1][1]?.method).toBe('POST');
  });

  it('shows a temporary password once after a reset', async () => {
    const f = api;
    f.mockResolvedValueOnce(ok({ total: 1, users: [user()] }))
      .mockResolvedValueOnce(ok({ user_id: 2, temporary_password: 'tmp-secret-123' }))
      .mockResolvedValueOnce(ok({ total: 1, users: [user({ must_change_password: true })] }));
    renderAdmin();
    await fireEvent.click(await screen.findByText('Reset password'));
    await screen.findByText('tmp-secret-123');
    expect(screen.getByRole('status').textContent).toContain('alice@example.com');
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('alice@example.com'));
    expect(screen.getByText('must reset')).toBeTruthy();
    await fireEvent.click(screen.getByText('Dismiss'));
    expect(screen.queryByText('tmp-secret-123')).toBeNull();
  });

  it('deletes only after confirmation', async () => {
    const f = api;
    f.mockResolvedValue(ok({ total: 1, users: [user()] }));
    (confirm as unknown as ReturnType<typeof vi.fn>).mockReturnValueOnce(false);
    renderAdmin();
    await fireEvent.click(await screen.findByText('Delete'));
    expect(calls().some(([, init]) => init?.method === 'DELETE')).toBe(false);

    f.mockResolvedValueOnce({ ok: true, status: 204, json: async () => ({}) });
    await fireEvent.click(screen.getByText('Delete'));
    await waitFor(() =>
      expect(calls().some(([u, init]) => u === '/admin/users/2' && init?.method === 'DELETE')).toBe(
        true
      )
    );
  });

  it('shows the server error when an action is refused', async () => {
    const f = api;
    f.mockResolvedValueOnce(ok({ total: 1, users: [user()] })).mockResolvedValueOnce({
      ok: false,
      status: 400,
      json: async () => ({ detail: 'Cannot delete the last active administrator' }),
    });
    (confirm as unknown as ReturnType<typeof vi.fn>).mockReturnValue(true);
    renderAdmin();
    await fireEvent.click(await screen.findByText('Delete'));
    await screen.findByText('Cannot delete the last active administrator');
  });
});

describe('ChangePassword', () => {
  it('rejects short or mismatched passwords before calling the server', async () => {
    const onsubmit = vi.fn(async () => {});
    render(ChangePassword, { forced: true, onsubmit });
    const [current, next, again] = screen.getAllByLabelText(/password/i) as HTMLInputElement[];
    await fireEvent.input(current, { target: { value: 'temporary1' } });
    await fireEvent.input(next, { target: { value: 'longenough1' } });
    await fireEvent.input(again, { target: { value: 'different12' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Change password' }));
    await screen.findByText('The new passwords do not match.');
    expect(onsubmit).not.toHaveBeenCalled();
  });

  it('submits matching passwords', async () => {
    const onsubmit = vi.fn(async () => {});
    render(ChangePassword, { forced: true, onsubmit });
    const [current, next, again] = screen.getAllByLabelText(/password/i) as HTMLInputElement[];
    await fireEvent.input(current, { target: { value: 'temporary1' } });
    await fireEvent.input(next, { target: { value: 'longenough1' } });
    await fireEvent.input(again, { target: { value: 'longenough1' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Change password' }));
    await waitFor(() => expect(onsubmit).toHaveBeenCalledWith('temporary1', 'longenough1'));
  });
});

describe('Navigation admin entry', () => {
  it('only appears for admins', () => {
    const { unmount } = render(Navigation, { showAdmin: false });
    expect(screen.queryByText('Admin')).toBeNull();
    unmount();
    render(Navigation, { showAdmin: true });
    expect(screen.getByText('Admin')).toBeTruthy();
  });

  describe('tiers, retention and usage', () => {
    beforeEach(() => ({ api, state } = installAdminFetch()));
    afterEach(() => vi.unstubAllGlobals());

    const row = () => screen.getByText('alice@example.com').closest('tr') as HTMLElement;
    const withUser = (over: Record<string, unknown> = {}) =>
      api.mockResolvedValueOnce(ok({ total: 1, users: [user(over)] }));

    it("shows each user's tier, usage against the allowance and retention", async () => {
      withUser({
        tier: 'extended',
        storage_used_bytes: 3 * 1024 * 1024,
        storage_cap_bytes: 10 * 1024 * 1024,
        retention: { mode: 'hold', days: 90 },
      });
      renderAdmin();
      await screen.findByText('alice@example.com');
      expect(row().textContent).toContain('extended');
      expect(row().textContent).toContain('3.0 MB of 10.0 MB');
      expect(row().textContent).toContain('90 days');
      expect(screen.getByRole('columnheader', { name: 'Tier' })).toBeTruthy();
    });

    it('shows "no limit" and marks an override', async () => {
      withUser({
        retention: { mode: 'keep', days: null },
        retention_override: { mode: 'keep', days: null },
      });
      renderAdmin();
      await screen.findByText('alice@example.com');
      expect(row().textContent).toContain('no limit');
      expect(within(row()).getByText('override')).toBeTruthy();
    });

    it('moves a user to the tier picked from the list', async () => {
      const f = api;
      state.tiers = [makeTier({ name: 'basic', is_default: true }), makeTier({ name: 'extended' })];
      withUser();
      f.mockResolvedValueOnce(ok(user({ tier: 'extended' })));
      withUser({ tier: 'extended' });
      renderAdmin();
      await screen.findByText('alice@example.com');
      const picker = within(row()).getByLabelText(
        'Tier for alice@example.com'
      ) as HTMLSelectElement;
      expect(picker.value).toBe('basic');
      expect(Array.from(picker.options).map((o) => o.value)).toEqual(['basic', 'extended']);
      await fireEvent.change(picker, { target: { value: 'extended' } });
      await waitFor(() =>
        expect(
          (within(row()).getByLabelText('Tier for alice@example.com') as HTMLSelectElement).value
        ).toBe('extended')
      );
      expect(calls()[1][0]).toBe('/admin/users/2/tier');
      expect(calls()[1][1]?.method).toBe('PUT');
      expect(JSON.parse(calls()[1][1]?.body as string)).toEqual({ tier: 'extended' });
      expect(screen.queryByText('Change tier')).toBeNull();
    });

    it("shows the API's refusal and puts the picker back on the user's tier", async () => {
      state.tiers = [makeTier({ name: 'basic', is_default: true }), makeTier({ name: 'extended' })];
      withUser();
      api.mockResolvedValueOnce({
        ok: false,
        status: 404,
        json: async () => ({ detail: 'Tier not found' }),
      });
      renderAdmin();
      await screen.findByText('alice@example.com');
      const picker = within(row()).getByLabelText(
        'Tier for alice@example.com'
      ) as HTMLSelectElement;
      await fireEvent.change(picker, { target: { value: 'extended' } });
      await waitFor(() =>
        expect(screen.getByRole('alert').textContent).toContain('Tier not found')
      );
      expect(picker.value).toBe('basic');
    });

    it('still shows a tier that is missing from the list', async () => {
      withUser({ tier: 'retired' });
      renderAdmin();
      await screen.findByText('alice@example.com');
      const picker = within(row()).getByLabelText(
        'Tier for alice@example.com'
      ) as HTMLSelectElement;
      expect(picker.value).toBe('retired');
    });

    it.each([
      ['hold 3', { mode: 'hold', days: 3 }],
      ['keep', { mode: 'keep', days: null }],
      ['delete', { mode: 'delete', days: null }],
      ['default', { mode: 'default', days: null }],
    ])('overrides retention with "%s"', async (answer, body) => {
      const f = api;
      withUser();
      f.mockResolvedValueOnce(ok(user()));
      withUser();
      vi.stubGlobal(
        'prompt',
        vi.fn(() => answer)
      );
      renderAdmin();
      await screen.findByText('alice@example.com');
      await fireEvent.click(within(row()).getByText('Override retention'));
      await waitFor(() => expect(calls().length).toBe(3));
      expect(calls()[1][0]).toBe('/admin/users/2/retention');
      expect(JSON.parse(calls()[1][1]?.body as string)).toEqual(body);
    });

    it('refuses an answer it cannot read without asking the server', async () => {
      withUser();
      vi.stubGlobal(
        'prompt',
        vi.fn(() => 'for ever')
      );
      renderAdmin();
      await screen.findByText('alice@example.com');
      await fireEvent.click(within(row()).getByText('Override retention'));
      expect((await screen.findByRole('alert')).textContent).toContain('keep, delete, hold');
      expect(calls().length).toBe(1);
    });
  });
});
