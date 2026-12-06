import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import * as api from '../api';
import { ok } from './helpers/fetchMock';

type Fetch = ReturnType<typeof vi.fn>;
const fetchMock = (): Fetch => globalThis.fetch as unknown as Fetch;

const reply = (status: number, body: unknown, bodyIsJson = true) => ({
  ok: status >= 200 && status < 300,
  status,
  json: async () => {
    if (!bodyIsJson) throw new SyntaxError('Unexpected token < in JSON');
    return body;
  },
});

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn());
});
afterEach(() => {
  api.setAuthToken(null);
  vi.unstubAllGlobals();
});

describe('api.ts errors from JSON requests', () => {
  it('throws the server detail string on a non-OK response', async () => {
    fetchMock().mockResolvedValue(reply(404, { detail: 'Job not found' }));
    await expect(api.fetchSegments('j1')).rejects.toThrow('Job not found');
  });

  it.each([
    [401, { detail: 'Could not validate credentials' }, 'Could not validate credentials'],
    [403, { detail: 'Not enough permissions' }, 'Not enough permissions'],
    [413, { detail: 'File too large' }, 'File too large'],
  ])('passes the detail through for a %s, with no special handling', async (status, body, msg) => {
    fetchMock().mockResolvedValue(reply(status, body));
    await expect(api.fetchJobs()).rejects.toThrow(msg);
  });

  it.each([401, 403, 413])('names the status when a %s has no detail', async (status) => {
    fetchMock().mockResolvedValue(reply(status, {}));
    await expect(api.fetchJobs()).rejects.toThrow(`Request failed: ${status}`);
  });

  it('names the status when the detail is not a string (a 422 validation list)', async () => {
    fetchMock().mockResolvedValue(reply(422, { detail: [{ loc: ['body'], msg: 'bad' }] }));
    await expect(api.fetchProfile()).rejects.toThrow('Request failed: 422');
  });

  it('names the status when the error body is not JSON (a proxy error page)', async () => {
    fetchMock().mockResolvedValue(reply(502, null, false));
    await expect(api.fetchEngines()).rejects.toThrow('Request failed: 502');
  });

  it('lets a network failure through unchanged', async () => {
    fetchMock().mockRejectedValue(new TypeError('Failed to fetch'));
    await expect(api.fetchEngines()).rejects.toThrow('Failed to fetch');
  });

  it('does not touch the token on a 401: later calls still send it', async () => {
    api.setAuthToken('tok');
    fetchMock().mockResolvedValue(reply(401, { detail: 'expired' }));
    await expect(api.fetchJobs()).rejects.toThrow('expired');
    expect(api.authHeaders()).toEqual({ Authorization: 'Bearer tok' });
  });
});

describe('api.ts errors from requests with no response body', () => {
  it('deleteJob throws the detail on failure and resolves with nothing on success', async () => {
    fetchMock().mockResolvedValueOnce(reply(409, { detail: 'Job is running' }));
    await expect(api.deleteJob('j1')).rejects.toThrow('Job is running');
    fetchMock().mockResolvedValueOnce(reply(204, null, false));
    await expect(api.deleteJob('j1')).resolves.toBeUndefined();
  });

  it('deleteAccount sends the password and throws on a refusal', async () => {
    api.setAuthToken('tok');
    fetchMock().mockResolvedValueOnce(reply(403, { detail: 'Wrong password' }));
    await expect(api.deleteAccount('nope')).rejects.toThrow('Wrong password');
    const [url, init] = fetchMock().mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/profile');
    expect(init.method).toBe('DELETE');
    expect(init.body).toBe(JSON.stringify({ password: 'nope' }));
    expect(init.headers).toEqual({
      Authorization: 'Bearer tok',
      'Content-Type': 'application/json',
    });
  });

  it('deleteAccount resolves on success', async () => {
    fetchMock().mockResolvedValueOnce(reply(204, null, false));
    await expect(api.deleteAccount(null)).resolves.toBeUndefined();
  });

  it('adminDeleteUser throws the detail on failure', async () => {
    fetchMock().mockResolvedValueOnce(reply(400, { detail: 'Cannot delete yourself' }));
    await expect(api.adminDeleteUser('t', 1)).rejects.toThrow('Cannot delete yourself');
  });

  it.each(['reject', 'block'] as const)('adminDecideRequest %s throws on failure', async (d) => {
    fetchMock().mockResolvedValueOnce(reply(404, {}));
    await expect(api.adminDecideRequest('t', 5, d)).rejects.toThrow('Request failed: 404');
    expect(fetchMock().mock.calls[0][0]).toBe(`/admin/requests/5/${d}`);
  });
});

