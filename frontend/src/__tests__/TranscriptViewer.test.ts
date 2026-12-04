import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';
import TranscriptViewer from '../components/TranscriptViewer.svelte';
import type { TranscriptSegment, VersionsResponse } from '../types';

describe('TranscriptViewer', () => {
  const mockSegments: TranscriptSegment[] = [
    {
      start: 0,
      end: 5.5,
      text: 'Hello, this is a test transcript.',
      speaker: 'SPEAKER_00',
    },
    {
      start: 5.5,
      end: 10.2,
      text: 'This is another segment.',
      speaker: 'SPEAKER_01',
    },
  ];

  it('renders the transcript header', () => {
    render(TranscriptViewer, {
      props: {
        segments: mockSegments,
        jobId: 'test-job-123',
        onreset: () => {},
      },
    });
    expect(screen.getByText(/📄 Transcript/i)).toBeTruthy();
  });

  it('displays all segments', () => {
    render(TranscriptViewer, {
      props: {
        segments: mockSegments,
        jobId: 'test-job-123',
        onreset: () => {},
      },
    });
    expect(screen.getByText(/Hello, this is a test transcript./i)).toBeTruthy();
    expect(screen.getByText(/This is another segment./i)).toBeTruthy();
  });

  it('shows download buttons', () => {
    render(TranscriptViewer, {
      props: {
        segments: mockSegments,
        jobId: 'test-job-123',
        onreset: () => {},
      },
    });
    expect(screen.getByRole('button', { name: /Download TXT/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Download VTT/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Download SRT/i })).toBeTruthy();
  });

  it('shows speaker badges', () => {
    render(TranscriptViewer, {
      props: {
        segments: mockSegments,
        jobId: 'test-job-123',
        onreset: () => {},
      },
    });
    // Speaker names appear in both the filter dropdown and badges
    const speaker00Elements = screen.getAllByText('SPEAKER_00');
    const speaker01Elements = screen.getAllByText('SPEAKER_01');
    expect(speaker00Elements.length).toBeGreaterThanOrEqual(2);
    expect(speaker01Elements.length).toBeGreaterThanOrEqual(2);
  });

  it('displays segment count', () => {
    render(TranscriptViewer, {
      props: {
        segments: mockSegments,
        jobId: 'test-job-123',
        onreset: () => {},
      },
    });
    expect(screen.getByText(/Showing 2 of 2 segments/i)).toBeTruthy();
  });
});

describe('TranscriptViewer filters and empty state', () => {
  const segs: TranscriptSegment[] = [
    { start: 0, end: 5, text: 'Good morning everyone', speaker: 'Alice' },
    { start: 5, end: 9, text: 'Morning to you', speaker: 'Bob' },
    { start: 9, end: 12, text: 'Unlabelled aside' },
  ];
  const mount = (props: Record<string, unknown> = {}) =>
    render(TranscriptViewer, {
      props: { segments: segs, jobId: 'j1', onreset: () => {}, ...props },
    });

  it('filters by search text, ignoring case, and counts what is shown', async () => {
    mount();
    await fireEvent.input(screen.getByPlaceholderText('Search transcript...'), {
      target: { value: 'MORNING' },
    });
    expect(screen.getByText('Showing 2 of 3 segments')).toBeTruthy();
    expect(screen.queryByText('Unlabelled aside')).toBeNull();
  });

  it('filters by speaker', async () => {
    mount();
    await fireEvent.change(screen.getByDisplayValue('All Speakers'), { target: { value: 'Bob' } });
    expect(screen.getByText('Showing 1 of 3 segments')).toBeTruthy();
    expect(screen.getByText('Morning to you')).toBeTruthy();
  });

  it('says so when nothing matches', async () => {
    mount();
    await fireEvent.input(screen.getByPlaceholderText('Search transcript...'), {
      target: { value: 'zzz' },
    });
    expect(screen.getByText('No segments match your search criteria.')).toBeTruthy();
  });

  it('shows no speaker filter or review button when no segment has a speaker', () => {
    mount({ segments: [{ start: 0, end: 1, text: 'Solo' }], onreview: () => {} });
    expect(screen.queryByDisplayValue('All Speakers')).toBeNull();
    expect(screen.queryByText('Review speakers')).toBeNull();
  });

  it('opens the speaker review and starts a new transcription', async () => {
    const onreview = vi.fn();
    const onreset = vi.fn();
    mount({ onreview, onreset });
    await fireEvent.click(screen.getByText('Review speakers'));
    await fireEvent.click(screen.getByText('New Transcription'));
    expect(onreview).toHaveBeenCalledOnce();
    expect(onreset).toHaveBeenCalledOnce();
  });

  it('formats timestamps beyond an hour as minutes', () => {
    mount({ segments: [{ start: 3725, end: 3790.9, text: 'Late' }] });
    expect(screen.getByText('62:05 - 63:10')).toBeTruthy();
  });
});

