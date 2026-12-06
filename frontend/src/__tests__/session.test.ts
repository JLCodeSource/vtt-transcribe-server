import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

vi.mock('../api', () => ({
  fetchMe: vi.fn(),
  verifyEmail: vi.fn(),
  changePassword: vi.fn(),
}));

import { changePassword, fetchMe, verifyEmail } from '../api';
import {
  changeSessionPassword,
  clearStoredSession,
  confirmEmailAddress,
  loadAccount,
  resolveStartup,
  storeSession,
  storeToken,
} from '../lib/session';

const visit = (hash: string) => window.history.replaceState({}, '', `/${hash}`);
const me = (over = {}) => ({
  id: 1,
  is_active: true,
  email: 'dana@example.com',
  is_superuser: false,
  must_change_password: false,
  approval: 'approved',
  ...over,
});
const fetchMock = vi.fn();

beforeEach(() => {
  vi.resetAllMocks();
  vi.stubGlobal('fetch', fetchMock);
  localStorage.clear();
  visit('');
});
afterEach(() => {
  vi.unstubAllGlobals();
  visit('');
});

describe('storage', () => {
  it('storeToken keeps only the token', () => {
    storeToken('t1');
    expect(localStorage.getItem('access_token')).toBe('t1');
    expect(localStorage.getItem('email')).toBeNull();
  });

  it('storeSession keeps token and email and drops the pre-0.4 username', () => {
    localStorage.setItem('username', 'old');
    storeSession('t1', 'dana@example.com');
    expect(localStorage.getItem('access_token')).toBe('t1');
    expect(localStorage.getItem('email')).toBe('dana@example.com');
    expect(localStorage.getItem('username')).toBeNull();
  });

  it('clearStoredSession removes token, email and username', () => {
    storeSession('t1', 'dana@example.com');
    localStorage.setItem('username', 'old');
    clearStoredSession();
    expect(localStorage.length).toBe(0);
  });
});

describe('resolveStartup: nothing to restore', () => {
  it('returns none with no fragment and no stored session', async () => {
    expect(await resolveStartup()).toEqual({ kind: 'none' });
  });

  it('returns none when only one of token and email is stored', async () => {
    localStorage.setItem('access_token', 't');
    expect(await resolveStartup()).toEqual({ kind: 'none' });
    expect(fetchMe).not.toHaveBeenCalled();
  });
});

describe('resolveStartup: stored session', () => {
  beforeEach(() => {
    localStorage.setItem('access_token', 'stored');
    localStorage.setItem('email', 'dana@example.com');
  });

  it('restores a token /auth/me accepts, without writing storage again', async () => {
    vi.mocked(fetchMe).mockResolvedValue(me());
    expect(await resolveStartup()).toEqual({
      kind: 'signed-in',
      token: 'stored',
      email: 'dana@example.com',
      fresh: false,
    });
    expect(fetchMe).toHaveBeenCalledWith('stored');
  });

  it('clears the stored session when the token is rejected', async () => {
    vi.mocked(fetchMe).mockRejectedValue(new Error('401'));
    expect(await resolveStartup()).toEqual({ kind: 'none' });
    expect(localStorage.getItem('access_token')).toBeNull();
    expect(localStorage.getItem('email')).toBeNull();
  });
});

