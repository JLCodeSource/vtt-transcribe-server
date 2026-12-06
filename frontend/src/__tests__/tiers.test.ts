import { describe, it, expect } from 'vitest';
import {
  bufferText,
  bytesToGb,
  bytesToMb,
  emptyTierForm,
  formFromTier,
  gbToBytes,
  mbToBytes,
  storageText,
  tierRetentionText,
  validateTierForm,
} from '../lib/tiers';
import type { Tier } from '../types';

const tier = (over: Partial<Tier> = {}): Tier => ({
  name: 'extended',
  storage_bytes: 5 * 1024 ** 3,
  retention_mode: 'hold',
  retention_days: 90,
  buffer_bytes: 512 * 1024 ** 2,
  user_count: 2,
  is_default: false,
  ...over,
});

describe('tier units', () => {
  it('converts GB and MB to bytes and back, allowing fractions', () => {
    expect(gbToBytes(5)).toBe(5 * 1024 ** 3);
    expect(gbToBytes(0.5)).toBe(512 * 1024 ** 2);
    expect(mbToBytes(256)).toBe(256 * 1024 ** 2);
    expect(bytesToGb(5 * 1024 ** 3)).toBe(5);
    expect(bytesToGb(1.5 * 1024 ** 3)).toBe(1.5);
    expect(bytesToMb(256 * 1024 ** 2)).toBe(256);
  });

  it('fills the edit form from a tier, in GB, MB and days', () => {
    expect(formFromTier(tier())).toEqual({
      name: 'extended',
      storageGb: '5',
      retentionMode: 'hold',
      retentionDays: '90',
      bufferMb: '512',
    });
  });

  it('leaves the fields blank for a setting that follows the platform', () => {
    const form = formFromTier(
      tier({ storage_bytes: null, retention_mode: null, retention_days: null, buffer_bytes: null })
    );
    expect(form).toEqual({ ...emptyTierForm(), name: 'extended' });
  });

  it('words the settings for the list', () => {
    expect(storageText(null)).toBe('platform default');
    expect(storageText(0)).toBe('no limit');
    expect(storageText(5 * 1024 ** 3)).toBe('5 GB');
    expect(storageText(512 * 1024 ** 2)).toBe('512 MB');
    expect(bufferText(null)).toBe('platform default');
    expect(bufferText(256 * 1024 ** 2)).toBe('256 MB');
    expect(tierRetentionText(tier())).toBe('90 days');
    expect(tierRetentionText(tier({ retention_mode: 'keep', retention_days: null }))).toBe(
      'kept until deleted'
    );
    expect(tierRetentionText(tier({ retention_mode: 'delete', retention_days: null }))).toBe(
      'deleted after download'
    );
    expect(tierRetentionText(tier({ retention_mode: null, retention_days: null }))).toBe(
      'platform default'
    );
  });
});

describe('validateTierForm', () => {
  const form = (over = {}) => ({ ...emptyTierForm(), name: 'gold', ...over });

  it('turns the units into the API body and blanks into null', () => {
    expect(validateTierForm(form(), true)).toEqual({
      name: 'gold',
      settings: {
        storage_bytes: null,
        retention_mode: null,
        retention_days: null,
        buffer_bytes: null,
      },
    });
    expect(
      validateTierForm(
        form({ storageGb: '2.5', retentionMode: 'hold', retentionDays: '30', bufferMb: '100' }),
        true
      )
    ).toEqual({
      name: 'gold',
      settings: {
        storage_bytes: gbToBytes(2.5),
        retention_mode: 'hold',
        retention_days: 30,
        buffer_bytes: mbToBytes(100),
      },
    });
    expect(
      validateTierForm(form({ retentionMode: 'keep', retentionDays: '9' }), true)
    ).toMatchObject({
      settings: { retention_mode: 'keep', retention_days: null },
    });
  });

  it('accepts 0 GB as no limit', () => {
    expect(validateTierForm(form({ storageGb: '0' }), true)).toMatchObject({
      settings: { storage_bytes: 0 },
    });
  });

  it.each([
    [{ name: '  ' }, 'name'],
    [{ name: '-bad' }, 'name'],
    [{ storageGb: 'abc' }, 'Storage'],
    [{ storageGb: '-1' }, 'Storage'],
    [{ bufferMb: '-5' }, 'Buffer'],
    [{ bufferMb: 'x' }, 'Buffer'],
    [{ retentionMode: 'hold', retentionDays: '' }, 'days'],
    [{ retentionMode: 'hold', retentionDays: '0' }, 'days'],
    [{ retentionMode: 'hold', retentionDays: '1.5' }, 'days'],
  ])('refuses %j before sending', (over, word) => {
    const result = validateTierForm(form(over), true);
    expect('error' in result && result.error).toContain(word);
  });

  it('does not check the name when editing, where it cannot change', () => {
    expect(validateTierForm(form({ name: '' }), false)).toMatchObject({ settings: {} });
  });
});