describe('TranscriptViewer without version data (single translation)', () => {
  const segs: TranscriptSegment[] = [
    { start: 0, end: 5, text: 'Hello', translation: 'Hola' },
    { start: 5, end: 9, text: 'Bye' },
  ];
  const mount = (props: Record<string, unknown> = {}) =>
    render(TranscriptViewer, {
      props: { segments: segs, jobId: 'j1', onreset: () => {}, ...props },
    });

  it('shows the translation where there is one and the original where there is not', () => {
    mount({ ontranslate: async () => {} });
    expect(screen.getByText('Hola')).toBeTruthy();
    expect(screen.getByText('Bye')).toBeTruthy();
    expect(screen.getByText('Show translation')).toBeTruthy();
  });

  it('names the target language on the toggle and can switch back to the original', async () => {
    mount({ translatedTo: 'Spanish', ontranslate: async () => {} });
    await fireEvent.click(screen.getByLabelText('Show Spanish'));
    expect(screen.getByText('Hello')).toBeTruthy();
    expect(screen.queryByText('Hola')).toBeNull();
  });

  it('offers no toggle when nothing is translated', () => {
    mount({ segments: [{ start: 0, end: 1, text: 'Plain' }], ontranslate: async () => {} });
    expect(screen.queryByText(/^Show /)).toBeNull();
  });

  it('keeps Translate disabled until a language is chosen', async () => {
    const ontranslate = vi.fn(async () => {});
    mount({ ontranslate });
    expect((screen.getByText('Translate') as HTMLButtonElement).disabled).toBe(true);
    await fireEvent.change(screen.getByLabelText('Translate to language'), {
      target: { value: 'German' },
    });
    await fireEvent.click(screen.getByText('Translate'));
    expect(ontranslate).toHaveBeenCalledWith('German');
  });

  it('shows the error when translating fails, with the original message if there is one', async () => {
    const ontranslate = vi.fn().mockRejectedValueOnce(new Error('No API key'));
    mount({ ontranslate });
    await fireEvent.change(screen.getByLabelText('Translate to language'), {
      target: { value: 'German' },
    });
    await fireEvent.click(screen.getByText('Translate'));
    expect((await screen.findByRole('alert')).textContent).toBe('No API key');
  });

  it('falls back to a generic message when the failure is not an Error', async () => {
    const ontranslate = vi.fn().mockRejectedValueOnce('boom');
    mount({ ontranslate });
    await fireEvent.change(screen.getByLabelText('Translate to language'), {
      target: { value: 'German' },
    });
    await fireEvent.click(screen.getByText('Translate'));
    expect((await screen.findByRole('alert')).textContent).toBe('Translation failed');
  });

  it('shows a busy label while the translation runs', async () => {
    let finish!: () => void;
    const ontranslate = vi.fn(() => new Promise<void>((r) => (finish = r)));
    mount({ ontranslate });
    await fireEvent.change(screen.getByLabelText('Translate to language'), {
      target: { value: 'German' },
    });
    await fireEvent.click(screen.getByText('Translate'));
    expect(await screen.findByText('Translating…')).toBeTruthy();
    finish();
    await screen.findByText('Translate');
  });
});

