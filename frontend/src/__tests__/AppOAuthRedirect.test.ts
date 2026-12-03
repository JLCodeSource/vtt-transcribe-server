import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/svelte';
import App from '../App.svelte';

import { installFetchMock, noProviders } from './helpers/fetchMock';

const fetchMock = installFetchMock();

const visit = (hash: string) => window.history.replaceState({}, '', `/${hash}`);

describe('OAuth redirect: error codes in the URL fragment', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    fetchMock.mockResolvedValue(noProviders);
  });
  afterEach(() => visit(''));

  it.each([
    ['oauth_failed', /Authentication failed\. Please try again/],
    ['no_email', /couldn't retrieve your email address/],
    ['invalid_provider', /Invalid authentication provider/],
    ['email_unverified', /did not confirm your email address/],
    ['account_disabled', /account has been deactivated/],
    ['registration_blocked', /cannot register here/],
    ['account_mismatch', /already registered with a different login method/],
  ])('explains #error=%s on the sign-in page', async (code, message) => {
    visit(`#error=${code}`);
    render(App);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(message);
    expect(screen.getByRole('heading', { name: /Sign In/i })).toBeTruthy();
  });

  it('falls back to showing the raw code for an error it has no message for', async () => {
    visit('#error=something_new');
    render(App);
    expect((await screen.findByRole('alert')).textContent).toContain(
      'OAuth login failed: something_new'
    );
  });

  it('clears the fragment after showing an error', async () => {
    visit('#error=oauth_failed');
    render(App);
    await screen.findByRole('alert');
    expect(window.location.hash).toBe('');
  });

  it('does not call /auth/me or sign in when the fragment carries an error', async () => {
    visit('#error=account_disabled&token=t&email=a%40example.com');
    render(App);
    await screen.findByRole('alert');
    expect(fetchMock.mock.calls.map((c) => c[0])).toEqual(['/oauth/providers']);
    expect(localStorage.getItem('access_token')).toBeNull();
  });
});

describe('OAuth redirect: #token=...&email=...', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });
  afterEach(() => visit(''));

  it('verifies the token against /auth/me before signing in, and clears the fragment', async () => {
    visit('#token=oauth-token&email=carol%40example.com');
    fetchMock.mockResolvedValueOnce(noProviders).mockResolvedValueOnce({
      ok: true,
      json: async () => ({ email: 'carol@example.com' }),
    });
    render(App);
    await waitFor(() => expect(localStorage.getItem('access_token')).toBe('oauth-token'));
    const [url, init] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(url).toBe('/auth/me');
    expect(init.headers).toEqual({ Authorization: 'Bearer oauth-token' });
    expect(localStorage.getItem('email')).toBe('carol@example.com');
    expect(window.location.hash).toBe('');
  });

  it('rejects a token the server does not accept, stores nothing and clears the fragment', async () => {
    visit('#token=stale&email=carol%40example.com');
    fetchMock.mockResolvedValueOnce(noProviders).mockResolvedValueOnce({
      ok: false,
      status: 401,
      json: async () => ({ detail: 'Invalid token' }),
    });
    render(App);
    expect((await screen.findByRole('alert')).textContent).toContain(
      'OAuth login failed: invalid or expired token'
    );
    expect(localStorage.getItem('access_token')).toBeNull();
    expect(localStorage.getItem('email')).toBeNull();
    expect(window.location.hash).toBe('');
  });

  it('reports an unreachable server while verifying the token', async () => {
    visit('#token=oauth-token&email=carol%40example.com');
    fetchMock.mockResolvedValueOnce(noProviders).mockRejectedValueOnce(new Error('offline'));
    render(App);
    expect((await screen.findByRole('alert')).textContent).toContain(
      'OAuth login failed: unable to verify token'
    );
    expect(localStorage.getItem('access_token')).toBeNull();
  });

  // Characterisation of a bug: a fragment with a token but no email is ignored without a message,
  // and the token stays in the address bar and the history.
  it('ignores a token without an email and leaves it in the URL (bug)', async () => {
    visit('#token=lonely-token');
    fetchMock.mockResolvedValue(noProviders);
    render(App);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/oauth/providers'));
    expect(screen.getByRole('heading', { name: /Sign In/i })).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(localStorage.getItem('access_token')).toBeNull();
    expect(window.location.hash).toBe('#token=lonely-token');
  });
});

describe('Restoring a stored session', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    visit('');
    localStorage.setItem('access_token', 'old-token');
    localStorage.setItem('email', 'carol@example.com');
    localStorage.setItem('username', 'legacy');
  });

  it('forgets a stored session the server rejects', async () => {
    fetchMock
      .mockResolvedValueOnce(noProviders)
      .mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({}) });
    render(App);
    await waitFor(() => expect(localStorage.getItem('access_token')).toBeNull());
    expect(localStorage.getItem('email')).toBeNull();
    expect(localStorage.getItem('username')).toBeNull();
    expect(screen.getByRole('heading', { name: /Sign In/i })).toBeTruthy();
  });

  it('forgets a stored session when the server cannot be reached', async () => {
    fetchMock.mockResolvedValueOnce(noProviders).mockRejectedValueOnce(new Error('offline'));
    render(App);
    await waitFor(() => expect(localStorage.getItem('access_token')).toBeNull());
    expect(screen.getByRole('heading', { name: /Sign In/i })).toBeTruthy();
  });
});
