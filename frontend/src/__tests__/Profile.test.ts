import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, within, fireEvent, waitFor } from '@testing-library/svelte';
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

describe('personal API tokens on the profile page', () => {
  beforeEach(() => vi.stubGlobal('fetch', vi.fn()));
  afterEach(() => vi.unstubAllGlobals());

  const tokens = [
    {
      id: 7,
      name: 'claude desktop',
      prefix: 'vtt_pat_AbCd',
      created_at: '2026-11-01T10:00:00Z',
      last_used_at: '2026-12-01T09:30:00Z',
      expires_at: '2027-01-30T10:00:00Z',
    },
    {
      id: 6,
      name: 'old script',
      prefix: 'vtt_pat_WxYz',
      created_at: '2026-10-01T10:00:00Z',
      last_used_at: null,
      expires_at: null,
    },
  ];

  const show = async (list: unknown[] = tokens) => {
    (fetch as ReturnType<typeof vi.fn>).mockImplementation(async (url: string) =>
      url === '/api/profile' ? ok(makeProfile()) : url === '/api/tokens' ? ok(list) : ok([])
    );
    render(Profile, { token: 't' });
    await screen.findByText('Storage');
  };

  it('lists each token with its name, prefix, created, last used and expiry', async () => {
    await show();
    expect(await screen.findByText('claude desktop')).toBeTruthy();
    expect(screen.getByText('vtt_pat_AbCd')).toBeTruthy();
    const rows = screen.getAllByRole('row');
    const first = within(rows[1]);
    expect(first.getByText(new Date('2026-11-01T10:00:00Z').toLocaleDateString())).toBeTruthy();
    expect(first.getByText(new Date('2026-12-01T09:30:00Z').toLocaleDateString())).toBeTruthy();
    expect(first.getByText(new Date('2027-01-30T10:00:00Z').toLocaleDateString())).toBeTruthy();
  });

  it('says never when a token has not been used or does not expire', async () => {
    await show();
    const second = within((await screen.findAllByRole('row'))[2]);
    expect(second.getByText('old script')).toBeTruthy();
    expect(second.getByText('Never used')).toBeTruthy();
    expect(second.getByText('Never expires')).toBeTruthy();
  });

  it('says so when there are no tokens', async () => {
    await show([]);
    expect(await screen.findByText('No tokens yet.')).toBeTruthy();
  });

  describe('making a token', () => {
    const made = { ...tokens[0], id: 8, name: 'ci', token: 'vtt_pat_AbCdSECRETSECRETSECRET' };

    const setup = async () => {
      let list: unknown[] = tokens;
      (fetch as ReturnType<typeof vi.fn>).mockImplementation(
        async (url: string, init?: RequestInit) => {
          if (url === '/api/profile') return ok(makeProfile());
          if (url === '/api/tokens' && init?.method === 'POST') {
            list = [made, ...tokens];
            return { ok: true, status: 201, json: async () => made };
          }
          return url === '/api/tokens' ? ok(list) : ok([]);
        }
      );
      render(Profile, { token: 't' });
      await screen.findByText('Storage');
    };

    const posted = () =>
      (fetch as ReturnType<typeof vi.fn>).mock.calls.find(([, init]) => init?.method === 'POST');

    it('expires after 90 days unless another choice is made', async () => {
      await setup();
      const expiry = screen.getByLabelText('Token expiry') as HTMLSelectElement;
      expect(expiry.value).toBe('90');
      expect([...expiry.options].map((o) => o.value)).toEqual(['30', '90', '365', 'never']);
      await fireEvent.input(screen.getByLabelText('Token name'), { target: { value: 'ci' } });
      await fireEvent.click(screen.getByRole('button', { name: 'Create token' }));
      await waitFor(() => expect(posted()).toBeTruthy());
      expect(posted()![0]).toBe('/api/tokens');
      expect(JSON.parse(posted()![1].body)).toEqual({ name: 'ci', expires_in_days: 90 });
    });

    it('asks for no expiry when never is chosen', async () => {
      await setup();
      await fireEvent.input(screen.getByLabelText('Token name'), { target: { value: 'ci' } });
      await fireEvent.change(screen.getByLabelText('Token expiry'), { target: { value: 'never' } });
      await fireEvent.click(screen.getByRole('button', { name: 'Create token' }));
      await waitFor(() => expect(posted()).toBeTruthy());
      expect(JSON.parse(posted()![1].body)).toEqual({ name: 'ci', expires_in_days: null });
    });

    it('needs a name before it can make one', async () => {
      await setup();
      const button = screen.getByRole('button', { name: 'Create token' }) as HTMLButtonElement;
      expect(button.disabled).toBe(true);
    });

    it('shows the new token once, adds it to the list and clears the form', async () => {
      await setup();
      await fireEvent.input(screen.getByLabelText('Token name'), { target: { value: 'ci' } });
      await fireEvent.click(screen.getByRole('button', { name: 'Create token' }));
      expect(await screen.findByText(made.token)).toBeTruthy();
      expect(screen.getByText(/will not be shown again/)).toBeTruthy();
      expect(await screen.findByText('ci')).toBeTruthy();
      expect((screen.getByLabelText('Token name') as HTMLInputElement).value).toBe('');
    });
  });

  describe('revoking a token', () => {
    const setup = async () => {
      let list: unknown[] = tokens;
      (fetch as ReturnType<typeof vi.fn>).mockImplementation(
        async (url: string, init?: RequestInit) => {
          if (url === '/api/profile') return ok(makeProfile());
          if (url === '/api/tokens/7' && init?.method === 'DELETE') {
            list = tokens.filter((t) => t.id !== 7);
            return { ok: true, status: 204, json: async () => ({}) };
          }
          return url === '/api/tokens' ? ok(list) : ok([]);
        }
      );
      render(Profile, { token: 't' });
      await screen.findByText('claude desktop');
    };

    it('deletes the token and drops it from the list', async () => {
      await setup();
      await fireEvent.click(screen.getByRole('button', { name: 'Revoke claude desktop' }));
      await waitFor(() => expect(screen.queryByText('claude desktop')).toBeNull());
      const call = (fetch as ReturnType<typeof vi.fn>).mock.calls.find(
        ([url]) => url === '/api/tokens/7'
      );
      expect(call![1].method).toBe('DELETE');
      expect(screen.getByText('old script')).toBeTruthy();
    });

    it('says why when the server refuses', async () => {
      await setup();
      (fetch as ReturnType<typeof vi.fn>).mockImplementation(async (url: string) =>
        url === '/api/tokens/7'
          ? { ok: false, status: 404, json: async () => ({ detail: 'Token not found' }) }
          : ok(url === '/api/profile' ? makeProfile() : tokens)
      );
      await fireEvent.click(screen.getByRole('button', { name: 'Revoke claude desktop' }));
      expect((await screen.findByRole('alert')).textContent).toBe('Token not found');
      expect(screen.getByText('claude desktop')).toBeTruthy();
    });
  });
});