describe('TranscriptViewer versions panel details', () => {
  const segs: TranscriptSegment[] = [{ start: 0, end: 5, text: 'Hello', speaker: 'S1' }];
  const base = (over: Partial<VersionsResponse> = {}): VersionsResponse => ({
    job_id: 'j1',
    original: { language: null, segments: 1 },
    translations: [],
    diarizations: [
      { id: 'd1', label: 'Auto', num_speakers: null, speakers: 1, active: true },
      { id: 'd2', label: 'Second try', num_speakers: 2, speakers: 2, active: false },
    ],
    active_diarization: 'd1',
    ...over,
  });
  const mount = (props: Record<string, unknown> = {}) =>
    render(TranscriptViewer, {
      props: {
        segments: segs,
        jobId: 'j1',
        onreset: () => {},
        versions: base(),
        language: 'original',
        diarization: 'd1',
        ...props,
      },
    });
  beforeEach(() =>
    vi.stubGlobal(
      'confirm',
      vi.fn(() => true)
    )
  );
  afterEach(() => vi.unstubAllGlobals());

  it('says only the original exists, and omits an unknown original language', () => {
    mount();
    expect(screen.getByText(/Only the original text so far/)).toBeTruthy();
    const select = screen.getByLabelText('Language') as HTMLSelectElement;
    expect(select.options[0].textContent?.trim()).toBe('Original');
  });

  it('uses the singular for one stored translation', () => {
    mount({ versions: base({ translations: [{ language: 'French', created_at: '2026-01-01' }] }) });
    expect(screen.getByText('1 translation stored: French.')).toBeTruthy();
  });

  it('adds the speaker count to a label that lacks it, singular or plural, with no date when unknown', () => {
    mount();
    const options = [
      ...(screen.getByLabelText('Speaker version') as HTMLSelectElement).options,
    ].map((o) => o.textContent);
    expect(options).toEqual(['Auto · 1 speaker', 'Second try · 2 speakers']);
  });

  it('says which speaker version a delete refers to', async () => {
    const ondelete = vi.fn(async () => {});
    mount({ ondelete });
    await fireEvent.click(screen.getByText('Delete this version'));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('the speaker version “Auto”'));
    expect(ondelete).toHaveBeenCalledWith('diarization', 'd1');
  });

  it('shows an error from the language switcher instead of failing silently', async () => {
    mount({ onselect: vi.fn().mockRejectedValueOnce(new Error('Gone')) });
    await fireEvent.change(screen.getByLabelText('Language'), { target: { value: 'original' } });
    expect((await screen.findByRole('alert')).textContent).toBe('Gone');
  });

  it('shows a generic error when the speaker version switch fails without a message', async () => {
    mount({ onselect: vi.fn().mockRejectedValueOnce('x') });
    await fireEvent.change(screen.getByLabelText('Speaker version'), { target: { value: 'd2' } });
    expect((await screen.findByRole('alert')).textContent).toBe('Something went wrong');
  });

  it('labels the re-run button as working while it runs', async () => {
    let finish!: () => void;
    mount({ onrediarize: () => new Promise<void>((r) => (finish = r)) });
    await fireEvent.click(screen.getByText('Re-run'));
    expect(await screen.findByText('Working…')).toBeTruthy();
    finish();
    await screen.findByText('Re-run');
  });

  it('offers an add-language placeholder when translating with versions', () => {
    mount({ ontranslate: async () => {} });
    expect(screen.getByText('Add language…')).toBeTruthy();
  });

  it('falls back to the original text while the chosen translation has not loaded', () => {
    mount({ language: 'French', segments: [{ start: 0, end: 1, text: 'Hello' }] });
    expect(screen.getByText('Hello')).toBeTruthy();
  });

  it('shows an empty translation cell side by side when a segment has no translation', async () => {
    const { container } = mount({
      language: 'French',
      segments: [
        { start: 0, end: 1, text: 'Hello', translation: 'Bonjour' },
        { start: 1, end: 2, text: 'Bye' },
      ],
    });
    await fireEvent.click(screen.getByLabelText('Side by side'));
    const cells = [...container.querySelectorAll('.translated')].map((p) => p.textContent);
    expect(cells).toEqual(['Bonjour', '']);
  });
});