describe('api.ts account calls use the token they are given, not the stored one', () => {
  it('sends the explicit token even when none is stored', async () => {
    fetchMock().mockResolvedValue(ok({ email: 'a@example.com' }));
    await api.fetchMe('explicit');
    const [url, init] = fetchMock().mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/auth/me');
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer explicit');
  });

  it('adminListUsers sends a trimmed search and the paging, and omits a blank search', async () => {
    fetchMock().mockResolvedValue(ok({ users: [], total: 0 }));
    await api.adminListUsers('t', '  bob ', 10, 20);
    await api.adminListUsers('t', '   ');
    expect(fetchMock().mock.calls[0][0]).toBe('/admin/users?limit=10&offset=20&q=bob');
    expect(fetchMock().mock.calls[1][0]).toBe('/admin/users?limit=50&offset=0');
  });
});

describe('api.ts request shapes', () => {
  beforeEach(() => fetchMock().mockResolvedValue(ok({})));
  const last = () => fetchMock().mock.calls.at(-1) as [string, RequestInit];

  it.each([
    [
      'setActiveDiarization',
      () => api.setActiveDiarization('j', 'd1'),
      'PUT',
      '/api/jobs/j/diarizations/active',
    ],
    [
      'deleteDiarization',
      () => api.deleteDiarization('j', 'd 1'),
      'DELETE',
      '/api/jobs/j/diarizations/d%201',
    ],
    [
      'deleteTranslation',
      () => api.deleteTranslation('j', 'fr'),
      'DELETE',
      '/api/jobs/j/translations/fr',
    ],
    [
      'renameSpeakers',
      () => api.renameSpeakers('j', { S0: 'Al' }),
      'PUT',
      '/api/jobs/j/speakers/names',
    ],
    [
      'mergeSpeakers',
      () => api.mergeSpeakers('j', ['a'], 'b'),
      'POST',
      '/api/jobs/j/speakers/merge',
    ],
    [
      'splitSpeaker',
      () => api.splitSpeaker('j', 'S0', [1]),
      'POST',
      '/api/jobs/j/speakers/S0/split',
    ],
    ['rediarize', () => api.rediarize('j', null), 'POST', '/api/jobs/j/rediarize'],
    ['translateJob', () => api.translateJob('j', 'fr', null), 'POST', '/api/jobs/j/translate'],
    ['cancelJob', () => api.cancelJob('j'), 'POST', '/api/jobs/j/cancel'],
    ['setJobRetention', () => api.setJobRetention('j', 'hold', 3), 'PUT', '/api/jobs/j/retention'],
    ['updateProfile', () => api.updateProfile({ a: 1 }), 'PATCH', '/api/profile'],
    ['setOpenAIKey', () => api.setOpenAIKey('k'), 'PUT', '/api/profile/openai-key'],
    ['removeOpenAIKey', () => api.removeOpenAIKey(), 'DELETE', '/api/profile/openai-key'],
    ['changePassword', () => api.changePassword('t', 'a', 'b'), 'POST', '/auth/change-password'],
    [
      'adminSetActive on',
      () => api.adminSetActive('t', 2, true),
      'POST',
      '/admin/users/2/activate',
    ],
    [
      'adminSetActive off',
      () => api.adminSetActive('t', 2, false),
      'POST',
      '/admin/users/2/deactivate',
    ],
    [
      'adminSetAdmin on',
      () => api.adminSetAdmin('t', 2, true),
      'POST',
      '/admin/users/2/make-admin',
    ],
    [
      'adminSetAdmin off',
      () => api.adminSetAdmin('t', 2, false),
      'POST',
      '/admin/users/2/remove-admin',
    ],
    [
      'adminResetPassword',
      () => api.adminResetPassword('t', 2),
      'POST',
      '/admin/users/2/reset-password',
    ],
    ['adminListRequests', () => api.adminListRequests('t'), undefined, '/admin/requests'],
    [
      'adminDecideRequest approve',
      () => api.adminDecideRequest('t', 5, 'approve'),
      'POST',
      '/admin/requests/5/approve',
    ],
  ])('%s', async (_name, call, method, url) => {
    await call();
    expect(last()[0]).toBe(url);
    expect(last()[1].method).toBe(method);
  });

  it('fetchSegments and fetchVersions build their URLs, with and without a language and diarization', async () => {
    await api.fetchSegments('j', 'fr', 'd1');
    expect(last()[0]).toBe('/api/jobs/j/segments?language=fr&diarization=d1');
    await api.fetchSegments('j');
    expect(last()[0]).toBe('/api/jobs/j/segments');
    await api.fetchVersions('j');
    expect(last()[0]).toBe('/api/jobs/j/versions');
  });

  it('builds download URLs with a ticket, never the login token, and the chosen export options', async () => {
    api.setAuthToken('tok');
    fetchMock().mockResolvedValue(ok({ ticket: 'tk', expires_in: 60 }));
    const url = await api.downloadUrl('j', 'srt', {
      language: 'fr',
      diarization: 'd1',
      bilingual: true,
    });
    expect(url).toBe(
      '/api/jobs/j/download?format=srt&language=fr&diarization=d1&bilingual=true&ticket=tk'
    );
    expect(url).not.toContain('tok&');
    expect(url).not.toContain('access_token');
    expect(JSON.parse(fetchMock().mock.calls[0][1].body)).toEqual({ purpose: 'download' });
    expect(api.exportQuery('txt')).toBe('format=txt');
  });
});
