import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/svelte';
import App from '../App.svelte';

import { installFetchMock, noProviders, ok } from './helpers/fetchMock';

const fetchMock = installFetchMock();

const visit = (hash: string) => window.history.replaceState({}, '', `/${hash}`);
const urls = () => fetchMock.mock.calls.map((c) => c[0] as string);

describe('OAuth redirect: a token with no email in the fragment', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });
  afterEach(() => visit(''));

  it('clears the fragment and signs in with the email /auth/me returns', async () => {
    visit('#token=oauth-token');
    fetchMock.mockImplementation(async (url: string) =>
      url === '/auth/me'
        ? ok({ email: 'dana@example.com', is_superuser: false, must_change_password: false })
        : noProviders
    );
    render(App);
    await waitFor(() => expect(localStorage.getItem('access_token')).toBe('oauth-token'));
    expect(localStorage.getItem('email')).toBe('dana@example.com');
    expect(window.location.hash).toBe('');
  });

  it('clears the fragment and shows an error when /auth/me rejects the token', async () => {
    visit('#token=bad-token');
    fetchMock.mockImplementation(async (url: string) =>
      url === '/auth/me' ? { ok: false, status: 401, json: async () => ({}) } : noProviders
    );
    render(App);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/OAuth login failed/);
    expect(window.location.hash).toBe('');
    expect(localStorage.getItem('access_token')).toBeNull();
  });
});

describe('Start-up with a stored token', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    localStorage.setItem('access_token', 'stored-token');
    localStorage.setItem('email', 'erin@example.com');
  });

  it('shows a loading state, not the upload page, until the account state is known', async () => {
    let releaseMe: (v: unknown) => void = () => {};
    const mePending = new Promise((resolve) => (releaseMe = resolve));
    let meCalls = 0;
    fetchMock.mockImplementation(async (url: string) => {
      if (url === '/auth/me') {
        meCalls += 1;
        if (meCalls === 1) return ok({ email: 'erin@example.com' }); // the session restore
        return mePending; // the account state, still pending
      }
      return ok({ engines: [], diarizers: [], max_speakers: 2 });
    });
    render(App);
    await waitFor(() => expect(meCalls).toBe(2));
    expect(screen.getByRole('status').textContent).toMatch(/loading/i);
    expect(screen.queryByText(/Drop your video or audio files here/i)).toBeNull();
    expect(urls()).not.toContain('/api/engines');
    releaseMe(
      ok({
        email: 'erin@example.com',
        is_superuser: false,
        must_change_password: false,
        approval: 'pending',
      })
    );
    expect((await screen.findAllByText(/approv/i)).length).toBeGreaterThan(0);
    expect(urls()).not.toContain('/api/engines');
  });
});
