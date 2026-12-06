import { describe, it, expect } from 'vitest';
import {
  sizeLabel,
  usedOfLabel,
  retentionLabel,
  parseRetentionAnswer,
  errorText,
  clockLabel,
} from '../format';

describe('format helpers', () => {
  it('sizeLabel shows at least 1 KB and switches to MB at 1 MB', () => {
    expect(sizeLabel(10)).toBe('1 KB');
    expect(sizeLabel(2048)).toBe('2 KB');
    expect(sizeLabel(3 * 1024 * 1024)).toBe('3.0 MB');
  });

  it('usedOfLabel omits the cap when there is none', () => {
    expect(usedOfLabel(2048, null)).toBe('2 KB');
    expect(usedOfLabel(2048, 5 * 1024 * 1024)).toBe('2 KB of 5.0 MB');
  });

  it('retentionLabel words each mode', () => {
    expect(retentionLabel({ mode: 'hold', days: 7 })).toBe('7 days');
    expect(retentionLabel({ mode: 'keep', days: null })).toBe('until you delete them');
    expect(retentionLabel({ mode: 'delete', days: null })).toBe('after you download them');
  });

  it('parseRetentionAnswer reads each form and rejects the rest', () => {
    expect(parseRetentionAnswer(' Hold 14 ')).toEqual({ mode: 'hold', days: 14 });
    expect(parseRetentionAnswer('KEEP')).toEqual({ mode: 'keep', days: null });
    expect(parseRetentionAnswer('default')).toEqual({ mode: 'default', days: null });
    expect(parseRetentionAnswer('hold')).toBeNull();
    expect(parseRetentionAnswer('whenever')).toBeNull();
  });

  it('errorText uses the message of an Error and the fallback otherwise', () => {
    expect(errorText(new Error('bad'), 'fallback')).toBe('bad');
    expect(errorText('bad', 'fallback')).toBe('fallback');
  });
});

describe('clockLabel', () => {
  it('pads minutes and seconds and drops fractions', () => {
    expect(clockLabel(0)).toBe('00:00');
    expect(clockLabel(65.9)).toBe('01:05');
    expect(clockLabel(3725)).toBe('62:05');
  });
});
