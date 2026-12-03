import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/svelte';
import App from '../App.svelte';

import { installFetchMock, noProviders, ok } from './helpers/fetchMock';

const fetchMock = installFetchMock();

const visit = (hash: string) => window.history.replaceState({}, '', `/${hash}`);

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
