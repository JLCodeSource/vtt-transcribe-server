import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';
import App from '../App.svelte';

import { installFetchMock, noProviders } from './helpers/fetchMock';

// Mock fetch globally
const fetchMock = installFetchMock();

describe('App with Auth Integration', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  it('shows login form when not authenticated', () => {
    // Mock OAuth providers fetch
    fetchMock.mockResolvedValue({
      ok: false,
      json: async () => ({ providers: [] }),
    });

    render(App);
    expect(screen.getByRole('heading', { name: /Sign In/i })).toBeTruthy();
    expect(screen.getByText(/Register/i)).toBeTruthy();
  });

  it('registers a new user and logs in', async () => {
    fetchMock
      .mockResolvedValueOnce(noProviders)
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ id: 1, email: 'newuser@example.com' }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ access_token: 'new-user-token', token_type: 'bearer' }),
      });

    render(App);

    const registerToggle = screen.getByRole('button', { name: /register/i });
    await fireEvent.click(registerToggle);

    const emailInput = screen.getByLabelText(/email/i) as HTMLInputElement;
    const passwordInput = screen.getByLabelText(/password/i) as HTMLInputElement;
    const submitButton = screen.getByRole('button', { name: /create account/i });

    await fireEvent.input(emailInput, { target: { value: 'newuser@example.com' } });
    await fireEvent.input(passwordInput, { target: { value: 'password123' } });
    await fireEvent.click(submitButton);

    await waitFor(() => {
      expect(screen.getByText(/Drop your video or audio files here/i)).toBeTruthy();
    });

    expect(localStorage.getItem('access_token')).toBe('new-user-token');
    const [, registerInit] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(JSON.parse(registerInit.body as string)).toEqual({
      email: 'newuser@example.com',
      password: 'password123',
    });
    const [, tokenInit] = fetchMock.mock.calls[2] as [string, RequestInit];
    expect(String(tokenInit.body)).toBe('username=newuser%40example.com&password=password123');
  });

  it('shows registration error when register call fails', async () => {
    fetchMock.mockResolvedValueOnce(noProviders).mockResolvedValueOnce({
      ok: false,
      status: 400,
      json: async () => ({ detail: 'Email already registered' }),
    });

    render(App);

    const registerToggle = screen.getByRole('button', { name: /register/i });
    await fireEvent.click(registerToggle);

    const emailInput = screen.getByLabelText(/email/i) as HTMLInputElement;
    const passwordInput = screen.getByLabelText(/password/i) as HTMLInputElement;
    const submitButton = screen.getByRole('button', { name: /create account/i });

    await fireEvent.input(emailInput, { target: { value: 'existing@example.com' } });
    await fireEvent.input(passwordInput, { target: { value: 'password123' } });
    await fireEvent.click(submitButton);

    await waitFor(() => {
      expect(screen.getByText(/Email already registered/i)).toBeTruthy();
    });
  });

  it('hides file upload when not authenticated', () => {
    // Mock OAuth providers fetch
    fetchMock.mockResolvedValue({
      ok: false,
      json: async () => ({ providers: [] }),
    });

    render(App);
    expect(screen.queryByText(/Drop your video or audio files here/i)).toBeFalsy();
  });

  it('shows file upload after successful login', async () => {
    // Mock OAuth providers fetch on Login mount, then login request
    fetchMock.mockResolvedValueOnce(noProviders).mockResolvedValueOnce({
      ok: true,
      json: async () => ({ access_token: 'fake-token', token_type: 'bearer' }),
    });

    render(App);

    const emailInput = screen.getByLabelText(/email/i) as HTMLInputElement;
    const passwordInput = screen.getByLabelText(/password/i) as HTMLInputElement;
    const submitButton = screen.getByRole('button', { name: /sign in/i });

    await fireEvent.input(emailInput, { target: { value: 'test@example.com' } });
    await fireEvent.input(passwordInput, { target: { value: 'password123' } });
    await fireEvent.click(submitButton);

    await waitFor(() => {
      expect(screen.getByText(/Drop your video or audio files here/i)).toBeTruthy();
    });
  });

  it('shows error message on failed login', async () => {
    // Mock OAuth providers fetch, then failed login request
    fetchMock.mockResolvedValueOnce(noProviders).mockResolvedValueOnce({
      ok: false,
      status: 401,
      json: async () => ({ detail: 'Incorrect email or password' }),
    });

    render(App);

    const emailInput = screen.getByLabelText(/email/i) as HTMLInputElement;
    const passwordInput = screen.getByLabelText(/password/i) as HTMLInputElement;
    const submitButton = screen.getByRole('button', { name: /sign in/i });

    await fireEvent.input(emailInput, { target: { value: 'test@example.com' } });
    await fireEvent.input(passwordInput, { target: { value: 'wrongpassword' } });
    await fireEvent.click(submitButton);

    await waitFor(() => {
      expect(screen.getByText(/Incorrect email or password/i)).toBeTruthy();
    });
  });

  it('updates UserMenu with the email after login', async () => {
    // Mock OAuth providers fetch, then login request
    fetchMock.mockResolvedValueOnce(noProviders).mockResolvedValueOnce({
      ok: true,
      json: async () => ({ access_token: 'fake-token', token_type: 'bearer' }),
    });

    render(App);

    const emailInput = screen.getByLabelText(/email/i) as HTMLInputElement;
    const passwordInput = screen.getByLabelText(/password/i) as HTMLInputElement;
    const submitButton = screen.getByRole('button', { name: /sign in/i });

    await fireEvent.input(emailInput, { target: { value: 'test@example.com' } });
    await fireEvent.input(passwordInput, { target: { value: 'password123' } });
    await fireEvent.click(submitButton);

    await waitFor(() => {
      expect(screen.getByText('test@example.com')).toBeTruthy();
    });
  });

  it('persists token in localStorage after login', async () => {
    // Mock OAuth providers fetch, then login request
    fetchMock.mockResolvedValueOnce(noProviders).mockResolvedValueOnce({
      ok: true,
      json: async () => ({ access_token: 'fake-token-12345', token_type: 'bearer' }),
    });

    render(App);

    const emailInput = screen.getByLabelText(/email/i) as HTMLInputElement;
    const passwordInput = screen.getByLabelText(/password/i) as HTMLInputElement;
    const submitButton = screen.getByRole('button', { name: /sign in/i });

    await fireEvent.input(emailInput, { target: { value: 'test@example.com' } });
    await fireEvent.input(passwordInput, { target: { value: 'password123' } });
    await fireEvent.click(submitButton);

    await waitFor(() => {
      expect(localStorage.getItem('access_token')).toBe('fake-token-12345');
    });
  });

  it('restores session from localStorage on mount', async () => {
    localStorage.setItem('access_token', 'existing-token');
    localStorage.setItem('email', 'user@example.com');

    // When App mounts, Login initially renders (isAuthenticated=false) and fetches OAuth providers
    // Then App's onMount validates token with /auth/me
    // If valid, Login unmounts (no longer authenticated state)
    fetchMock
      .mockResolvedValueOnce(noProviders) // Login's OAuth providers fetch
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ email: 'user@example.com' }),
      }); // App's /auth/me

    render(App);

    // Should skip login form and show file upload after validation
    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: /Sign In/i })).toBeFalsy();
      expect(screen.getByText(/Drop your video or audio files here/i)).toBeTruthy();
      expect(screen.getByText('user@example.com')).toBeTruthy();
    });
  });

  it('clears token and shows login on logout', async () => {
    localStorage.setItem('access_token', 'existing-token');
    localStorage.setItem('email', 'user@example.com');

    // Initial: OAuth providers fetch, then /auth/me validates session
    // After logout: OAuth providers fetch again when Login re-renders
    fetchMock
      .mockResolvedValueOnce(noProviders) // Initial OAuth providers
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ email: 'user@example.com' }),
      }) // /auth/me validation
      .mockResolvedValueOnce(noProviders); // OAuth providers after logout

    render(App);

    // Wait for session to restore
    await waitFor(() => {
      expect(screen.getByText('user@example.com')).toBeTruthy();
    });

    // Click user menu to open dropdown
    const userButton = screen.getByLabelText(/User menu/i);
    await fireEvent.click(userButton);

    // Click logout button
    const logoutButton = screen.getByText(/Logout/i);
    await fireEvent.click(logoutButton);

    await waitFor(() => {
      expect(localStorage.getItem('access_token')).toBeNull();
      expect(screen.getByRole('heading', { name: /Sign In/i })).toBeTruthy();
    });
  });
});

