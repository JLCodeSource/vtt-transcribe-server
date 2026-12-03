import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';
import RegistrationRequests from '../components/RegistrationRequests.svelte';
import { ok } from './helpers/fetchMock';

const carol = {
  id: 4,
  email: 'carol@example.com',
  provider: 'password',
  email_verified: true,
  requested_at: '2026-12-01T09:30:00Z',
};
const dave = {
  id: 5,
  email: 'dave@example.com',
  provider: 'google',
  email_verified: true,
  requested_at: '2026-12-02T10:00:00Z',
};
const noContent = { ok: true, status: 204, json: async () => ({}) };

const fetchFn = () => fetch as unknown as ReturnType<typeof vi.fn>;
const calls = () => fetchFn().mock.calls as Array<[string, RequestInit?]>;

describe('RegistrationRequests', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn());
    vi.stubGlobal(
      'confirm',
      vi.fn(() => true)
    );
  });

  it('lists pending requests with their count, provider and time', async () => {
    fetchFn().mockResolvedValue(ok({ count: 2, requests: [carol, dave] }));
    render(RegistrationRequests, { token: 'tok' });
    await screen.findByText('carol@example.com');
    expect(screen.getByRole('heading', { name: /pending requests \(2\)/i })).toBeTruthy();
    expect(screen.getByText('google')).toBeTruthy();
    expect(screen.getByText('2026-12-01 09:30')).toBeTruthy();
    expect(calls()[0][0]).toBe('/admin/requests');
    expect((calls()[0][1]?.headers as Record<string, string>).Authorization).toBe('Bearer tok');
  });

  it('marks an unverified request and will not approve it', async () => {
    fetchFn().mockResolvedValue(
      ok({ count: 2, requests: [{ ...carol, email_verified: false }, dave] })
    );
    render(RegistrationRequests, { token: 'tok' });
    await screen.findByText('carol@example.com');
    expect(screen.getByText('unverified')).toBeTruthy();
    expect(screen.getByText('verified')).toBeTruthy();
    expect(
      (screen.getByRole('button', { name: 'Approve carol@example.com' }) as HTMLButtonElement)
        .disabled
    ).toBe(true);
    expect(
      (screen.getByRole('button', { name: 'Approve dave@example.com' }) as HTMLButtonElement)
        .disabled
    ).toBe(false);
    expect(
      (screen.getByRole('button', { name: 'Reject carol@example.com' }) as HTMLButtonElement)
        .disabled
    ).toBe(false);
  });

  it('says when nobody is waiting', async () => {
    fetchFn().mockResolvedValue(ok({ count: 0, requests: [] }));
    render(RegistrationRequests, { token: 'tok' });
    expect(await screen.findByText(/no one is waiting/i)).toBeTruthy();
    expect(screen.getByRole('heading', { name: /pending requests \(0\)/i })).toBeTruthy();
  });

  it('approves a request and reloads the list', async () => {
    const onchange = vi.fn();
    fetchFn()
      .mockResolvedValueOnce(ok({ count: 1, requests: [carol] }))
      .mockResolvedValueOnce(ok({ id: 4, email: 'carol@example.com', approval: 'approved' }))
      .mockResolvedValueOnce(ok({ count: 0, requests: [] }));
    render(RegistrationRequests, { token: 'tok', onchange });
    await fireEvent.click(await screen.findByRole('button', { name: 'Approve carol@example.com' }));
    await screen.findByText(/no one is waiting/i);
    expect(calls()[1][0]).toBe('/admin/requests/4/approve');
    expect(calls()[1][1]?.method).toBe('POST');
    expect(onchange).toHaveBeenCalled();
  });

  it.each([
    ['Reject', 'reject'],
    ['Block', 'block'],
  ])('%ss a request only after confirmation', async (label, action) => {
    fetchFn().mockResolvedValue(ok({ count: 1, requests: [carol] }));
    (confirm as unknown as ReturnType<typeof vi.fn>).mockReturnValueOnce(false);
    render(RegistrationRequests, { token: 'tok' });
    const button = await screen.findByRole('button', { name: `${label} carol@example.com` });
    await fireEvent.click(button);
    expect(calls().some(([, init]) => init?.method === 'POST')).toBe(false);

    fetchFn().mockResolvedValueOnce(noContent);
    await fireEvent.click(button);
    await waitFor(() =>
      expect(
        calls().some(([u, init]) => u === `/admin/requests/4/${action}` && init?.method === 'POST')
      ).toBe(true)
    );
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('carol@example.com'));
  });

  it('shows the server error when an action fails', async () => {
    fetchFn()
      .mockResolvedValueOnce(ok({ count: 1, requests: [carol] }))
      .mockResolvedValueOnce({
        ok: false,
        status: 404,
        json: async () => ({ detail: 'No pending request for this account' }),
      });
    render(RegistrationRequests, { token: 'tok' });
    await fireEvent.click(await screen.findByRole('button', { name: 'Approve carol@example.com' }));
    expect(await screen.findByText('No pending request for this account')).toBeTruthy();
  });
});
