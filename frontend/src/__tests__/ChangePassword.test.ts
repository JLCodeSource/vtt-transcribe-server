import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';
import Profile from '../components/Profile.svelte';
import { changePassword } from '../api';
import { ok, makeProfile } from './helpers/fetchMock';

// The server ends every older session when a password changes and answers change-password with a fresh token.
describe('changing the password keeps the caller signed in', () => {
  beforeEach(() => vi.stubGlobal('fetch', vi.fn()));
  afterEach(() => vi.unstubAllGlobals());

  it('changePassword returns the new token', async () => {
    (fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce(
      ok({ access_token: 'fresh', token_type: 'bearer' })
    );
    const result = await changePassword('old', 'current-pass', 'brand-new-pass');
    expect(result.access_token).toBe('fresh');
  });

  it('the profile page hands the new token to the app', async () => {
    (fetch as ReturnType<typeof vi.fn>).mockImplementation(async (url: string) =>
      url === '/auth/change-password'
        ? ok({ access_token: 'fresh', token_type: 'bearer' })
        : url === '/api/profile'
          ? ok(makeProfile())
          : ok([])
    );
    const ontokenchange = vi.fn();
    render(Profile, { token: 'old', ontokenchange });
    await fireEvent.input(await screen.findByLabelText('Current password'), {
      target: { value: 'current-pass' },
    });
    await fireEvent.input(screen.getByLabelText('New password'), {
      target: { value: 'brand-new-pass' },
    });
    await fireEvent.click(screen.getByText('Change password'));
    await waitFor(() => expect(ontokenchange).toHaveBeenCalledWith('fresh'));
  });
});
