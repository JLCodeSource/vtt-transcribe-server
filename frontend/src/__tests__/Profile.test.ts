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

describe('the plan on the profile page', () => {
  beforeEach(() => vi.stubGlobal('fetch', vi.fn()));
  afterEach(() => vi.unstubAllGlobals());

  const show = async (over: Record<string, unknown>) => {
    (fetch as ReturnType<typeof vi.fn>).mockImplementation(async (url: string) =>
      url === '/api/profile' ? ok(makeProfile(over)) : ok([])
    );
    render(Profile, { token: 't' });
    await screen.findByText('Storage');
  };

  it('names the tier, its retention and the storage allowance', async () => {
    await show({
      tier: 'extended',
      tier_retention: { mode: 'keep', days: null },
      effective_retention: { mode: 'keep', days: null },
      storage: { used_bytes: 1024 * 1024, cap_bytes: 5 * 1024 * 1024 },
    });
    expect(screen.getByText('extended')).toBeTruthy();
    expect(screen.getByText(/Your plan keeps results until you delete them/)).toBeTruthy();
    expect(screen.getByText(/Using 1.0 MB of 5.0 MB/)).toBeTruthy();
  });

  it('shows how much of the upload buffer is used and free', async () => {
    const mb = 1024 * 1024;
    await show({ buffer: { used_bytes: 300 * mb, cap_bytes: 1024 * mb, free_bytes: 724 * mb } });
    expect(screen.getByText('Upload buffer')).toBeTruthy();
    expect(screen.getByText(/Using 300.0 MB of 1024.0 MB, 724.0 MB free/)).toBeTruthy();
    expect(screen.getByText(/Space frees up as jobs finish/)).toBeTruthy();
  });

  it('shows only what is used when the upload buffer has no limit', async () => {
    await show({ buffer: { used_bytes: 2 * 1024 * 1024, cap_bytes: null, free_bytes: null } });
    expect(screen.getByText('Using 2.0 MB')).toBeTruthy();
    expect(screen.queryByText(/MB free/)).toBeNull();
  });

  it('says how long results are kept when the plan holds them for days', async () => {
    await show({ tier_retention: { mode: 'hold', days: 90 } });
    expect(screen.getByText(/Your plan keeps results for 90 days/)).toBeTruthy();
  });

  it('shows what is in force when an administrator has set it differently', async () => {
    await show({
      tier_retention: { mode: 'hold', days: 90 },
      effective_retention: { mode: 'hold', days: 3 },
    });
    expect(screen.getByText(/In force now: 3 days/)).toBeTruthy();
  });
});
