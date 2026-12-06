import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/svelte';
import TranscriptViewer from '../components/TranscriptViewer.svelte';

describe('TranscriptViewer segments that share a time range', () => {
  it('shows every segment even when two have identical start and end', () => {
    render(TranscriptViewer, {
      props: {
        jobId: 'j1',
        onreset: () => {},
        segments: [
          { start: 4, end: 4, text: 'First of a pair' },
          { start: 4, end: 4, text: 'Second of a pair' },
        ],
      },
    });
    expect(screen.getByText('First of a pair')).toBeTruthy();
    expect(screen.getByText('Second of a pair')).toBeTruthy();
  });
});
