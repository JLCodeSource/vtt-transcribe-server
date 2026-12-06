import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';
import Login from '../components/Login.svelte';

import { installFetchMock, noProviders } from './helpers/fetchMock';

// Mock fetch globally
const fetchMock = installFetchMock();

describe('Login', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // Mock OAuth providers fetch that happens on mount
    fetchMock.mockResolvedValue(noProviders);
  });

  it('renders login form', () => {
    render(Login);
    expect(screen.getByRole('heading', { name: /Sign In/i })).toBeTruthy();
    expect(screen.getByLabelText(/email/i)).toBeTruthy();
    expect(screen.getByLabelText(/password/i)).toBeTruthy();
    expect(screen.queryByLabelText(/username/i)).toBeNull();
  });

  it('shows register link when onregister is provided', () => {
    const onregister = vi.fn();
    render(Login, { props: { onregister } });
    expect(screen.getByText(/Don't have an account/i)).toBeTruthy();
    expect(screen.getByText(/Register/i)).toBeTruthy();
  });

  it('hides register link when onregister is not provided', () => {
    render(Login);
    expect(screen.queryByText(/Don't have an account/i)).toBeFalsy();
    expect(screen.queryByText(/Register/i)).toBeFalsy();
  });

  it('calls onlogin callback when form is submitted', async () => {
    const onlogin = vi.fn();
    render(Login, { props: { onlogin } });

    const emailInput = screen.getByLabelText(/email/i) as HTMLInputElement;
    const passwordInput = screen.getByLabelText(/password/i) as HTMLInputElement;
    const submitButton = screen.getByRole('button', { name: /sign in/i });

    expect(emailInput.type).toBe('email');
    await fireEvent.input(emailInput, { target: { value: 'test@example.com' } });
    await fireEvent.input(passwordInput, { target: { value: 'password123' } });
    await fireEvent.click(submitButton);

    expect(onlogin).toHaveBeenCalledWith(
      expect.objectContaining({
        detail: {
          email: 'test@example.com',
          password: 'password123',
        },
      })
    );
  });

  it('shows error message when provided', () => {
    render(Login, { props: { error: 'Invalid credentials' } });
    expect(screen.getByText(/Invalid credentials/i)).toBeTruthy();
  });

  it('disables submit button when loading', () => {
    render(Login, { props: { loading: true } });
    const submitButton = screen.getByRole('button', { name: /signing in/i });
    expect(submitButton).toHaveProperty('disabled', true);
  });

  it('switches to register mode when register link is clicked', async () => {
    const onregister = vi.fn();
    render(Login, { props: { onregister } });

    const registerLink = screen.getByText(/Register/i);
    await fireEvent.click(registerLink);

    expect(screen.getByRole('heading', { name: /Create Account/i })).toBeTruthy();
    expect(screen.getByLabelText(/email/i)).toBeTruthy();
  });

  it('calls onregister callback when register form is submitted', async () => {
    const onregister = vi.fn();
    render(Login, { props: { onregister } });

    await fireEvent.click(screen.getByText(/Register/i));

    expect(screen.queryByLabelText(/username/i)).toBeNull();
    const emailInput = screen.getByLabelText(/email/i) as HTMLInputElement;
    const passwordInput = screen.getByLabelText(/password/i) as HTMLInputElement;
    const submitButton = screen.getByRole('button', { name: /create account/i });

    await fireEvent.input(emailInput, { target: { value: 'newuser@example.com' } });
    await fireEvent.input(passwordInput, { target: { value: 'password123' } });
    await fireEvent.click(submitButton);

    expect(onregister).toHaveBeenCalledWith(
      expect.objectContaining({
        detail: {
          email: 'newuser@example.com',
          password: 'password123',
        },
      })
    );
  });

  describe('OAuth providers', () => {
    const providers = (names: unknown) => ({ ok: true, json: async () => ({ providers: names }) });

    it('offers a button per provider the server lists, with its icon and a capitalised name', async () => {
      fetchMock.mockResolvedValue(providers(['google', 'github', 'microsoft', 'okta']));
      render(Login);

      for (const [name, icon] of [
        ['Google', '🔍'],
        ['Github', '🐙'],
        ['Microsoft', '🪟'],
        ['Okta', '🔐'], // an unknown provider gets the generic key icon
      ]) {
        const button = await screen.findByRole('button', { name: `${icon} Continue with ${name}` });
        expect(button).toBeTruthy();
      }
      expect(fetchMock).toHaveBeenCalledWith('/oauth/providers');
    });

    it('sends the browser to the provider login URL on click', async () => {
      fetchMock.mockResolvedValue(providers(['github']));
      const original = window.location;
      const location = { href: 'http://localhost/' };
      Object.defineProperty(window, 'location', { value: location, configurable: true });
      try {
        render(Login);
        await fireEvent.click(await screen.findByRole('button', { name: /continue with github/i }));
        expect(location.href).toBe('/oauth/login/github');
      } finally {
        Object.defineProperty(window, 'location', { value: original, configurable: true });
      }
    });

    it('shows no OAuth section when the response has no providers key', async () => {
      fetchMock.mockResolvedValue({ ok: true, json: async () => ({}) });
      render(Login);
      await waitFor(() => expect(fetchMock).toHaveBeenCalled());
      expect(screen.queryByText(/continue with/i)).toBeNull();
    });

    it('shows no OAuth section when the providers request fails', async () => {
      fetchMock.mockRejectedValue(new Error('offline'));
      render(Login);
      await waitFor(() => expect(fetchMock).toHaveBeenCalled());
      expect(screen.queryByText(/continue with/i)).toBeNull();
      expect(screen.getByRole('heading', { name: /Sign In/i })).toBeTruthy();
    });
  });

  describe('when sign-up is confirmed by an emailed link', () => {
    const linkMode = {
      ok: true,
      json: async () => ({ providers: [], email_verification: true }),
    };

    it('leaves the password to the link: no password field at sign-up, and none is sent', async () => {
      fetchMock.mockResolvedValue(linkMode);
      const onregister = vi.fn();
      render(Login, { props: { onregister } });
      await fireEvent.click(screen.getByRole('button', { name: /register/i }));
      await waitFor(() => expect(screen.queryByLabelText(/password/i)).toBeNull());
      expect(screen.getByText(/choose your password when you confirm/i)).toBeTruthy();
      await fireEvent.input(screen.getByLabelText(/email/i), {
        target: { value: 'a@example.com' },
      });
      await fireEvent.click(screen.getByRole('button', { name: /create account/i }));
      expect(onregister).toHaveBeenCalledWith(
        expect.objectContaining({ detail: { email: 'a@example.com' } })
      );
    });

    it('still asks for the password when signing in', async () => {
      fetchMock.mockResolvedValue(linkMode);
      render(Login, { props: { onregister: vi.fn() } });
      expect(await screen.findByLabelText(/password/i)).toBeTruthy();
    });
  });
});
