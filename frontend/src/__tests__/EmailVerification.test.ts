import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';
import App from '../App.svelte';
import { installFetchMock, noProviders, ok } from './helpers/fetchMock';

const fetchMock = installFetchMock();
const visit = (hash: string) => window.history.replaceState({}, '', `/${hash}`);
const CHECK = 'Check your email: confirm your address with the link we sent before signing in.';
const bodyOf = (call: unknown[]) => JSON.parse((call[1] as RequestInit).body as string);

async function signUp(email = 'carol@example.com') {
  await fireEvent.click(screen.getByRole('button', { name: /register/i }));
  await fireEvent.input(screen.getByLabelText(/email/i), { target: { value: email } });
  await fireEvent.input(screen.getByLabelText(/password/i), { target: { value: 'password123' } });
  await fireEvent.click(screen.getByRole('button', { name: /create account/i }));
}

describe('email verification in the UI', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    visit('');
  });

  it('asks the new user to check their email instead of signing them in', async () => {
    fetchMock
      .mockResolvedValueOnce(noProviders)
      .mockResolvedValueOnce(ok({ id: 9, email: 'carol@example.com', email_verified: false }));
    render(App);
    await signUp();
    expect(await screen.findByText(/check your email/i)).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledTimes(2); // providers and register: no sign-in request
    expect(localStorage.getItem('access_token')).toBeNull();
  });

  it('signs up with the address alone when the link sets the password, and says to check email', async () => {
    fetchMock
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ providers: [], email_verification: true }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 202,
        json: async () => ({ detail: 'If that address can sign up, we sent it a link.' }),
      });
    render(App);
    await fireEvent.click(screen.getByRole('button', { name: /register/i }));
    await fireEvent.input(screen.getByLabelText(/email/i), {
      target: { value: 'carol@example.com' },
    });
    await fireEvent.click(screen.getByRole('button', { name: /create account/i }));
    expect(await screen.findByText(/check your email/i)).toBeTruthy();
    expect(bodyOf(fetchMock.mock.calls[1])).toEqual({ email: 'carol@example.com' });
    expect(fetchMock).toHaveBeenCalledTimes(2); // providers and register: no sign-in request
    expect(localStorage.getItem('access_token')).toBeNull();
  });

  it('offers to send the link again, to the address typed', async () => {
    fetchMock
      .mockResolvedValueOnce(noProviders)
      .mockResolvedValueOnce(ok({ id: 9, email: 'carol@example.com', email_verified: false }))
      .mockResolvedValueOnce(ok({ detail: 'sent' }));
    render(App);
    await signUp();
    await fireEvent.click(await screen.findByRole('button', { name: /send the link again/i }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    const call = fetchMock.mock.calls[2];
    expect(call[0]).toBe('/auth/resend-verification');
    expect(bodyOf(call)).toEqual({ email: 'carol@example.com' });
  });

  it('shows the check-your-email message when sign-in is refused for it, with the resend button', async () => {
    fetchMock
      .mockResolvedValueOnce(noProviders)
      .mockResolvedValueOnce({ ok: false, status: 403, json: async () => ({ detail: CHECK }) });
    render(App);
    await fireEvent.input(screen.getByLabelText(/email/i), {
      target: { value: 'carol@example.com' },
    });
    await fireEvent.input(screen.getByLabelText(/password/i), { target: { value: 'password123' } });
    await fireEvent.click(screen.getByRole('button', { name: /^sign in$/i }));
    expect(await screen.findByText(CHECK)).toBeTruthy();
    expect(screen.getByRole('button', { name: /send the link again/i })).toBeTruthy();
  });

  async function choosePassword(password: string) {
    await fireEvent.input(screen.getByLabelText('Password'), { target: { value: password } });
    await fireEvent.input(screen.getByLabelText('Repeat password'), {
      target: { value: password },
    });
    await fireEvent.click(screen.getByRole('button', { name: /confirm/i }));
  }

  it('asks for a password from the link in the address bar, and confirms with it', async () => {
    visit('#verify-email=abc123');
    fetchMock
      .mockResolvedValueOnce(noProviders)
      .mockResolvedValueOnce(ok({ email: 'carol@example.com' }));
    render(App);
    expect(await screen.findByRole('heading', { name: /choose your password/i })).toBeTruthy();
    expect(fetchMock.mock.calls.find((c) => c[0] === '/auth/verify-email')).toBeUndefined();
    await choosePassword('chosen-password-1');
    expect(await screen.findByText(/your email is confirmed/i)).toBeTruthy();
    const call = fetchMock.mock.calls.find((c) => c[0] === '/auth/verify-email');
    expect(bodyOf(call as unknown[])).toEqual({ token: 'abc123', password: 'chosen-password-1' });
    expect(window.location.hash).toBe('');
  });

  it('says so when the link no longer works, and keeps the form', async () => {
    visit('#verify-email=old');
    fetchMock.mockResolvedValueOnce(noProviders).mockResolvedValueOnce({
      ok: false,
      status: 400,
      json: async () => ({ detail: 'This link is not valid or has expired. Ask for a new one.' }),
    });
    render(App);
    await screen.findByRole('heading', { name: /choose your password/i });
    await choosePassword('chosen-password-1');
    expect(await screen.findByText(/not valid or has expired/i)).toBeTruthy();
    expect(screen.getByLabelText('Password')).toBeTruthy();
  });
});
