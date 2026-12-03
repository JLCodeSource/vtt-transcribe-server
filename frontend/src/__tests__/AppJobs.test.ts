import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';
import App from '../App.svelte';

import { installFetchMock, noProviders, ok } from './helpers/fetchMock';

const fetchMock = installFetchMock();

const me = (over: Record<string, unknown> = {}) => ({
  id: 1,
  email: 'jo@example.com',
  is_active: true,
  is_superuser: false,
  must_change_password: false,
  approval: 'approved',
  ...over,
});

const seg = (index: number, text: string, speaker: string | null = null) => ({
  index,
  start: index * 5,
  end: index * 5 + 4,
  text,
  translation: null,
  speaker_id: speaker ? `SPEAKER_0${index}` : null,
  speaker,
});

const segmentsBody = (over: Record<string, unknown> = {}) => ({
  job_id: 'j1',
  translated_to: null,
  engine: 'openai',
  speakers: [
    {
      id: 'SPEAKER_00',
      name: null,
      display_name: 'Speaker 1',
      seconds: 4,
      segment_count: 1,
      sample_text: 'Hello team',
      samples: [{ start: 0, end: 4 }],
    },
  ],
  segments: [seg(0, 'Hello team', 'Speaker 1'), seg(1, 'Second line')],
  ...over,
});

const versionsBody = (over: Record<string, unknown> = {}) => ({
  job_id: 'j1',
  original: { language: 'en', segments: 2 },
  translations: [{ language: 'Spanish' }],
  diarizations: [
    { id: 'd1', label: 'Auto', num_speakers: null, speakers: 1, active: true },
    { id: 'd2', label: '2 speakers', num_speakers: 2, speakers: 2, active: false },
  ],
  active_diarization: 'd1',
  ...over,
});

const jobSummary = {
  job_id: 'j1',
  filename: 'standup.mp3',
  status: 'completed',
  step: 'done',
  progress: 1,
  queue_position: null,
  retention_mode: 'hold',
  retention_days: 7,
  expires_at: null,
};

type Route = (init?: RequestInit) => unknown;
let routes: Record<string, Route> = {};
const sent = () =>
  fetchMock.mock.calls.map((c) => `${(c[1] as RequestInit | undefined)?.method ?? 'GET'} ${c[0]}`);

/** Route fetches by "METHOD url"; anything unrouted is the Login OAuth-providers probe. */
function route(extra: Record<string, Route> = {}) {
  routes = {
    'GET /auth/me': () => ok(me()),
    'GET /api/jobs': () => ok({ jobs: [jobSummary], queue_length: 0, running: null }),
    'GET /api/jobs/j1/versions': () => ok(versionsBody()),
    'GET /api/jobs/j1/segments?language=original': () => ok(segmentsBody()),
    ...extra,
  };
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const handler = routes[`${init?.method ?? 'GET'} ${url}`];
    return handler ? handler(init) : noProviders;
  });
}

const signedIn = async (user = me()) => {
  localStorage.setItem('access_token', 'tok');
  localStorage.setItem('email', user.email);
  routes['GET /auth/me'] = () => ok(user);
  render(App);
};

const openFirstJob = async () => {
  fireEvent.click(await screen.findByRole('button', { name: /Jobs/ }));
  fireEvent.click(await screen.findByRole('button', { name: 'Open' }));
  await screen.findByText('Hello team');
};

