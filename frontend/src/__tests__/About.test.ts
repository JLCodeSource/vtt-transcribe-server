import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/svelte';
import About from '../components/About.svelte';
import { installFetchMock, ok } from './helpers/fetchMock';

const fetchMock = installFetchMock();

const SERVER_SHA = 'abcdef1234567890abcdef1234567890abcdef12';
const CORE_SHA = '0123456789abcdef0123456789abcdef01234567';

const health = (build: unknown) => ok({ status: 'healthy', version: '1.2.3', build });

/** Let the mount-time /health fetch finish, then check the page. */
async function settled() {
  await screen.findByRole('heading', { name: /About VTT Transcribe/ });
  await new Promise((resolve) => setTimeout(resolve, 0));
}

describe('About build info', () => {
  it('shows the short SHAs from /health', async () => {
    fetchMock.mockResolvedValue(health({ server_sha: SERVER_SHA, core_sha: CORE_SHA }));
    render(About);
    expect(await screen.findByText('abcdef1')).toBeTruthy();
    expect(screen.getByText('0123456')).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith('/health');
  });

  it('links the server SHA to its commit on GitHub, and leaves the core SHA plain', async () => {
    fetchMock.mockResolvedValue(health({ server_sha: SERVER_SHA, core_sha: CORE_SHA }));
    render(About);
    const link = await screen.findByRole('link', { name: 'abcdef1' });
    expect(link.getAttribute('href')).toBe(
      `https://github.com/JLCodeSource/vtt-transcribe-server/commit/${SERVER_SHA}`
    );
    expect(screen.queryByRole('link', { name: '0123456' })).toBeNull();
  });

  it('shows nothing extra when the SHAs are unknown', async () => {
    fetchMock.mockResolvedValue(health({ server_sha: 'unknown', core_sha: 'unknown' }));
    render(About);
    await settled();
    expect(screen.queryByText(/build/i)).toBeNull();
  });

  it('shows nothing extra when /health fails', async () => {
    fetchMock.mockRejectedValue(new Error('offline'));
    render(About);
    await settled();
    expect(screen.queryByText(/build/i)).toBeNull();
  });
});