describe('OAuth sign-in', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  it('signs in from the redirect, which carries the email', async () => {
    window.history.replaceState({}, '', '/#token=oauth-token&email=carol%40example.com');
    fetchMock.mockResolvedValueOnce(noProviders).mockResolvedValueOnce({
      ok: true,
      json: async () => ({ email: 'carol@example.com' }),
    });
    render(App);
    await waitFor(() => expect(screen.getByText('carol@example.com')).toBeTruthy());
    expect(localStorage.getItem('email')).toBe('carol@example.com');
    expect(localStorage.getItem('username')).toBeNull();
  });

  it('explains an unverified provider email', async () => {
    window.history.replaceState({}, '', '/#error=email_unverified');
    fetchMock.mockResolvedValue(noProviders);
    render(App);
    expect(await screen.findByText(/did not confirm your email address/i)).toBeTruthy();
  });
});

describe('Privacy notice links', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  it('opens the privacy notice from the sign-in page and returns', async () => {
    fetchMock.mockResolvedValue(noProviders);
    render(App);

    await fireEvent.click(screen.getByRole('button', { name: /privacy notice/i }));
    expect(screen.getByRole('heading', { name: /privacy notice/i })).toBeTruthy();

    await fireEvent.click(screen.getByRole('button', { name: /back/i }));
    expect(screen.getByRole('heading', { name: /sign in/i })).toBeTruthy();
  });

  it('links the privacy notice from the footer when signed in', async () => {
    localStorage.setItem('access_token', 'tok');
    localStorage.setItem('email', 'alice@example.com');
    fetchMock.mockImplementation(async (url: string) => ({
      ok: true,
      json: async () =>
        String(url).includes('/api/engines')
          ? { engines: [] }
          : { is_superuser: false, must_change_password: false },
    }));
    render(App);

    await screen.findByText(/Drop your video or audio files here/i); // the stored session is restored
    await fireEvent.click(screen.getByRole('button', { name: /privacy notice/i }));
    expect(await screen.findByRole('heading', { name: /privacy notice/i })).toBeTruthy();
  });
});