describe('App: opening a finished job', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    vi.stubGlobal(
      'confirm',
      vi.fn(() => true)
    );
    route();
  });
  afterEach(() => vi.unstubAllGlobals());

  it('loads the versions and segments of the job and shows its transcript', async () => {
    await signedIn();
    await openFirstJob();
    expect(screen.getByRole('heading', { name: 'standup.mp3' })).toBeTruthy();
    expect(screen.getByText('Second line')).toBeTruthy();
    expect(sent()).toContain('GET /api/jobs/j1/versions');
    expect(sent()).toContain('GET /api/jobs/j1/segments?language=original');
  });

  it('goes back to the job list from the transcript', async () => {
    await signedIn();
    await openFirstJob();
    fireEvent.click(screen.getByRole('button', { name: /Back to jobs/ }));
    expect(await screen.findByRole('button', { name: 'Open' })).toBeTruthy();
    expect(screen.queryByText('Hello team')).toBeNull();
  });

  it('shows the error when the transcript cannot be loaded', async () => {
    route({
      'GET /api/jobs/j1/versions': () => ({
        ok: false,
        status: 500,
        json: async () => ({ detail: 'Transcript is gone' }),
      }),
    });
    await signedIn();
    fireEvent.click(await screen.findByRole('button', { name: /Jobs/ }));
    fireEvent.click(await screen.findByRole('button', { name: 'Open' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe('Transcript is gone');
  });

  it('shows a generic error when the failure carries no message', async () => {
    route({
      'GET /api/jobs/j1/versions': () => {
        throw 'boom';
      },
    });
    await signedIn();
    fireEvent.click(await screen.findByRole('button', { name: /Jobs/ }));
    fireEvent.click(await screen.findByRole('button', { name: 'Open' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Could not load the transcript');
  });

  it('falls back to the original language when the shown translation no longer exists', async () => {
    route({
      'GET /api/jobs/j1/segments?language=Spanish': () => ok(segmentsBody({ language: 'Spanish' })),
      'PUT /api/jobs/j1/diarizations/active': () => ok(segmentsBody()),
    });
    await signedIn();
    await openFirstJob();
    fireEvent.change(screen.getByRole('combobox', { name: 'Language' }), {
      target: { value: 'Spanish' },
    });
    await waitFor(() => expect(sent()).toContain('GET /api/jobs/j1/segments?language=Spanish'));
    const originals = () =>
      sent().filter((s) => s === 'GET /api/jobs/j1/segments?language=original').length;
    const before = originals();
    routes['GET /api/jobs/j1/versions'] = () => ok(versionsBody({ translations: [] }));
    fireEvent.change(screen.getByRole('combobox', { name: 'Speaker version' }), {
      target: { value: 'd2' },
    });
    await waitFor(() => expect(originals()).toBe(before + 1));
  });
});

describe('App: changing the versions of an open job', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    vi.stubGlobal(
      'confirm',
      vi.fn(() => true)
    );
    route();
  });
  afterEach(() => vi.unstubAllGlobals());

  const pickLanguage = async (language: string) => {
    fireEvent.change(await screen.findByRole('combobox', { name: 'Translate to language' }), {
      target: { value: language },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Add translation' }));
  };

  it('asks for an OpenAI key before translating a job made with the OpenAI engine', async () => {
    await signedIn();
    await openFirstJob();
    await pickLanguage('French');
    expect((await screen.findByRole('alert')).textContent).toMatch(/OpenAI API key/);
    expect(sent().some((s) => s.startsWith('POST /api/jobs/j1/translate'))).toBe(false);
  });

  it('sends the stored key, then shows the language that was added', async () => {
    sessionStorage.setItem('openai_api_key', 'sk-test');
    let body: Record<string, unknown> = {};
    route({
      'POST /api/jobs/j1/translate': (init) => {
        body = JSON.parse(init?.body as string);
        return ok(segmentsBody({ language: 'French' }));
      },
      'GET /api/jobs/j1/segments?language=French': () => ok(segmentsBody({ language: 'French' })),
    });
    routes['GET /api/jobs/j1/versions'] = () =>
      ok(versionsBody({ translations: [{ language: 'French' }] }));
    await signedIn();
    await openFirstJob();
    await pickLanguage('French');
    await waitFor(() => expect(sent()).toContain('GET /api/jobs/j1/segments?language=French'));
    expect(body).toEqual({ target_language: 'French', api_key: 'sk-test' });
  });

  it('translates a local-engine job without any key', async () => {
    let body: Record<string, unknown> = {};
    route({
      'GET /api/jobs/j1/segments?language=original': () => ok(segmentsBody({ engine: 'local' })),
      'POST /api/jobs/j1/translate': (init) => {
        body = JSON.parse(init?.body as string);
        return ok(segmentsBody({ language: 'original' }));
      },
      'GET /api/jobs/j1/segments?language=German': () => ok(segmentsBody()),
    });
    await signedIn();
    await openFirstJob();
    await pickLanguage('German');
    await waitFor(() => expect(body).toEqual({ target_language: 'German', api_key: null }));
    expect(body).toEqual({ target_language: 'German', api_key: null });
  });

  it('switches the shown language and makes a chosen speaker version the active one', async () => {
    route({
      'GET /api/jobs/j1/segments?language=Spanish': () => ok(segmentsBody({ language: 'Spanish' })),
      'PUT /api/jobs/j1/diarizations/active': () => ok(segmentsBody()),
    });
    await signedIn();
    await openFirstJob();
    fireEvent.change(screen.getByRole('combobox', { name: 'Language' }), {
      target: { value: 'Spanish' },
    });
    await waitFor(() => expect(sent()).toContain('GET /api/jobs/j1/segments?language=Spanish'));
    fireEvent.change(screen.getByRole('combobox', { name: 'Speaker version' }), {
      target: { value: 'd2' },
    });
    await waitFor(() => expect(sent()).toContain('PUT /api/jobs/j1/diarizations/active'));
  });

  it('re-runs speaker identification and reloads the views', async () => {
    let body: Record<string, unknown> = {};
    route({
      'POST /api/jobs/j1/rediarize': (init) => {
        body = JSON.parse(init?.body as string);
        return ok(segmentsBody({ new_diarization: 'd3' }));
      },
    });
    await signedIn();
    await openFirstJob();
    const before = sent().filter((s) => s === 'GET /api/jobs/j1/versions').length;
    fireEvent.click(screen.getByRole('button', { name: /Re-?run/i }));
    await waitFor(() => expect(sent()).toContain('POST /api/jobs/j1/rediarize'));
    expect(body).toEqual({ num_speakers: null });
    await waitFor(() =>
      expect(sent().filter((s) => s === 'GET /api/jobs/j1/versions').length).toBe(before + 1)
    );
  });

  it('deletes a translation after confirmation', async () => {
    route({ 'DELETE /api/jobs/j1/translations/Spanish': () => ok(versionsBody()) });
    await signedIn();
    await openFirstJob();
    fireEvent.change(screen.getByRole('combobox', { name: 'Language' }), {
      target: { value: 'Spanish' },
    });
    routes['GET /api/jobs/j1/segments?language=Spanish'] = () =>
      ok(segmentsBody({ language: 'Spanish' }));
    fireEvent.click(await screen.findByRole('button', { name: /Delete this translation/ }));
    await waitFor(() => expect(sent()).toContain('DELETE /api/jobs/j1/translations/Spanish'));
  });

  it('deletes a speaker version after confirmation', async () => {
    route({
      'DELETE /api/jobs/j1/diarizations/d1': () => ok(versionsBody()),
      'GET /api/jobs/j1/segments?language=original': () => ok(segmentsBody({ diarization: 'd1' })),
    });
    await signedIn();
    await openFirstJob();
    fireEvent.click(screen.getByRole('button', { name: /Delete this version/ }));
    await waitFor(() => expect(sent()).toContain('DELETE /api/jobs/j1/diarizations/d1'));
  });

  it('opens the speaker review and closes it again', async () => {
    await signedIn();
    await openFirstJob();
    fireEvent.click(screen.getByRole('button', { name: 'Review speakers' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Done' }));
    expect(await screen.findByText('Second line')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Done' })).toBeNull();
  });

  it('reloads the transcript when the speaker review changes something', async () => {
    route({
      'PUT /api/jobs/j1/speakers/names': () => ok(segmentsBody()),
    });
    await signedIn();
    await openFirstJob();
    fireEvent.click(screen.getByRole('button', { name: 'Review speakers' }));
    const before = sent().filter((s) => s === 'GET /api/jobs/j1/versions').length;
    fireEvent.click(await screen.findByRole('button', { name: /Save/ }));
    await waitFor(() =>
      expect(sent().filter((s) => s === 'GET /api/jobs/j1/versions').length).toBe(before + 1)
    );
  });
});

describe('App: pages and account states', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    route();
  });

  it('lets a user who must reset their password choose a new one, then enter the app', async () => {
    let body: Record<string, unknown> = {};
    route({
      'POST /auth/change-password': (init) => {
        body = JSON.parse(init?.body as string);
        return ok({ access_token: 'fresh-token' });
      },
    });
    await signedIn(me({ must_change_password: true }));
    fireEvent.input(await screen.findByLabelText(/Temporary password/), {
      target: { value: 'temp-pass' },
    });
    fireEvent.input(screen.getByLabelText('New password'), { target: { value: 'brand-new-pass' } });
    fireEvent.input(screen.getByLabelText('Repeat new password'), {
      target: { value: 'brand-new-pass' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Change password' }));
    await waitFor(() => expect(localStorage.getItem('access_token')).toBe('fresh-token'));
    expect(body).toEqual({ current_password: 'temp-pass', new_password: 'brand-new-pass' });
    expect(await screen.findByRole('navigation', { name: 'Main' })).toBeTruthy();
  });

  it('shows the administration page to an administrator', async () => {
    route({
      'GET /admin/requests': () => ok({ count: 0, requests: [] }),
      'GET /admin/users?q=&limit=50&offset=0': () => ok({ total: 0, users: [] }),
    });
    await signedIn(me({ is_superuser: true }));
    fireEvent.click(await screen.findByRole('button', { name: /Admin/ }));
    expect(await screen.findByRole('heading', { name: 'Administration' })).toBeTruthy();
  });

  it('keeps the administration page away from other users', async () => {
    await signedIn();
    await screen.findByRole('navigation', { name: 'Main' });
    expect(screen.queryByRole('button', { name: /Admin/ })).toBeNull();
  });

  it('shows the profile page and the about page', async () => {
    await signedIn();
    fireEvent.click(await screen.findByRole('button', { name: /About/ }));
    expect(await screen.findByRole('heading', { name: /About VTT Transcribe/ })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Profile/ }));
    expect(await screen.findByRole('heading', { name: /Profile & settings/ })).toBeTruthy();
  });

  it('opens the privacy notice from the footer and returns home', async () => {
    await signedIn();
    fireEvent.click(await screen.findByRole('button', { name: 'Privacy notice' }));
    const close = await screen.findByRole('button', { name: /back|close|home/i });
    fireEvent.click(close);
    expect(await screen.findByText(/Upload your video files/)).toBeTruthy();
  });

  it('shows the privacy notice before sign-in and closes it', async () => {
    render(App);
    fireEvent.click(screen.getByRole('button', { name: 'Privacy notice' }));
    const close = await screen.findByRole('button', { name: /back|close/i });
    fireEvent.click(close);
    expect(await screen.findByRole('heading', { name: /Sign In/i })).toBeTruthy();
  });

  it('signs out from the user menu and returns to the sign-in page', async () => {
    await signedIn();
    await screen.findByRole('navigation', { name: 'Main' });
    fireEvent.click(screen.getByRole('button', { name: 'User menu' }));
    fireEvent.click(await screen.findByRole('button', { name: /Logout/ }));
    expect(await screen.findByRole('heading', { name: /Sign In/i })).toBeTruthy();
    expect(localStorage.getItem('access_token')).toBeNull();
  });

  it('opens the profile page from the Settings entry of the user menu', async () => {
    await signedIn();
    await screen.findByRole('navigation', { name: 'Main' });
    fireEvent.click(screen.getByRole('button', { name: 'User menu' }));
    fireEvent.click(await screen.findByRole('button', { name: /Settings/ }));
    expect(await screen.findByRole('heading', { name: /Profile & settings/ })).toBeTruthy();
  });
});
