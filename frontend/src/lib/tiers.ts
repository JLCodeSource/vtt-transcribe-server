import type { Tier } from '../types';

export type RetentionChoice = '' | 'keep' | 'delete' | 'hold';

/** The Tiers form as typed: units an administrator understands (GB, MB, days); blank follows the platform. */
export interface TierForm {
  name: string;
  storageGb: string;
  retentionMode: RetentionChoice;
  retentionDays: string;
  bufferMb: string;
}

/** The settings as the API takes them (bytes). */
export interface TierSettingsBody {
  storage_bytes: number | null;
  retention_mode: string | null;
  retention_days: number | null;
  buffer_bytes: number | null;
}

const GIB = 1024 ** 3;
const MIB = 1024 ** 2;
const FOLLOWS_PLATFORM = 'platform default';
const NAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9 _-]*$/;

const round2 = (n: number) => Math.round(n * 100) / 100;

export const gbToBytes = (gb: number): number => Math.round(gb * GIB);
export const bytesToGb = (bytes: number): number => round2(bytes / GIB);
export const mbToBytes = (mb: number): number => Math.round(mb * MIB);
export const bytesToMb = (bytes: number): number => round2(bytes / MIB);

export const emptyTierForm = (): TierForm => ({
  name: '',
  storageGb: '',
  retentionMode: '',
  retentionDays: '',
  bufferMb: '',
});

const textOrBlank = (n: number | null, convert: (n: number) => number) =>
  n === null ? '' : String(convert(n));

export const formFromTier = (tier: Tier): TierForm => ({
  name: tier.name,
  storageGb: textOrBlank(tier.storage_bytes, bytesToGb),
  retentionMode: tier.retention_mode ?? '',
  retentionDays: tier.retention_days === null ? '' : String(tier.retention_days),
  bufferMb: textOrBlank(tier.buffer_bytes, bytesToMb),
});

/** A blank field is null (follow the platform); anything else must be a number of at least 0. */
const optionalAmount = (
  text: string,
  label: string,
  toBytes: (n: number) => number
): { error: string } | { value: number | null } => {
  if (text.trim() === '') return { value: null };
  const n = Number(text);
  if (!Number.isFinite(n) || n < 0) return { error: `${label} must be a number, 0 or more.` };
  return { value: toBytes(n) };
};

export const validateTierForm = (
  form: TierForm,
  creating: boolean
): { error: string } | { name: string; settings: TierSettingsBody } => {
  const name = form.name.trim();
  if (creating && (!name || name.length > 50 || !NAME_PATTERN.test(name))) {
    return {
      error:
        'The name needs letters or digits (spaces, - and _ allowed) and at most 50 characters.',
    };
  }
  const storage = optionalAmount(form.storageGb, 'Storage (GB)', gbToBytes);
  if ('error' in storage) return storage;
  const buffer = optionalAmount(form.bufferMb, 'Buffer (MB)', mbToBytes);
  if ('error' in buffer) return buffer;
  let days: number | null = null;
  if (form.retentionMode === 'hold') {
    days = Number(form.retentionDays);
    if (form.retentionDays.trim() === '' || !Number.isInteger(days) || days < 1) {
      return { error: 'Keeping results for a time needs a whole number of days, 1 or more.' };
    }
  }
  return {
    name,
    settings: {
      storage_bytes: storage.value,
      retention_mode: form.retentionMode || null,
      retention_days: days,
      buffer_bytes: buffer.value,
    },
  };
};

const sizeText = (bytes: number) =>
  bytes >= GIB ? `${bytesToGb(bytes)} GB` : `${bytesToMb(bytes)} MB`;

export const storageText = (bytes: number | null): string =>
  bytes === null ? FOLLOWS_PLATFORM : bytes === 0 ? 'no limit' : sizeText(bytes);
export const bufferText = (bytes: number | null): string =>
  bytes === null ? FOLLOWS_PLATFORM : sizeText(bytes);

const RETENTION_TEXT: Record<string, string> = {
  keep: 'kept until deleted',
  delete: 'deleted after download',
};

export const tierRetentionText = (tier: Tier): string =>
  tier.retention_mode === 'hold'
    ? `${tier.retention_days} days`
    : (RETENTION_TEXT[tier.retention_mode ?? ''] ?? FOLLOWS_PLATFORM);