describe('resolveStartup: OAuth fragment', () => {
  it('signs in with the fragment email and clears the fragment', async () => {
    visit('#token=oauth&email=a%40example.com');
    fetchMock.mockResolvedValue({ ok: true, json: async () => ({}) });
    expect(await resolveStartup()).toEqual({
      kind: 'signed-in',
      token: 'oauth',
      email: 'a@example.com',
      fresh: true,
    });
    expect(fetchMock).toHaveBeenCalledWith('/auth/me', {
      headers: { Authorization: 'Bearer oauth' },
    });
    expect(window.location.hash).toBe('');
  });

  it('takes the email from /auth/me when the fragment has none', async () => {
    visit('#token=oauth');
    fetchMock.mockResolvedValue({ ok: true, json: async () => ({ email: 'dana@example.com' }) });
    expect(await resolveStartup()).toMatchObject({ kind: 'signed-in', email: 'dana@example.com' });
  });

  it('reports an invalid token', async () => {
    visit('#token=bad&email=a%40example.com');
    fetchMock.mockResolvedValue({ ok: false, json: async () => ({}) });
    expect(await resolveStartup()).toEqual({
      kind: 'error',
      message: 'OAuth login failed: invalid or expired token',
    });
    expect(window.location.hash).toBe('');
  });

  it('reports an invalid token when no email can be found', async () => {
    visit('#token=bad');
    fetchMock.mockResolvedValue({ ok: false, json: async () => ({}) });
    expect(await resolveStartup()).toMatchObject({ kind: 'error' });
  });

  it('reports a network failure', async () => {
    visit('#token=oauth');
    fetchMock.mockRejectedValue(new Error('offline'));
    expect(await resolveStartup()).toEqual({
      kind: 'error',
      message: 'OAuth login failed: unable to verify token',
    });
  });

  it('maps a known OAuth error code to a friendly message', async () => {
    visit('#error=account_disabled');
    expect(await resolveStartup()).toEqual({
      kind: 'error',
      message: 'This account has been deactivated. Please contact an administrator.',
    });
    expect(window.location.hash).toBe('');
  });

  it('names an unknown OAuth error code', async () => {
    visit('#error=weird');
    expect(await resolveStartup()).toEqual({
      kind: 'error',
      message: 'OAuth login failed: weird',
    });
  });
});

describe('resolveStartup: email-verification fragment', () => {
  it('asks for a password instead of confirming at once, and clears the fragment', async () => {
    visit('#verify-email=tok');
    expect(await resolveStartup()).toEqual({ kind: 'confirm-email', token: 'tok' });
    expect(verifyEmail).not.toHaveBeenCalled(); // the person confirming chooses the password first
    expect(window.location.hash).toBe('');
  });

  it('beats a stored session', async () => {
    localStorage.setItem('access_token', 'stored');
    localStorage.setItem('email', 'dana@example.com');
    visit('#verify-email=tok');
    expect(await resolveStartup()).toMatchObject({ kind: 'confirm-email' });
    expect(fetchMe).not.toHaveBeenCalled();
  });
});

describe('confirmEmailAddress', () => {
  it('sends the token with the chosen password and says an administrator must approve', async () => {
    vi.mocked(verifyEmail).mockResolvedValue(me());
    expect(await confirmEmailAddress('tok', 'chosen-password')).toBe(
      'Your email is confirmed. You can sign in once an administrator approves it.'
    );
    expect(verifyEmail).toHaveBeenCalledWith('tok', 'chosen-password');
  });

  it('passes the failure on', async () => {
    vi.mocked(verifyEmail).mockRejectedValue(new Error('Link expired'));
    await expect(confirmEmailAddress('tok', 'chosen-password')).rejects.toThrow('Link expired');
  });
});

describe('loadAccount', () => {
  it('reads admin, forced password change and pending approval from /auth/me', async () => {
    vi.mocked(fetchMe).mockResolvedValue(
      me({ is_superuser: true, must_change_password: true, approval: 'pending' })
    );
    expect(await loadAccount('t')).toEqual({
      isAdmin: true,
      mustChangePassword: true,
      isPending: false, // an administrator is never held for approval
    });
  });

  it('marks a pending non-admin account', async () => {
    vi.mocked(fetchMe).mockResolvedValue(me({ approval: 'pending' }));
    expect(await loadAccount('t')).toEqual({
      isAdmin: false,
      mustChangePassword: false,
      isPending: true,
    });
  });

  it('lets a failure propagate so the caller can decide', async () => {
    vi.mocked(fetchMe).mockRejectedValue(new Error('boom'));
    await expect(loadAccount('t')).rejects.toThrow('boom');
  });
});

describe('changeSessionPassword', () => {
  it('returns the new token the server issues, leaving storage to the caller', async () => {
    vi.mocked(changePassword).mockResolvedValue({ access_token: 'fresh' });
    expect(await changeSessionPassword('old', 'cur', 'next')).toBe('fresh');
    expect(changePassword).toHaveBeenCalledWith('old', 'cur', 'next');
    expect(localStorage.getItem('access_token')).toBeNull();
  });

  it('lets a refusal propagate', async () => {
    vi.mocked(changePassword).mockRejectedValue(new Error('wrong password'));
    await expect(changeSessionPassword('old', 'cur', 'next')).rejects.toThrow('wrong password');
  });
});
