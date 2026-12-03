import type { RetentionPolicy } from './types';

/** A byte count for people: whole KB below 1 MB, else MB with one decimal. */
export const sizeLabel = (bytes: number): string =>
  bytes < 1024 * 1024
    ? `${Math.max(1, Math.round(bytes / 1024))} KB`
    : `${(bytes / 1024 / 1024).toFixed(1)} MB`;

/** A retention policy as a short phrase: "7 days", "until you delete them", "after you download them". */
export const retentionLabel = (policy: RetentionPolicy): string =>
  policy.mode === 'hold'
    ? `${policy.days} days`
    : policy.mode === 'keep'
      ? 'until you delete them'
      : 'after you download them';
