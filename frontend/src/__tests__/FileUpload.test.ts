import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';
import FileUpload from '../components/FileUpload.svelte';
import { ok, makeProfile } from './helpers/fetchMock';

describe('FileUpload', () => {
  it('renders the dropzone', () => {
    render(FileUpload, { props: { onuploadstart: () => {} } });
    expect(screen.getByText(/Drop your video or audio files here/i)).toBeTruthy();
  });

  it('shows the choose file button', () => {
    render(FileUpload, { props: { onuploadstart: () => {} } });
    expect(screen.getByRole('button', { name: /Choose File/i })).toBeTruthy();
  });

  it('displays supported file formats hint', () => {
    render(FileUpload, { props: { onuploadstart: () => {} } });
    expect(screen.getByText(/Supports MP4, AVI, MOV, MP3, WAV, and more/i)).toBeTruthy();
  });
});

describe('FileUpload behaviour', () => {
  type Reply = { ok: boolean; status?: number; statusText?: string; json: () => Promise<unknown> };
  let profile: Record<string, unknown>;
  let profileReply: () => Promise<unknown>;
  let enginesReply: () => Promise<unknown>;
  let transcribeReply: () => Promise<Reply>;
  let sent: FormData[];

  const openai = { id: 'openai', label: 'OpenAI', requires_api_key: true, available: true };
  const local = { id: 'local', label: 'Local', requires_api_key: false, available: true };
  const file = (name: string, size = 3) =>
    new File(['x'.repeat(size)], name, { type: 'video/mp4', lastModified: 5 });

  beforeEach(() => {
    sessionStorage.clear();
    profile = makeProfile({ has_openai_key: true });
    profileReply = async () => ok(profile);
    enginesReply = async () => ok({ engines: [openai, local], max_speakers: 8 });
    transcribeReply = async () => ok({ job_id: 'job-1', status: 'pending' }) as Reply;
    sent = [];
    vi.stubGlobal('alert', vi.fn());
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === '/api/profile') return profileReply();
        if (url === '/api/engines') return enginesReply();
        if (url === '/api/transcribe') {
          sent.push(init?.body as FormData);
          return transcribeReply();
        }
        return ok({});
      })
    );
  });
  afterEach(() => vi.unstubAllGlobals());

  const mount = (onuploadstart: (e: CustomEvent) => void = () => {}) =>
    render(FileUpload, { props: { onuploadstart } });
  const choose = async (container: HTMLElement, files: File[]) => {
    const input = container.querySelector('#file-input') as HTMLInputElement;
    await fireEvent.change(input, { target: { files } });
  };
  const submit = async () =>
    fireEvent.click(await screen.findByRole('button', { name: /Add .*to queue|Add to queue/ }));
  const settle = () => new Promise((r) => setTimeout(r, 20));

  it('highlights the dropzone while a file is dragged over it and clears it on leave', async () => {
    mount();
    const zone = screen.getByRole('region', { name: 'File upload dropzone' });
    await fireEvent.dragOver(zone);
    expect(zone.classList.contains('dragging')).toBe(true);
    await fireEvent.dragLeave(zone);
    expect(zone.classList.contains('dragging')).toBe(false);
  });

  it('accepts files dropped on the dropzone', async () => {
    mount();
    const zone = screen.getByRole('region', { name: 'File upload dropzone' });
    await fireEvent.drop(zone, { dataTransfer: { files: [file('clip.mp4')] } });
    expect(await screen.findByRole('list', { name: 'Selected files' })).toBeTruthy();
    expect(screen.getByText('clip.mp4')).toBeTruthy();
  });

  it('ignores a drop that carries no files', async () => {
    mount();
    const zone = screen.getByRole('region', { name: 'File upload dropzone' });
    await fireEvent.drop(zone, { dataTransfer: { files: [] } });
    expect(screen.queryByRole('list', { name: 'Selected files' })).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('ignores a file picker change that has no files', async () => {
    const { container } = mount();
    await choose(container, []);
    expect(screen.queryByRole('list', { name: 'Selected files' })).toBeNull();
  });

  it('rejects an unsupported type and a name without an extension, naming each file', async () => {
    const { container } = mount();
    await choose(container, [
      new File(['x'], 'notes.txt'),
      new File(['x'], 'README'),
      new File(['x'], 'SHOUT.MP3'),
    ]);
    const alert = (await screen.findByRole('alert')).textContent ?? '';
    expect(alert).toContain('notes.txt: Unsupported file type: .txt');
    expect(alert).toContain('README: Unsupported file type: .readme');
    expect(alert).not.toContain('SHOUT.MP3');
    expect(screen.getByText('SHOUT.MP3')).toBeTruthy();
  });

  it('shows a different icon for audio and video files', async () => {
    const { container } = mount();
    await choose(container, [file('a.mp3'), file('b.mp4')]);
    await screen.findByRole('list', { name: 'Selected files' });
    const icons = [...container.querySelectorAll('.file-icon')].map((e) => e.textContent);
    expect(icons).toEqual(['🎧', '🎬']);
  });

  it('applies the defaults saved in the profile', async () => {
    profile = makeProfile({
      has_openai_key: true,
      default_options: { engine: 'local', diarize: false, translate_to: 'German' },
    });
    const { container } = mount();
    await settle();
    await choose(container, [file('a.mp4')]);
    expect(((await screen.findByLabelText('Engine')) as HTMLSelectElement).value).toBe('local');
    expect((screen.getByLabelText('Translate to') as HTMLSelectElement).value).toBe('German');
    expect(screen.queryByLabelText('Number of speakers')).toBeNull();
  });

  it('applies a saved number of speakers', async () => {
    profile = makeProfile({ default_options: { num_speakers: 3 } });
    const { container } = mount();
    await settle();
    await choose(container, [file('a.mp4')]);
    expect(((await screen.findByLabelText('Number of speakers')) as HTMLSelectElement).value).toBe(
      '3'
    );
  });

  it('still works when the profile and the engine list cannot be fetched', async () => {
    profileReply = async () => {
      throw new Error('down');
    };
    enginesReply = async () => {
      throw new Error('down');
    };
    const { container } = mount();
    await settle();
    await choose(container, [file('a.mp4')]);
    expect(await screen.findByLabelText('Engine')).toBeTruthy();
    expect(screen.getByText(/OpenAI API Key/)).toBeTruthy();
  });

  it('asks for the OpenAI key when none is saved and does not upload without it', async () => {
    profile = makeProfile({ has_openai_key: false });
    const { container } = mount();
    await settle();
    await choose(container, [file('a.mp4')]);
    await submit();
    expect(alert).toHaveBeenCalledWith('OpenAI API key is required');
    expect(sent).toHaveLength(0);
  });

  it('does nothing when the key field is hidden because the local engine needs none', async () => {
    profile = makeProfile({ has_openai_key: false, default_options: { engine: 'local' } });
    const { container } = mount();
    await settle();
    await choose(container, [file('a.mp4')]);
    await screen.findByLabelText('Engine');
    expect(screen.queryByText(/OpenAI API Key/)).toBeNull();
  });

  it('restores a key kept for this tab and sends and re-stores it with the upload', async () => {
    profile = makeProfile({ has_openai_key: false });
    sessionStorage.setItem('openai_api_key', 'sk-tab');
    const onuploadstart = vi.fn();
    const { container } = mount(onuploadstart);
    await settle();
    await choose(container, [file('a.mp4')]);
    await submit();
    await waitFor(() => expect(onuploadstart).toHaveBeenCalled());
    expect(sent[0].get('api_key')).toBe('sk-tab');
    expect(sessionStorage.getItem('openai_api_key')).toBe('sk-tab');
  });

  it('sends the chosen options with the file', async () => {
    const onuploadstart = vi.fn();
    const { container } = mount(onuploadstart);
    await settle();
    await choose(container, [file('talk.mp4')]);
    await fireEvent.change(await screen.findByLabelText('Number of speakers'), {
      target: { value: '2' },
    });
    await fireEvent.change(screen.getByLabelText('Retention'), { target: { value: 'hold' } });
    await fireEvent.input(screen.getByLabelText('Days to keep'), { target: { value: '30' } });
    await fireEvent.change(screen.getByLabelText('Translate to'), { target: { value: 'French' } });
    await fireEvent.change(screen.getByDisplayValue('Auto-detect', { selector: 'select' }), {
      target: { value: 'es' },
    });
    await submit();
    await waitFor(() => expect(onuploadstart).toHaveBeenCalled());
    const form = sent[0];
    expect(form.get('engine')).toBe('openai');
    expect(form.get('diarize')).toBe('true');
    expect(form.get('num_speakers')).toBe('2');
    expect(form.get('retention_mode')).toBe('hold');
    expect(form.get('retention_days')).toBe('30');
    expect(form.get('translate_to')).toBe('French');
    expect(form.get('language')).toBe('es');
    expect(onuploadstart.mock.calls[0][0].detail.job_id).toBe('job-1');
  });

  it('leaves out the speaker count, retention and language when they are left on automatic', async () => {
    const onuploadstart = vi.fn();
    const { container } = mount(onuploadstart);
    await settle();
    await choose(container, [file('talk.mp4')]);
    await submit();
    await waitFor(() => expect(onuploadstart).toHaveBeenCalled());
    const form = sent[0];
    for (const key of [
      'num_speakers',
      'retention_mode',
      'retention_days',
      'translate_to',
      'language',
      'api_key',
    ])
      expect(form.has(key)).toBe(false);
  });

  it('does not send a speaker count when diarization is switched off', async () => {
    const onuploadstart = vi.fn();
    const { container } = mount(onuploadstart);
    await settle();
    await choose(container, [file('talk.mp4')]);
    await fireEvent.change(await screen.findByLabelText('Number of speakers'), {
      target: { value: '4' },
    });
    await fireEvent.click(screen.getByLabelText(/Enable Speaker Diarization/));
    await submit();
    await waitFor(() => expect(onuploadstart).toHaveBeenCalled());
    expect(sent[0].get('diarize')).toBe('false');
    expect(sent[0].has('num_speakers')).toBe(false);
  });

  it('keeps for seven days when the days field is emptied', async () => {
    const onuploadstart = vi.fn();
    const { container } = mount(onuploadstart);
    await settle();
    await choose(container, [file('talk.mp4')]);
    await fireEvent.change(await screen.findByLabelText('Retention'), {
      target: { value: 'hold' },
    });
    await fireEvent.input(screen.getByLabelText('Days to keep'), { target: { value: '' } });
    await submit();
    await waitFor(() => expect(onuploadstart).toHaveBeenCalled());
    expect(sent[0].get('retention_days')).toBe('7');
  });

  it('sends no day count for retention modes that do not use one', async () => {
    const onuploadstart = vi.fn();
    const { container } = mount(onuploadstart);
    await settle();
    await choose(container, [file('talk.mp4')]);
    await fireEvent.change(await screen.findByLabelText('Retention'), {
      target: { value: 'keep' },
    });
    await submit();
    await waitFor(() => expect(onuploadstart).toHaveBeenCalled());
    expect(sent[0].get('retention_mode')).toBe('keep');
    expect(sent[0].has('retention_days')).toBe(false);
  });

  describe('when the server refuses an upload', () => {
    const fail = (reply: Partial<Reply>) =>
      (transcribeReply = async () => ({ ok: false, json: async () => ({}), ...reply }) as Reply);

    it('shows the server detail and keeps the file listed', async () => {
      fail({ status: 413, statusText: 'Too Large', json: async () => ({ detail: 'Quota full.' }) });
      const { container } = mount();
      await settle();
      await choose(container, [file('a.mp4')]);
      await submit();
      const alert = (await screen.findByRole('alert')).textContent ?? '';
      expect(alert).toContain('Queued 0 of 1. Could not queue a.mp4: Quota full.');
      expect(alert).not.toContain('still listed');
      expect(screen.getByRole('list', { name: 'Selected files' })).toBeTruthy();
      expect(
        (screen.getByRole('button', { name: 'Add to queue' }) as HTMLButtonElement).disabled
      ).toBe(false);
    });

    it('falls back to the status text when the error body is not JSON', async () => {
      fail({
        statusText: 'Bad Gateway',
        json: async () => {
          throw new Error('not json');
        },
      });
      const { container } = mount();
      await settle();
      await choose(container, [file('a.mp4')]);
      await submit();
      expect((await screen.findByRole('alert')).textContent).toContain('Bad Gateway');
    });

    it('says "Upload failed" when there is neither a detail nor a status text', async () => {
      fail({ statusText: '', json: async () => ({}) });
      const { container } = mount();
      await settle();
      await choose(container, [file('a.mp4')]);
      await submit();
      expect((await screen.findByRole('alert')).textContent).toContain('Upload failed: ');
    });

    it('reports an unknown error when the failure is not an Error', async () => {
      transcribeReply = () => Promise.reject('network');
      const { container } = mount();
      await settle();
      await choose(container, [file('a.mp4')]);
      await submit();
      expect((await screen.findByRole('alert')).textContent).toContain('a.mp4: Unknown error');
    });

    it('mentions the files still listed when more than one remains', async () => {
      fail({ json: async () => ({ detail: 'Busy' }) });
      const { container } = mount();
      await settle();
      await choose(container, [file('a.mp4'), file('b.mp4')]);
      await submit();
      expect((await screen.findByRole('alert')).textContent).toContain(
        'The 2 files that were not queued are still listed.'
      );
    });
  });

  it('locks the form while uploading', async () => {
    let finish!: (r: Reply) => void;
    transcribeReply = () => new Promise<Reply>((r) => (finish = r));
    const { container } = mount();
    await settle();
    await choose(container, [file('a.mp4')]);
    await submit();
    const button = (await screen.findByRole('button', {
      name: 'Uploading...',
    })) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Clear all' }) as HTMLButtonElement).disabled).toBe(
      true
    );
    finish(ok({ job_id: 'j' }) as Reply);
  });

  it('opens the file picker from the Choose Files and Add more buttons', async () => {
    const { container } = mount();
    const input = container.querySelector('#file-input') as HTMLInputElement;
    const click = vi.spyOn(input, 'click');
    await fireEvent.click(screen.getByRole('button', { name: 'Choose Files' }));
    expect(click).toHaveBeenCalledTimes(1);
    await choose(container, [file('a.mp4')]);
    await fireEvent.click(await screen.findByRole('button', { name: 'Add more files' }));
    expect(click).toHaveBeenCalledTimes(2);
  });

  it('shows the engine as not installed when the server lacks it', async () => {
    enginesReply = async () =>
      ok({ engines: [openai, { ...local, available: false }], max_speakers: 8 });
    const { container } = mount();
    await settle();
    await choose(container, [file('a.mp4')]);
    expect(await screen.findByText(/Local — not installed/)).toBeTruthy();
  });

  it('reports a limit in gigabytes when the server reports one that large', async () => {
    enginesReply = async () =>
      ok({ engines: [openai], max_speakers: 8, max_upload_bytes: 2 * 1024 ** 3 });
    const { container } = mount();
    await settle();
    const big = file('huge.mp4');
    Object.defineProperty(big, 'size', { value: 3 * 1024 ** 3 });
    await choose(container, [big]);
    expect((await screen.findByRole('alert')).textContent).toContain('Maximum: 2 GB');
  });
});
