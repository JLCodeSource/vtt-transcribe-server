import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { authHeaders, clipUrl, fetchEngines, fetchTicket, setAuthToken } from '../api';

describe('auth token on API calls', () => {
  beforeEach(() => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: true,
        status: 200,
        json: async () => ({ engines: [], diarizers: [], max_speakers: 12 }),
      }))
    );
  });
  afterEach(() => setAuthToken(null));

  it('sends no Authorization header before sign-in', async () => {
    await fetchEngines();
    const init = (fetch as ReturnType<typeof vi.fn>).mock.calls[0][1] as RequestInit;
    expect((init.headers as Record<string, string>).Authorization).toBeUndefined();
  });

  it('sends the bearer token on every request after sign-in', async () => {
    setAuthToken('tok-123');
    await fetchEngines();
    const init = (fetch as ReturnType<typeof vi.fn>).mock.calls[0][1] as RequestInit;
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer tok-123');
    expect(authHeaders()).toEqual({ Authorization: 'Bearer tok-123' });
  });

  it('forgets the token on sign-out', () => {
    setAuthToken('tok-123');
    setAuthToken(null);
    expect(authHeaders()).toEqual({});
  });

  it('asks for a ticket with the bearer token, for one purpose on one job', async () => {
    setAuthToken('tok');
    (fetch as ReturnType<typeof vi.fn>).mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ ticket: 'tk1', expires_in: 300 }),
    });
    expect(await fetchTicket('j 1', 'clip')).toBe('tk1');
    const [url, init] = (fetch as ReturnType<typeof vi.fn>).mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/jobs/j%201/ticket');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string)).toEqual({ purpose: 'clip' });
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer tok');
  });

  it('puts a ticket, never the login token, in speaker clip URLs, with or without a time range', async () => {
    setAuthToken('tok');
    (fetch as ReturnType<typeof vi.fn>).mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ ticket: 'tk1', expires_in: 300 }),
    });
    expect(await clipUrl('j1', 'SPEAKER_00')).toBe(
      '/api/jobs/j1/speakers/SPEAKER_00/clip?ticket=tk1'
    );
    const ranged = await clipUrl('j1', 'SPEAKER_00', 1, 4);
    expect(ranged).toBe('/api/jobs/j1/speakers/SPEAKER_00/clip?start=1&end=4&ticket=tk1');
    expect(ranged).not.toContain('tok');
    expect(ranged).not.toContain('access_token');
  });
});