describe('Waiting for approval', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  const me = (approval: string) => ({
    email: 'carol@example.com',
    is_superuser: false,
    must_change_password: false,
    approval,
  });

  it('shows a pending account the waiting screen instead of the app', async () => {
    localStorage.setItem('access_token', 'tok');
    localStorage.setItem('email', 'carol@example.com');
    fetchMock.mockImplementation(async (url: string) => ({
      ok: true,
      json: async () => (String(url).includes('/api/engines') ? { engines: [] } : me('pending')),
    }));
    render(App);

    expect(await screen.findByRole('heading', { name: /waiting for approval/i })).toBeTruthy();
    expect(screen.getByText(/carol@example.com/)).toBeTruthy();
    expect(screen.queryByText(/Drop your video or audio files here/i)).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: /sign out/i }));
    await waitFor(() => expect(screen.getByRole('heading', { name: /Sign In/i })).toBeTruthy());
    expect(localStorage.getItem('access_token')).toBeNull();
  });

  it('lets a waiting user check again and go in once approved', async () => {
    localStorage.setItem('access_token', 'tok');
    localStorage.setItem('email', 'carol@example.com');
    let approval = 'pending';
    fetchMock.mockImplementation(async (url: string) => ({
      ok: true,
      json: async () => (String(url).includes('/api/engines') ? { engines: [] } : me(approval)),
    }));
    render(App);

    await screen.findByRole('heading', { name: /waiting for approval/i });
    approval = 'approved';
    await fireEvent.click(screen.getByRole('button', { name: /check again/i }));
    expect(await screen.findByText(/Drop your video or audio files here/i)).toBeTruthy();
  });

  it('explains a blocked OAuth sign-up', async () => {
    window.history.replaceState({}, '', '/#error=registration_blocked');
    fetchMock.mockResolvedValue(noProviders);
    render(App);
    expect(await screen.findByText(/cannot register here/i)).toBeTruthy();
  });
});
