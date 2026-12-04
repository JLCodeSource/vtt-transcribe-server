import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';
import Jobs from '../components/Jobs.svelte';
import { ok } from './helpers/fetchMock';

const job = (over: Record<string, unknown> = {}) => ({
  job_id: 'j1',
  filename: 'meeting.mp3',
  status: 'completed',
  step: 'done',
  progress: 1,
  queue_position: null,
  retention_mode: 'hold',
  retention_days: 7,
  expires_at: null,
  ...over,
});
const list = (jobs: unknown[]) => ok({ jobs, queue_length: 0, running: null });
const fetchMock = () => fetch as unknown as ReturnType<typeof vi.fn>;

describe('Jobs page: row states and failures', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn());
    vi.stubGlobal(
      'confirm',
      vi.fn(() => true)
    );
  });
  afterEach(() => vi.unstubAllGlobals());

  it('words the retention of each kind of job', async () => {
    fetchMock().mockResolvedValue(
      list([
        job({ job_id: 'a', filename: 'kept.mp3', retention_mode: 'keep' }),
        job({ job_id: 'b', filename: 'del.mp3', retention_mode: 'delete' }),
        job({ job_id: 'c', filename: 'hold.mp3', retention_mode: 'hold', retention_days: 3 }),
        job({ job_id: 'd', filename: 'dated.mp3', expires_at: '2030-01-01T00:00:00Z' }),
        job({ job_id: 'e', filename: 'plain.mp3', retention_mode: 'default' }),
      ])
    );
    render(Jobs, { onopen: () => {} });
    await screen.findByText('kept.mp3');
    expect(screen.getByText('Kept until you delete it')).toBeTruthy();
    expect(screen.getByText('Deleted after you download it')).toBeTruthy();
    expect(screen.getByText('Kept 3 days after it finishes')).toBeTruthy();
    expect(screen.getByText(/^Expires /)).toBeTruthy();
    expect(screen.getAllByText(/Kept|Deleted|Expires/)).toHaveLength(4);
  });

  it('shows the error of a failed job, or a generic line', async () => {
    fetchMock().mockResolvedValue(
      list([
        job({ job_id: 'a', filename: 'bad.mp3', status: 'failed', error: 'No speech found' }),
        job({ job_id: 'b', filename: 'worse.mp3', status: 'failed' }),
      ])
    );
    render(Jobs, { onopen: () => {} });
    expect(await screen.findByText('No speech found')).toBeTruthy();
    expect(screen.getByText('The job failed')).toBeTruthy();
  });

  it('labels an unknown step by its name, and a missing one by the status', async () => {
    fetchMock().mockResolvedValue(
      list([
        job({ job_id: 'a', filename: 'a.mp3', status: 'processing', step: 'polishing' }),
        job({ job_id: 'b', filename: 'b.mp3', status: 'processing', step: null }),
        job({ job_id: 'c', filename: 'c.mp3', status: 'pending', queue_position: null }),
      ])
    );
    render(Jobs, { onopen: () => {} });
    await screen.findByText('a.mp3');
    expect(screen.getByText('polishing')).toBeTruthy();
    expect(screen.getAllByText('processing')).toHaveLength(3);
    expect(screen.getByText('Waiting in the queue')).toBeTruthy();
  });

  it('shows a load failure, with a generic text for a non-Error', async () => {
    fetchMock().mockRejectedValue('offline');
    render(Jobs, { onopen: () => {} });
    expect((await screen.findByRole('alert')).textContent).toBe('Could not load jobs');
  });

  it('shows the error when an action fails, then refreshes', async () => {
    fetchMock().mockImplementation(async (_url: string, init?: RequestInit) =>
      init?.method === 'DELETE'
        ? { ok: false, status: 500, json: async () => ({ detail: 'Disk is full' }) }
        : list([job()])
    );
    render(Jobs, { onopen: () => {} });
    await fireEvent.click(await screen.findByText('Delete'));
    expect((await screen.findByRole('alert')).textContent).toContain('Disk is full');
  });

  it('does not delete when the confirmation is declined', async () => {
    vi.stubGlobal(
      'confirm',
      vi.fn(() => false)
    );
    fetchMock().mockResolvedValue(list([job()]));
    render(Jobs, { onopen: () => {} });
    await fireEvent.click(await screen.findByText('Delete'));
    expect(fetchMock().mock.calls.filter(([, i]) => i?.method === 'DELETE')).toHaveLength(0);
  });

  it('closes the retention editor on Cancel and hides the days for a non-hold policy', async () => {
    fetchMock().mockResolvedValue(list([job({ retention_mode: 'keep', retention_days: null })]));
    render(Jobs, { onopen: () => {} });
    await fireEvent.click(await screen.findByText('Retention'));
    expect(screen.queryByLabelText('Days to keep')).toBeNull();
    await fireEvent.change(screen.getByLabelText('Retention policy'), {
      target: { value: 'hold' },
    });
    expect((screen.getByLabelText('Days to keep') as HTMLInputElement).value).toBe('7');
    await fireEvent.click(screen.getByText('Cancel'));
    await waitFor(() => expect(screen.queryByLabelText('Retention policy')).toBeNull());
  });

  it('does not open a focused job that has not finished', async () => {
    fetchMock().mockResolvedValue(list([job({ status: 'processing', step: 'transcribing' })]));
    const onopen = vi.fn();
    render(Jobs, { onopen, focusJobId: 'j1' });
    await screen.findByText('meeting.mp3');
    expect(onopen).not.toHaveBeenCalled();
  });
});

describe('Jobs page: a hold policy with no day count', () => {
  beforeEach(() => vi.stubGlobal('fetch', vi.fn()));
  afterEach(() => vi.unstubAllGlobals());

  it('does not show a retention line with a missing number', async () => {
    fetchMock().mockResolvedValue(list([job({ retention_mode: 'hold', retention_days: null })]));
    render(Jobs, { onopen: () => {} });
    await screen.findByText('meeting.mp3');
    expect(screen.queryByText(/Kept\s+days/)).toBeNull();
  });
});
