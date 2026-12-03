import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen } from '@testing-library/svelte';
import Profile from '../components/Profile.svelte';
import { ok, makeProfile } from './helpers/fetchMock';

// A profile response that lacks a field the page reads (an older server, a bad proxy) must not leave the page on
// "Loading…" for ever: the person needs to be told something is wrong.
describe('the profile page with an incomplete profile response', () => {
  beforeEach(() => vi.stubGlobal('fetch', vi.fn()));
  afterEach(() => vi.unstubAllGlobals());

  it('shows an error instead of loading for ever when the storage figures are missing', async () => {
    const withoutStorage: Record<string, unknown> = makeProfile();
    delete withoutStorage.storage;
    (fetch as ReturnType<typeof vi.fn>).mockImplementation(async (url: string) =>
      url === '/api/profile' ? ok(withoutStorage) : ok([])
    );
    render(Profile, { token: 't' });
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.queryByText('Loading…')).toBeNull();
  });
});