describe('TranscriptViewer downloads', () => {
  const segs: TranscriptSegment[] = [{ start: 0, end: 5, text: 'Hello', translation: 'Hola' }];
  let urls: string[];
  beforeEach(() => {
    urls = [];
    vi.stubGlobal('alert', vi.fn());
    vi.stubGlobal(
      'URL',
      Object.assign(URL, { createObjectURL: () => 'blob:x', revokeObjectURL: () => {} })
    );
  });
  afterEach(() => vi.unstubAllGlobals());
  const stubFetch = (response: unknown) =>
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/download')) urls.push(url);
        if (response instanceof Error) throw response;
        return response;
      })
    );
  const mount = (props: Record<string, unknown> = {}) =>
    render(TranscriptViewer, {
      props: { segments: segs, jobId: 'j1', onreset: () => {}, ...props },
    });

  it('asks for the translated text by default when there is a translation', async () => {
    stubFetch({ ok: true, blob: async () => new Blob(['x']) });
    mount();
    await fireEvent.click(screen.getByText('Download TXT'));
    await waitFor(() => expect(urls).toEqual(['/api/jobs/j1/download?format=txt&translated=true']));
  });

  it('asks for the original once the translation is hidden', async () => {
    stubFetch({ ok: true, blob: async () => new Blob(['x']) });
    mount({ ontranslate: async () => {} });
    await fireEvent.click(screen.getByLabelText('Show translation'));
    await fireEvent.click(screen.getByText('Download JSON'));
    await waitFor(() => expect(urls).toEqual(['/api/jobs/j1/download?format=json']));
  });

  it('names the file after the language and format', async () => {
    stubFetch({ ok: true, blob: async () => new Blob(['x']) });
    const names: string[] = [];
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      names.push(this.download);
    });
    render(TranscriptViewer, {
      props: {
        segments: segs,
        jobId: 'j1',
        onreset: () => {},
        versions: {
          job_id: 'j1',
          original: { language: 'en', segments: 1 },
          translations: [{ language: 'Spanish', created_at: '2026-01-01' }],
          diarizations: [],
          active_diarization: null,
        },
        language: 'Spanish',
      },
    });
    await fireEvent.click(screen.getByText('Download SRT'));
    await waitFor(() => expect(names).toEqual(['transcript.spanish.srt']));
    click.mockRestore();
  });

  it('tells the user when the server refuses the download', async () => {
    stubFetch({ ok: false, statusText: 'Forbidden' });
    mount();
    await fireEvent.click(screen.getByText('Download VTT'));
    await waitFor(() =>
      expect(alert).toHaveBeenCalledWith('Download failed: Download failed: Forbidden')
    );
  });

  it('tells the user when the request itself fails', async () => {
    stubFetch(new Error('offline'));
    mount();
    await fireEvent.click(screen.getByText('Download VTT'));
    await waitFor(() => expect(alert).toHaveBeenCalledWith('Download failed: offline'));
  });

  it('reports an unknown error when something other than an Error is thrown', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue('nope'));
    mount();
    await fireEvent.click(screen.getByText('Download VTT'));
    await waitFor(() => expect(alert).toHaveBeenCalledWith('Download failed: Unknown error'));
  });
});
