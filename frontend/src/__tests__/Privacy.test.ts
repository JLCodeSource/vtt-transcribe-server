import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/svelte';
import Privacy from '../components/Privacy.svelte';

describe('Privacy notice', () => {
  it('says what is stored', () => {
    render(Privacy);
    expect(screen.getByRole('heading', { name: /privacy notice/i })).toBeTruthy();
    expect(screen.getByText(/^Your account:/)).toBeTruthy();
    expect(screen.getByText(/uploaded audio and video/i)).toBeTruthy();
    expect(screen.getByText(/every version/i)).toBeTruthy();
  });

  it('states the default retention and the options', () => {
    render(Privacy);
    expect(screen.getByText(/7 days after/i)).toBeTruthy();
    expect(screen.getByText(/15 minutes after you first download/i)).toBeTruthy();
    expect(screen.getByText(/24 hours after it finishes/i)).toBeTruthy();
    expect(screen.getByText(/until you delete it/i)).toBeTruthy();
  });

  it('says audio goes to OpenAI only with the OpenAI engine', () => {
    render(Privacy);
    expect(screen.getByText(/only when you choose the OpenAI engine/i)).toBeTruthy();
  });

  it('explains how to delete, and that backups age out', () => {
    render(Privacy);
    expect(screen.getByText(/Delete my account/i)).toBeTruthy();
    expect(screen.getByText(/backups/i)).toBeTruthy();
  });

  it('has a back button when given onclose', async () => {
    const onclose = vi.fn();
    render(Privacy, { props: { onclose } });
    await fireEvent.click(screen.getByRole('button', { name: /back/i }));
    expect(onclose).toHaveBeenCalled();
  });
});
